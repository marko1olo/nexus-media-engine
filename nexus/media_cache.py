from __future__ import annotations

import colorsys
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import Any

from .config import (
    BROWSER_NATIVE_THUMB_EXTS,
    COLOR_CACHE_FILE,
    COLOR_WORKERS,
    IMG_GEN_WORKERS,
    THUMB_EXT,
    THUMB_MAX_SIZE,
    THUMBNAIL_DIR,
    VIDEO_EXTENSIONS,
)
from .indexer import FavoritesStore, IndexStore
from .io_utils import atomic_write_bytes, atomic_write_json, fast_key, load_json, norm_rel, win_io_path
from .models import MediaItem

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

try:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 250_000_000
except ImportError:
    Image = None
    ImageOps = None

FAILED_THUMB_TTL = 600.0
FAILED_THUMB_CAP = 5000


class MediaCache:
    """WebP thumbnail cache (singleflight + generation-aware prefetch + parallel Flow colors + item inspector)."""

    def __init__(self, thumb_dir: str = THUMBNAIL_DIR, color_file: str = COLOR_CACHE_FILE) -> None:
        self.thumb_dir = thumb_dir
        self._color_file = color_file

        self._img_sem = threading.Semaphore(IMG_GEN_WORKERS)
        self._vid_sem = threading.Semaphore(2)
        self._thumbs_lock = threading.Lock()
        self._known_thumbs: set[str] = set()
        self._inflight_lock = threading.Lock()
        self._inflight: dict[str, threading.Event] = {}
        self._failed_lock = threading.Lock()
        self._failed: OrderedDict[str, float] = OrderedDict()

        self._prefetch_pool = ThreadPoolExecutor(
            max_workers=max(4, min(8, IMG_GEN_WORKERS)),
            thread_name_prefix="NexusPrefetch",
        )
        self._prefetch_lock = threading.Lock()
        self._prefetch_queued: set[str] = set()
        self._prefetch_gen = 0

        self._prewarm_lock = threading.Lock()
        self._prewarm_state = {"running": False, "stop": False, "done": 0, "total": 0, "errors": 0, "skipped": 0}

        self._color_lock = threading.Lock()
        self._color_cache: dict[str, list[float]] = self._load_color_cache()
        self._color_version = 1
        self._color_job_lock = threading.Lock()
        self._color_job = {"running": False, "done": 0, "total": 0}
        self._stale_cache: tuple[float, dict[str, Any]] | None = None

        self.reload_known_thumbs()

    def reload_known_thumbs(self) -> None:
        found: set[str] = set()
        try:
            with os.scandir(self.thumb_dir) as it:
                for e in it:
                    if e.name.endswith(THUMB_EXT):
                        found.add(e.name[:-len(THUMB_EXT)])
        except OSError:
            pass
        with self._thumbs_lock:
            self._known_thumbs = found

    def known_count(self) -> int:
        with self._thumbs_lock:
            return len(self._known_thumbs)

    def has_thumb(self, tkey: str) -> bool:
        return tkey in self._known_thumbs

    def thumb_path(self, tkey: str) -> str:
        return os.path.join(self.thumb_dir, f"{tkey}{THUMB_EXT}")

    def stale_jpg_stats(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._stale_cache is not None and (now - self._stale_cache[0]) < 15.0:
            return dict(self._stale_cache[1])
        count = 0
        total_bytes = 0
        try:
            with os.scandir(self.thumb_dir) as it:
                for e in it:
                    if e.name.endswith(".jpg") and e.is_file(follow_symlinks=False):
                        count += 1
                        try:
                            total_bytes += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
        except OSError:
            pass
        res = {"count": count, "bytes": total_bytes}
        self._stale_cache = (now, res)
        return dict(res)

    def cleanup_stale_jpgs(self) -> dict[str, Any]:
        removed = 0
        freed = 0
        try:
            with os.scandir(self.thumb_dir) as it:
                for e in it:
                    if e.name.endswith(".jpg") and e.is_file(follow_symlinks=False):
                        try:
                            sz = e.stat(follow_symlinks=False).st_size
                            os.remove(e.path)
                            removed += 1
                            freed += sz
                        except OSError:
                            pass
        except OSError:
            pass
        self._stale_cache = (time.monotonic(), {"count": 0, "bytes": 0})
        return {"removed": removed, "freed_bytes": freed}

    def _build_webp(self, abs_path: str, thumb_key: str, ext: str) -> bool:
        if ext in BROWSER_NATIVE_THUMB_EXTS:
            return False
        tpath = self.thumb_path(thumb_key)
        io_path = win_io_path(abs_path)

        if ext in VIDEO_EXTENSIONS:
            if not cv2:
                return False
            with self._vid_sem:
                cap = None
                try:
                    cap = cv2.VideoCapture(io_path)
                    if not cap.isOpened():
                        return False
                    frames_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    ret, frame = False, None
                    if frames_count > 1:
                        target_frame = min(max(1, int(frames_count * 0.1)), frames_count - 1)
                        cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
                        ret, frame = cap.read()
                    if not ret or frame is None:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ret, frame = cap.read()
                    if not ret or frame is None:
                        return False
                    h, w = frame.shape[:2]
                    if h <= 0 or w <= 0:
                        return False
                    scale = min(1.0, THUMB_MAX_SIZE / float(max(h, w)))
                    if scale < 1.0:
                        frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                    ok, buf = cv2.imencode(".webp", frame, [int(cv2.IMWRITE_WEBP_QUALITY), 78])
                    if ok and atomic_write_bytes(tpath, buf.tobytes()):
                        with self._thumbs_lock:
                            self._known_thumbs.add(thumb_key)
                        return True
                    return False
                except Exception:
                    return False
                finally:
                    if cap is not None:
                        cap.release()

        if not Image and not cv2:
            return False

        with self._img_sem:
            if ext == ".png" and cv2 is not None and np is not None:
                try:
                    raw_buf = np.fromfile(io_path, dtype=np.uint8)
                    arr = cv2.imdecode(raw_buf, cv2.IMREAD_UNCHANGED)
                    # Only take OpenCV fast path for 8-bit 1/3/4-channel PNGs (16-bit / gray+alpha fall through to Pillow).
                    if arr is not None and arr.size > 0 and arr.dtype == np.uint8 and (arr.ndim == 2 or (arr.ndim == 3 and arr.shape[2] in (3, 4))):
                        if arr.ndim == 2:
                            arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
                        h, w = arr.shape[:2]
                        if h > 0 and w > 0:
                            scale = min(1.0, THUMB_MAX_SIZE / float(max(h, w)))
                            if scale < 1.0:
                                arr = cv2.resize(arr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                            ok, enc = cv2.imencode(".webp", arr, [int(cv2.IMWRITE_WEBP_QUALITY), 78])
                            if ok and atomic_write_bytes(tpath, enc.tobytes()):
                                with self._thumbs_lock:
                                    self._known_thumbs.add(thumb_key)
                                return True
                except Exception:
                    pass

            if not Image:
                return False
            try:
                with Image.open(io_path) as img:
                    if img.format == "JPEG":
                        try:
                            img.draft("RGB", (THUMB_MAX_SIZE * 2, THUMB_MAX_SIZE * 2))
                        except Exception:
                            pass
                    if getattr(img, "is_animated", False):
                        img.seek(0)
                    if ImageOps is not None:
                        try:
                            exif = img.getexif()
                            if exif and exif.get(274, 1) != 1:
                                img = ImageOps.exif_transpose(img)
                        except Exception:
                            pass
                    if img.mode.startswith("I;16"):
                        img = img.point(lambda x: x * (1.0 / 256.0)).convert("L").convert("RGB")
                    elif img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                        img = img.convert("RGBA")
                    elif img.mode != "RGB":
                        img = img.convert("RGB")
                    img.thumbnail((THUMB_MAX_SIZE, THUMB_MAX_SIZE), Image.Resampling.BILINEAR)
                    bio = BytesIO()
                    img.save(bio, format="WEBP", quality=78, method=0)
                    if atomic_write_bytes(tpath, bio.getvalue()):
                        with self._thumbs_lock:
                            self._known_thumbs.add(thumb_key)
                        return True
                    return False
            except Exception:
                return False

    def ensure_thumbnail(self, abs_path: str, thumb_key: str, ext: str) -> bool:
        if thumb_key in self._known_thumbs:
            return True
        if ext in BROWSER_NATIVE_THUMB_EXTS:
            return False

        now = time.time()
        with self._failed_lock:
            failed_at = self._failed.get(thumb_key)
        if failed_at and (now - failed_at) < FAILED_THUMB_TTL:
            return False

        with self._inflight_lock:
            if thumb_key in self._known_thumbs:
                return True
            ev = self._inflight.get(thumb_key)
            is_owner = ev is None
            if is_owner:
                ev = threading.Event()
                self._inflight[thumb_key] = ev

        if not is_owner:
            ev.wait(timeout=15.0)
            return thumb_key in self._known_thumbs

        try:
            ok = self._build_webp(abs_path, thumb_key, ext)
            if not ok:
                with self._failed_lock:
                    self._failed[thumb_key] = time.time()
                    self._failed.move_to_end(thumb_key)
                    while len(self._failed) > FAILED_THUMB_CAP:
                        self._failed.popitem(last=False)
            return ok
        finally:
            with self._inflight_lock:
                self._inflight.pop(thumb_key, None)
                ev.set()

    def schedule_prefetch(self, scope: str, rels: list[str], index: IndexStore, favorites: FavoritesStore, priority: bool = False) -> int:
        if scope == "fav":
            _, by_rel = favorites.get_items_cached()
            base_dir = favorites.fav_dir
        else:
            _, base_dir, _, by_rel, _, _, _ = index.snapshot()

        with self._prefetch_lock:
            if priority:
                self._prefetch_gen += 1
            gen = self._prefetch_gen

        scheduled = 0
        # Reserve headroom so scrolled-past gallery batches never block priority player flips.
        queue_cap = 420 if priority else 240
        for rel in rels[:240]:
            rec = by_rel.get(norm_rel(str(rel)))
            if not rec or rec.ext in BROWSER_NATIVE_THUMB_EXTS or rec.tkey in self._known_thumbs:
                continue
            tkey = rec.tkey
            with self._prefetch_lock:
                if tkey in self._prefetch_queued or len(self._prefetch_queued) >= queue_cap:
                    continue
                self._prefetch_queued.add(tkey)
            abs_p = os.path.join(base_dir, rec.rel.replace("/", os.sep))

            def _job(ap: str = abs_p, tk: str = tkey, ex: str = rec.ext, my_gen: int = gen, is_prio: bool = priority) -> None:
                try:
                    # Skip obsolete scrolled-past batches so current viewport never waits
                    if not is_prio:
                        with self._prefetch_lock:
                            if my_gen < self._prefetch_gen - 2:
                                return
                    self.ensure_thumbnail(ap, tk, ex)
                finally:
                    with self._prefetch_lock:
                        self._prefetch_queued.discard(tk)

            self._prefetch_pool.submit(_job)
            scheduled += 1
        return scheduled

    def prewarm_status(self) -> dict[str, Any]:
        with self._prewarm_lock:
            return dict(self._prewarm_state)

    def stop_prewarm(self) -> dict[str, Any]:
        with self._prewarm_lock:
            self._prewarm_state["stop"] = True
            return dict(self._prewarm_state)

    def start_prewarm(self, index: IndexStore, folder: str) -> tuple[bool, dict[str, Any]]:
        with self._prewarm_lock:
            if self._prewarm_state["running"]:
                return True, dict(self._prewarm_state)
            self._prewarm_state.update({"running": True, "stop": False, "done": 0, "total": 0, "errors": 0, "skipped": 0})
        threading.Thread(target=self._run_prewarm, args=(index, folder), daemon=True, name="NexusPrewarm").start()
        return False, self.prewarm_status()

    def _run_prewarm(self, index: IndexStore, folder: str) -> None:
        try:
            _, base_dir, raw_items, _, _, _, _ = index.snapshot()
            items = list(raw_items)
            if folder and folder not in ("__all__", "__root__"):
                nf = norm_rel(folder)
                items = [it for it in items if it.folder == nf or it.folder.startswith(nf + "/")]
            elif folder == "__root__":
                items = [it for it in items if not it.folder]

            todo = [it for it in items if it.ext not in BROWSER_NATIVE_THUMB_EXTS and it.tkey not in self._known_thumbs]
            skipped = len(items) - len(todo)
            with self._prewarm_lock:
                self._prewarm_state.update({"total": len(items), "done": skipped, "skipped": skipped, "errors": 0})
            if not todo:
                return

            with ThreadPoolExecutor(max_workers=IMG_GEN_WORKERS, thread_name_prefix="NexusPW") as pool:
                for i in range(0, len(todo), 64):
                    with self._prewarm_lock:
                        if self._prewarm_state["stop"]:
                            break
                    chunk = todo[i:i + 64]
                    futs = [
                        pool.submit(self.ensure_thumbnail, os.path.join(base_dir, it.rel.replace("/", os.sep)), it.tkey, it.ext)
                        for it in chunk
                    ]
                    for fut in futs:
                        ok = False
                        try:
                            ok = fut.result()
                        except Exception:
                            pass
                        with self._prewarm_lock:
                            self._prewarm_state["done"] += 1
                            if not ok:
                                self._prewarm_state["errors"] += 1
        finally:
            with self._prewarm_lock:
                self._prewarm_state["running"] = False
                self._prewarm_state["stop"] = False

    # === Parallel Flow Color Extraction ===
    def _load_color_cache(self) -> dict[str, list[float]]:
        raw = load_json(self._color_file, {})
        if not isinstance(raw, dict):
            return {}
        cleaned: dict[str, list[float]] = {}
        for k, v in raw.items():
            nk = fast_key(k)
            if isinstance(v, (int, float)):
                if v != 0.0:
                    cleaned[nk] = [float(v), 0.7, 0.7]
            elif isinstance(v, list) and len(v) == 3:
                try:
                    cleaned[nk] = [float(v[0]), float(v[1]), float(v[2])]
                except (TypeError, ValueError):
                    pass
        return cleaned

    @property
    def color_version(self) -> int:
        with self._color_lock:
            return self._color_version

    def color_cached_count(self) -> int:
        with self._color_lock:
            return len(self._color_cache)

    def color_job_status(self) -> dict[str, Any]:
        with self._color_job_lock:
            return dict(self._color_job)

    def flow_sort_key(self, it: MediaItem) -> tuple[int, float, float, str]:
        hsv = self._color_cache.get(it.norm_key)
        if not hsv:
            return (2, 0.0, 0.0, it.name_l)
        h, s, v = hsv
        if s < 0.14 or v < 0.12:
            return (1, v, h, it.name_l)
        return (0, h, -s, it.name_l)

    def trigger_color_scan(self, base_dir: str, items: list[MediaItem]) -> None:
        with self._color_lock:
            cached_keys = set(self._color_cache.keys())
        missing = [
            (it.norm_key, os.path.join(base_dir, it.rel.replace("/", os.sep)), it.tkey)
            for it in items
            if it.kc != 2 and it.ext not in BROWSER_NATIVE_THUMB_EXTS and it.norm_key not in cached_keys
        ]
        if not missing:
            return
        with self._color_job_lock:
            if self._color_job["running"]:
                return
            self._color_job = {"running": True, "done": 0, "total": len(missing)}
        threading.Thread(target=self._run_colors_parallel, args=(missing,), daemon=True, name="NexusColor").start()

    def _extract_one_hsv(self, abs_path: str, thumb_key: str) -> list[float] | None:
        if not Image:
            return None
        source = self.thumb_path(thumb_key) if thumb_key in self._known_thumbs else win_io_path(abs_path)
        try:
            with Image.open(source) as img:
                if img.format == "JPEG":
                    img.draft("RGB", (64, 64))
                if img.mode.startswith("I;16"):
                    rgb = img.point(lambda x: x * (1.0 / 256.0)).convert("L").convert("RGB")
                else:
                    rgb = img.convert("RGB")
                rgb.thumbnail((48, 48), Image.Resampling.BILINEAR)
                r, g, b = rgb.resize((1, 1)).getpixel((0, 0))
                h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                return [round(h, 4), round(s, 4), round(v, 4)]
        except Exception:
            return None

    def _run_colors_parallel(self, targets: list[tuple[str, str, str]]) -> None:
        processed = 0
        new_count = 0
        try:
            with ThreadPoolExecutor(max_workers=COLOR_WORKERS, thread_name_prefix="NexusHSV") as pool:
                for i in range(0, len(targets), 120):
                    chunk = targets[i:i + 120]
                    futs = [(nk, pool.submit(self._extract_one_hsv, ap, tk)) for nk, ap, tk in chunk]
                    batch_new: dict[str, list[float]] = {}
                    for nk, fut in futs:
                        res = fut.result()
                        if res is not None:
                            batch_new[nk] = res
                        processed += 1
                    if batch_new:
                        with self._color_lock:
                            self._color_cache.update(batch_new)
                            self._color_version += 1
                        new_count += len(batch_new)
                    with self._color_job_lock:
                        self._color_job["done"] = processed
                    if new_count >= 480 and (new_count % 480) < 120:
                        with self._color_lock:
                            snap = dict(self._color_cache)
                        atomic_write_json(self._color_file, snap)
            if new_count > 0:
                with self._color_lock:
                    snap = dict(self._color_cache)
                atomic_write_json(self._color_file, snap)
        finally:
            with self._color_job_lock:
                self._color_job["running"] = False
                self._color_job["done"] = processed

    # === On-demand metadata inspector (HUD 'I') ===
    def inspect_item(self, abs_path: str, rec: MediaItem | None) -> dict[str, Any] | None:
        io_path = win_io_path(abs_path)
        try:
            st = os.stat(io_path)
        except OSError:
            return None
        info: dict[str, Any] = {
            "path": abs_path,
            "name": os.path.basename(abs_path),
            "ext": os.path.splitext(abs_path)[1].lower(),
            "size": st.st_size,
            "mtime": st.st_mtime,
            "folder": rec.folder if rec else "",
            "kind": rec.kind if rec else ("video" if os.path.splitext(abs_path)[1].lower() in VIDEO_EXTENSIONS else "image"),
        }
        ext = info["ext"]
        if ext in VIDEO_EXTENSIONS and cv2 is not None:
            cap = None
            try:
                cap = cv2.VideoCapture(io_path)
                if cap.isOpened():
                    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    info["width"] = w
                    info["height"] = h
                    if fps > 0:
                        info["fps"] = round(fps, 2)
                    if fps > 0 and frames > 0:
                        info["duration_sec"] = round(frames / fps, 2)
                    if w > 0 and h > 0:
                        info["aspect"] = round(w / h, 2)
            except Exception:
                pass
            finally:
                if cap is not None:
                    cap.release()
        elif Image is not None and ext not in BROWSER_NATIVE_THUMB_EXTS:
            try:
                with Image.open(io_path) as img:
                    w, h = img.size
                    info["width"] = w
                    info["height"] = h
                    info["format"] = img.format or ext.upper().lstrip(".")
                    info["mode"] = img.mode
                    if w > 0 and h > 0:
                        info["megapixels"] = round((w * h) / 1_000_000, 2)
                        info["aspect"] = round(w / h, 2)
                    n_frames = getattr(img, "n_frames", 1)
                    if n_frames and n_frames > 1:
                        info["frames"] = n_frames
            except Exception:
                pass
        return info
