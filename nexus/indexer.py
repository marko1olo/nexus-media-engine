from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from typing import Any, Callable

from .config import (
    ALLOWED_EXTENSIONS,
    CACHE_DIR,
    CACHE_VERSION,
    DEFAULT_BG_AUDIO,
    FAVORITES_DIR,
    FAVORITES_MAP_FILE,
    INDEX_CACHE_FILE,
    SKIP_DIR_NAMES,
    SettingsStore,
)
from .io_utils import (
    atomic_write_json,
    fast_key,
    is_reparse_point,
    is_within_dir,
    load_json,
    norm_case_path,
    norm_rel,
    resolve_safe_rel,
    strip_win_prefix,
    win_io_path,
)
from .models import MediaItem

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    HAS_WATCHDOG = True
except ImportError:
    HAS_WATCHDOG = False
    FileSystemEventHandler = object
    Observer = None


def rebuild_folders_and_stats(
    items: list[MediaItem],
    extra_dirs: set[str] | None = None,
    scan_ms: float = 0.0,
    errors: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dir_direct_counts: dict[str, int] = {"": 0}
    dir_children: dict[str, set[str]] = {"": set()}

    def ensure_node(rel_folder: str) -> None:
        if rel_folder in dir_direct_counts:
            return
        dir_direct_counts[rel_folder] = 0
        dir_children.setdefault(rel_folder, set())
        parent = rel_folder.rsplit("/", 1)[0] if "/" in rel_folder else ""
        ensure_node(parent)
        dir_children.setdefault(parent, set()).add(rel_folder)

    if extra_dirs:
        for d in extra_dirs:
            if d:
                ensure_node(d)

    images = videos = gifs = root_files = subfolder_files = total_size = 0
    for it in items:
        f = it.folder
        ensure_node(f)
        dir_direct_counts[f] = dir_direct_counts.get(f, 0) + 1
        if f:
            subfolder_files += 1
        else:
            root_files += 1
        kc = it.kc
        if kc == 2:
            videos += 1
        elif kc == 1:
            gifs += 1
        else:
            images += 1
        total_size += it.size

    recursive_counts: dict[str, int] = {}

    def compute_rec(rel_folder: str) -> int:
        if rel_folder in recursive_counts:
            return recursive_counts[rel_folder]
        total = dir_direct_counts.get(rel_folder, 0)
        for child in dir_children.get(rel_folder, ()):
            total += compute_rec(child)
        recursive_counts[rel_folder] = total
        return total

    compute_rec("")

    folders_tree: list[dict[str, Any]] = []
    empty_folders = 0

    def walk_tree(parent_rel: str, depth: int) -> None:
        nonlocal empty_folders
        children = sorted(dir_children.get(parent_rel, ()), key=lambda p: p.rsplit("/", 1)[-1].lower())
        for child in children:
            rc = recursive_counts.get(child, 0)
            dc = dir_direct_counts.get(child, 0)
            if rc == 0:
                empty_folders += 1
            folders_tree.append({
                "path": child,
                "name": child.rsplit("/", 1)[-1],
                "depth": depth,
                "count": rc,
                "direct_count": dc,
            })
            walk_tree(child, depth + 1)

    walk_tree("", 0)
    non_empty = sum(1 for f in folders_tree if f["count"] > 0)

    stats = {
        "total": len(items),
        "images": images,
        "videos": videos,
        "gifs": gifs,
        "root_files": root_files,
        "subfolder_files": subfolder_files,
        "folders_count": non_empty,
        "all_folders_count": len(folders_tree),
        "empty_folders": empty_folders,
        "total_size": total_size,
        "scan_ms": round(scan_ms, 1),
        "errors": errors,
        "indexed_at": time.time(),
    }
    return folders_tree, stats


def scan_directory_recursive(base_dir: str) -> tuple[str, list[MediaItem], dict[str, MediaItem], list[dict[str, Any]], dict[str, Any]]:
    t0 = time.perf_counter()
    base_abs = os.path.normpath(os.path.abspath(base_dir))
    base_norm_prefix = fast_key(base_abs).rstrip(os.sep) + os.sep
    base_io = win_io_path(base_abs)

    items: list[MediaItem] = []
    all_dirs: set[str] = set()
    seen_dirs: set[tuple[int, int]] = set()
    errors = 0

    excluded_roots = {
        norm_case_path(CACHE_DIR),
        norm_case_path(FAVORITES_DIR),
    }

    stack: list[tuple[str, str]] = [(base_io, "")]

    while stack:
        cur_io, cur_rel = stack.pop()
        try:
            st_dir = os.stat(cur_io)
            dir_key = (st_dir.st_dev, st_dir.st_ino)
            if dir_key != (0, 0):
                if dir_key in seen_dirs:
                    continue
                seen_dirs.add(dir_key)
        except OSError:
            errors += 1
            continue

        try:
            with os.scandir(cur_io) as it:
                for entry in it:
                    try:
                        name = entry.name
                        if name.startswith(".") or is_reparse_point(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() in SKIP_DIR_NAMES:
                                continue
                            clean_cur = strip_win_prefix(entry.path)
                            if norm_case_path(clean_cur) in excluded_roots:
                                continue
                            child_rel = f"{cur_rel}/{name}" if cur_rel else name
                            all_dirs.add(child_rel)
                            stack.append((entry.path, child_rel))
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in ALLOWED_EXTENSIONS:
                                continue
                            st = entry.stat(follow_symlinks=False)
                            items.append(MediaItem(base_abs, cur_rel, name, ext, st.st_mtime, st.st_size, base_norm_prefix))
                    except OSError:
                        errors += 1
        except OSError:
            errors += 1

    scan_ms = (time.perf_counter() - t0) * 1000
    folders_tree, stats = rebuild_folders_and_stats(items, extra_dirs=all_dirs, scan_ms=scan_ms, errors=errors)
    by_rel = {it.rel: it for it in items}
    return base_abs, items, by_rel, folders_tree, stats


class FavoritesStore:
    """Collision-safe favorites store backed by FAVORITES/ and a JSON map."""

    def __init__(self, fav_dir: str = FAVORITES_DIR, map_file: str = FAVORITES_MAP_FILE) -> None:
        self.fav_dir = fav_dir
        self._map_file = map_file
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._inflight_keys: set[str] = set()
        self._pending_dests: set[str] = set()
        self._map: dict[str, str] = {}
        self.version = 1
        self._cache: dict[str, Any] = {"version": -1, "dir_mtime_ns": -1, "items": [], "by_rel": {}}
        self._load()

    def _load(self) -> None:
        raw = load_json(self._map_file, {})
        cleaned: dict[str, str] = {}
        if isinstance(raw, dict):
            for src_norm, fname in raw.items():
                if isinstance(src_norm, str) and isinstance(fname, str):
                    if os.path.isfile(os.path.join(self.fav_dir, fname)):
                        cleaned[fast_key(src_norm)] = fname
        self._map = cleaned

    def keys_snapshot(self) -> set[str]:
        with self._lock:
            return set(self._map.keys())

    def get_items_cached(self) -> tuple[list[MediaItem], dict[str, MediaItem]]:
        with self._lock:
            ver = self.version
        try:
            dir_mtime_ns = os.stat(self.fav_dir).st_mtime_ns
        except OSError:
            dir_mtime_ns = -1
        if self._cache["version"] == ver and self._cache["dir_mtime_ns"] == dir_mtime_ns:
            return self._cache["items"], self._cache["by_rel"]
        _, items, by_rel, _, _ = scan_directory_recursive(self.fav_dir)
        self._cache = {
            "version": ver,
            "dir_mtime_ns": dir_mtime_ns,
            "items": items,
            "by_rel": by_rel,
        }
        return items, by_rel

    def count(self) -> int:
        items, _ = self.get_items_cached()
        return len(items)

    def _save_locked(self, on_change: Callable[[], None] | None) -> None:
        self.version += 1
        atomic_write_json(self._map_file, self._map)
        if on_change:
            on_change()

    def _make_filename_locked(self, src_path: str) -> str:
        base_name = os.path.basename(src_path)
        stem, ext = os.path.splitext(base_name)
        norm_src = fast_key(src_path)
        short_hash = hashlib.blake2b(norm_src.encode("utf-8"), digest_size=4).hexdigest()
        dest = os.path.join(self.fav_dir, base_name)
        taken_by_other = (
            (os.path.exists(dest) and self._map.get(norm_src) != base_name)
            or (base_name.lower() in self._pending_dests)
        )
        if taken_by_other:
            return f"{stem}__{short_hash}{ext}"
        return base_name

    def toggle(
        self,
        abs_path: str,
        actual_scope: str,
        mode: str = "toggle",
        on_change: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], int]:
        if actual_scope == "fav":
            if mode == "add":
                return {"success": True, "fav": True, "fav_count": self.count(), "msg": "Уже в Избранном"}, 200
            fav_key = fast_key(abs_path)
            with self._cond:
                while fav_key in self._inflight_keys:
                    self._cond.wait()
                self._inflight_keys.add(fav_key)
            try:
                try:
                    os.remove(win_io_path(abs_path))
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    return {"success": False, "msg": str(exc)}, 500
                fav_basename = os.path.basename(abs_path)
                with self._cond:
                    for k in [k for k, v in self._map.items() if v == fav_basename]:
                        self._map.pop(k, None)
                    self._save_locked(on_change)
                return {"success": True, "fav": False, "removed": True, "fav_count": self.count(), "msg": "Убрано из Избранного"}, 200
            finally:
                with self._cond:
                    self._inflight_keys.discard(fav_key)
                    self._cond.notify_all()

        norm_src = fast_key(abs_path)
        reserved_dest_l = ""
        # Serialize concurrent ops on the same source key and reserve dest names under Condition,
        # while performing actual file copy/remove OUTSIDE the lock so 200MB videos never block the server.
        with self._cond:
            while norm_src in self._inflight_keys:
                self._cond.wait()
            self._inflight_keys.add(norm_src)
            existing_fname = self._map.get(norm_src)
            already = bool(existing_fname and os.path.isfile(os.path.join(self.fav_dir, existing_fname)))
            if already and mode in ("toggle", "remove"):
                action = "remove"
                fname = existing_fname
                dest = os.path.join(self.fav_dir, fname)
                reserved_dest_l = fname.lower()
                self._pending_dests.add(reserved_dest_l)
            elif already and mode == "add":
                self._inflight_keys.discard(norm_src)
                self._cond.notify_all()
                return {"success": True, "fav": True, "fav_count": self.count(), "msg": "Уже в Избранном"}, 200
            elif not already and mode == "remove":
                self._inflight_keys.discard(norm_src)
                self._cond.notify_all()
                return {"success": True, "fav": False, "fav_count": self.count(), "msg": "Файла нет в Избранном"}, 200
            else:
                fname = self._make_filename_locked(abs_path)
                dest = os.path.join(self.fav_dir, fname)
                reserved_dest_l = fname.lower()
                self._pending_dests.add(reserved_dest_l)
                action = "add"

        try:
            if action == "remove":
                try:
                    os.remove(dest)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    return {"success": False, "msg": str(exc)}, 500
                with self._cond:
                    self._map.pop(norm_src, None)
                    self._save_locked(on_change)
                return {"success": True, "fav": False, "fav_count": self.count(), "msg": "Убрано из Избранного"}, 200

            tmp_dest = f"{dest}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                shutil.copy2(win_io_path(abs_path), tmp_dest)
                os.replace(tmp_dest, dest)
            except OSError as exc:
                try:
                    if os.path.exists(tmp_dest):
                        os.remove(tmp_dest)
                except OSError:
                    pass
                return {"success": False, "msg": str(exc)}, 500
            with self._cond:
                self._map[norm_src] = fname
                self._save_locked(on_change)
            return {"success": True, "fav": True, "fav_count": self.count(), "msg": "Добавлено в Избранное"}, 200
        finally:
            with self._cond:
                self._inflight_keys.discard(norm_src)
                if reserved_dest_l:
                    self._pending_dests.discard(reserved_dest_l)
                self._cond.notify_all()


class IndexStore:
    """In-memory slotted index with compact disk cache and live watchdog sync."""

    def __init__(self, settings: SettingsStore, favorites: FavoritesStore, cache_file: str = INDEX_CACHE_FILE) -> None:
        self._settings = settings
        self._favorites = favorites
        self._cache_file = cache_file
        self._lock = threading.Lock()
        self._persist_lock = threading.Lock()
        self._persist_timer: threading.Timer | None = None
        self._listeners: list[Callable[[], None]] = []

        self.version = 0
        self.base_dir = ""
        self.items: list[MediaItem] = []
        self.by_rel: dict[str, MediaItem] = {}
        self.folders: list[dict[str, Any]] = []
        self._content_fp: tuple[frozenset[tuple[str, int, int]], frozenset[str]] | None = None
        self.stats: dict[str, Any] = {
            "total": 0, "images": 0, "videos": 0, "gifs": 0,
            "root_files": 0, "subfolder_files": 0, "folders_count": 0,
            "all_folders_count": 0, "empty_folders": 0, "total_size": 0,
            "scan_ms": 0.0, "errors": 0, "indexed_at": 0.0,
        }
        self.scanning = False

    def add_invalidation_listener(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def _notify_changed(self) -> None:
        for fn in self._listeners:
            fn()

    def snapshot(self) -> tuple[int, str, list[MediaItem], dict[str, MediaItem], list[dict[str, Any]], dict[str, Any], bool]:
        with self._lock:
            return (
                self.version,
                self.base_dir or self._settings.base_dir,
                self.items,
                self.by_rel,
                list(self.folders),
                dict(self.stats),
                self.scanning,
            )

    def _persist_now(self) -> None:
        with self._lock:
            if not self.base_dir:
                return
            payload = {
                "v": CACHE_VERSION,
                "base_dir": self.base_dir,
                "dirs": [f["path"] for f in self.folders],
                "rows": [[it.rel, it.ext, it.time, it.size] for it in self.items],
                "stats": self.stats,
            }
        atomic_write_json(self._cache_file, payload)

    def schedule_persist(self, delay_sec: float = 0.8) -> None:
        with self._persist_lock:
            if self._persist_timer is not None:
                self._persist_timer.cancel()
            t = threading.Timer(delay_sec, self._persist_now)
            t.daemon = True
            self._persist_timer = t
            t.start()

    @staticmethod
    def _make_fingerprint(items: list[MediaItem], folders_tree: list[dict[str, Any]]) -> tuple[frozenset[tuple[str, int, int]], frozenset[str]]:
        return (
            frozenset((it.rel, int(it.time), it.size) for it in items),
            frozenset(f["path"] for f in folders_tree),
        )

    def load_from_disk(self, expected_base_dir: str) -> bool:
        raw = load_json(self._cache_file, None)
        if not isinstance(raw, dict) or raw.get("v") != CACHE_VERSION:
            return False
        cached_base = raw.get("base_dir", "")
        if not cached_base or norm_case_path(cached_base) != norm_case_path(expected_base_dir):
            return False
        rows = raw.get("rows")
        if not isinstance(rows, list):
            return False

        t0 = time.perf_counter()
        base_abs = os.path.normpath(os.path.abspath(cached_base))
        base_norm_prefix = fast_key(base_abs).rstrip(os.sep) + os.sep
        items: list[MediaItem] = []
        by_rel: dict[str, MediaItem] = {}
        append_item = items.append
        for row in rows:
            if not isinstance(row, list) or len(row) != 4:
                continue
            rel, ext, mtime, size = row
            slash = rel.rfind("/")
            if slash >= 0:
                cur_rel, name = rel[:slash], rel[slash + 1:]
            else:
                cur_rel, name = "", rel
            rec = MediaItem(base_abs, cur_rel, name, ext, float(mtime), int(size), base_norm_prefix)
            append_item(rec)
            by_rel[rel] = rec

        extra_dirs = set(raw.get("dirs", [])) if isinstance(raw.get("dirs"), list) else set()
        folders_tree, stats = rebuild_folders_and_stats(items, extra_dirs=extra_dirs, scan_ms=(time.perf_counter() - t0) * 1000)
        fp = self._make_fingerprint(items, folders_tree)
        with self._lock:
            self.version += 1
            self.base_dir = base_abs
            self.items = items
            self.by_rel = by_rel
            self.folders = folders_tree
            self._content_fp = fp
            self.stats = stats
        self._notify_changed()
        return True

    def refresh(self, base_dir: str | None = None, async_persist: bool = True) -> dict[str, Any]:
        target_dir = base_dir or self._settings.base_dir
        with self._lock:
            self.scanning = True
        try:
            base_abs, items, by_rel, folders_tree, stats = scan_directory_recursive(target_dir)
            new_fp = self._make_fingerprint(items, folders_tree)
            changed = True
            with self._lock:
                same_root = bool(self.base_dir) and norm_case_path(self.base_dir) == norm_case_path(base_abs)
                if same_root and self.version > 0 and self._content_fp == new_fp:
                    # Keep version & all downstream Cluster/Mix/NaturalSort caches hot when disk is unchanged.
                    self.stats = stats
                    self.scanning = False
                    changed = False
                else:
                    self.version += 1
                    self.base_dir = base_abs
                    self.items = items
                    self.by_rel = by_rel
                    self.folders = folders_tree
                    self._content_fp = new_fp
                    self.stats = stats
                    self.scanning = False
            if changed:
                self._notify_changed()
                if async_persist:
                    self.schedule_persist(0.5)
                else:
                    self._persist_now()
            return stats
        except Exception:
            with self._lock:
                self.scanning = False
            raise

    def ensure_ready(self) -> None:
        base_dir = self._settings.base_dir
        with self._lock:
            same = bool(self.base_dir) and norm_case_path(self.base_dir) == norm_case_path(base_dir)
            has_data = self.version > 0
        if same and has_data:
            return
        if self.load_from_disk(base_dir):
            threading.Thread(target=self.refresh, args=(base_dir, True), daemon=True).start()
            return
        self.refresh(base_dir, async_persist=True)

    def apply_fs_batch(self, base_abs: str, ops: list[tuple[str, str]]) -> bool:
        base_norm = norm_case_path(base_abs)
        changed = False
        with self._lock:
            if norm_case_path(self.base_dir or "") != base_norm:
                return False
            by_rel = self.by_rel
            for rel, op in ops:
                if op == "del_dir":
                    prefix = rel + "/"
                    for k in [k for k in by_rel if k.startswith(prefix)]:
                        by_rel.pop(k, None)
                        changed = True
                elif op == "del":
                    if by_rel.pop(rel, None) is not None:
                        changed = True
                elif op == "upsert":
                    abs_p = os.path.join(base_abs, rel.replace("/", os.sep))
                    try:
                        st = os.stat(win_io_path(abs_p))
                        if st.st_size <= 0:
                            continue
                        cur_rel, name = rel.rsplit("/", 1) if "/" in rel else ("", rel)
                        ext = os.path.splitext(name)[1].lower()
                        rec = MediaItem(base_abs, cur_rel, name, ext, st.st_mtime, st.st_size)
                        old = by_rel.get(rel)
                        if not old or old.tkey != rec.tkey:
                            by_rel[rel] = rec
                            changed = True
                    except OSError:
                        continue
            if changed:
                new_items = list(by_rel.values())
                extra_dirs = {f["path"] for f in self.folders}
                folders_tree, stats = rebuild_folders_and_stats(new_items, extra_dirs=extra_dirs)
                self.items = new_items
                self.folders = folders_tree
                self._content_fp = self._make_fingerprint(new_items, folders_tree)
                self.stats = stats
                self.version += 1
        if changed:
            self._notify_changed()
            self.schedule_persist(2.0)
        return changed

    def resolve_allowed(self, path_arg: str | None, scope_arg: str | None, rel_arg: str | None, audio_dir: str) -> tuple[str | None, str, MediaItem | None]:
        base_dir = self._settings.base_dir
        if rel_arg:
            scope = scope_arg or "base"
            rel_n = norm_rel(rel_arg)
            if scope == "audio":
                resolved = resolve_safe_rel(audio_dir, rel_n)
                if resolved and os.path.isfile(win_io_path(resolved)):
                    return resolved, "audio", None
                if rel_n == os.path.basename(DEFAULT_BG_AUDIO) and os.path.isfile(DEFAULT_BG_AUDIO):
                    return DEFAULT_BG_AUDIO, "audio", None
                return None, "audio", None
            if scope == "fav":
                _, fav_by_rel = self._favorites.get_items_cached()
                rec = fav_by_rel.get(rel_n)
                if rec:
                    return os.path.join(self._favorites.fav_dir, rel_n.replace("/", os.sep)), "fav", rec
                resolved = resolve_safe_rel(self._favorites.fav_dir, rel_n)
                if resolved and os.path.isfile(win_io_path(resolved)):
                    return resolved, "fav", None
                return None, "fav", None

            with self._lock:
                rec = self.by_rel.get(rel_n)
                idx_base = self.base_dir or base_dir
            if rec:
                return os.path.join(idx_base, rel_n.replace("/", os.sep)), "base", rec
            resolved = resolve_safe_rel(base_dir, rel_n)
            if resolved and os.path.isfile(win_io_path(resolved)):
                return resolved, "base", None
            return None, "base", None

        if not path_arg or "\x00" in path_arg:
            return None, "base", None
        if is_within_dir(path_arg, self._favorites.fav_dir) and os.path.isfile(win_io_path(path_arg)):
            return path_arg, "fav", None
        if is_within_dir(path_arg, base_dir) and os.path.isfile(win_io_path(path_arg)):
            return path_arg, "base", None
        if is_within_dir(path_arg, audio_dir) and os.path.isfile(win_io_path(path_arg)):
            return path_arg, "audio", None
        if norm_case_path(path_arg) == norm_case_path(DEFAULT_BG_AUDIO) and os.path.isfile(DEFAULT_BG_AUDIO):
            return DEFAULT_BG_AUDIO, "audio", None
        return None, "base", None


class _LiveIndexHandler(FileSystemEventHandler):
    def __init__(self, index: IndexStore, base_abs: str) -> None:
        super().__init__()
        self._index = index
        self.base_abs = os.path.normpath(os.path.abspath(base_abs))
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._loop, daemon=True, name="NexusLiveWatcher")
        self._worker.start()

    def _rel_if_valid(self, abs_path: str) -> str | None:
        clean = strip_win_prefix(abs_path)
        try:
            if not is_within_dir(clean, self.base_abs):
                return None
            rel = os.path.relpath(clean, self.base_abs).replace("\\", "/")
            if rel.startswith("..") or any(part.startswith(".") for part in rel.split("/")):
                return None
            if any(part.lower() in SKIP_DIR_NAMES for part in rel.split("/")[:-1]):
                return None
            return rel
        except (ValueError, OSError):
            return None

    def _enqueue(self, path: str, op: str) -> None:
        with self._lock:
            self._pending[path] = (op, time.time())

    def on_created(self, event: Any) -> None:
        if not getattr(event, "is_directory", False) and os.path.splitext(event.src_path)[1].lower() in ALLOWED_EXTENSIONS:
            self._enqueue(event.src_path, "upsert")

    def on_modified(self, event: Any) -> None:
        if not getattr(event, "is_directory", False) and os.path.splitext(event.src_path)[1].lower() in ALLOWED_EXTENSIONS:
            self._enqueue(event.src_path, "upsert")

    def on_deleted(self, event: Any) -> None:
        if getattr(event, "is_directory", False):
            self._enqueue(event.src_path, "del_dir")
        elif os.path.splitext(event.src_path)[1].lower() in ALLOWED_EXTENSIONS:
            self._enqueue(event.src_path, "del")

    def on_moved(self, event: Any) -> None:
        if getattr(event, "is_directory", False):
            self._enqueue(event.src_path, "rescan")
        else:
            self._enqueue(event.src_path, "del")
            if os.path.splitext(event.dest_path)[1].lower() in ALLOWED_EXTENSIONS:
                self._enqueue(event.dest_path, "upsert")

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.45)
            now = time.time()
            raw_batch: list[tuple[str, str]] = []
            with self._lock:
                for p, (op, ts) in list(self._pending.items()):
                    if now - ts >= 0.7:
                        raw_batch.append((p, op))
                        del self._pending[p]
            if not raw_batch:
                continue
            if any(op == "rescan" for _, op in raw_batch):
                self._index.refresh(self.base_abs, async_persist=True)
                continue
            ops: list[tuple[str, str]] = []
            for abs_p, op in raw_batch:
                rel = self._rel_if_valid(abs_p)
                if rel:
                    ops.append((rel, op))
            if ops:
                self._index.apply_fs_batch(self.base_abs, ops)

    def stop(self) -> None:
        self._stop.set()


class LiveWatcher:
    def __init__(self, index: IndexStore) -> None:
        self._index = index
        self._lock = threading.Lock()
        self._obs: Any = None
        self._handler: _LiveIndexHandler | None = None
        self._watched_dir = ""

    @property
    def active(self) -> bool:
        with self._lock:
            return self._obs is not None and self._obs.is_alive()

    def start(self, target_dir: str) -> None:
        if not HAS_WATCHDOG or not os.path.isdir(target_dir):
            return
        norm_t = os.path.normpath(os.path.abspath(target_dir))
        with self._lock:
            if self._obs is not None and norm_case_path(self._watched_dir) == norm_case_path(norm_t):
                return
            self._stop_locked()
            try:
                handler = _LiveIndexHandler(self._index, norm_t)
                obs = Observer()
                obs.schedule(handler, norm_t, recursive=True)
                obs.start()
                self._handler = handler
                self._obs = obs
                self._watched_dir = norm_t
            except Exception as exc:
                print(f"[WARN] Live watcher failed: {exc}")

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self._handler is not None:
            self._handler.stop()
            self._handler = None
        if self._obs is not None:
            try:
                self._obs.stop()
                self._obs.join(timeout=1.5)
            except Exception:
                pass
            self._obs = None
        self._watched_dir = ""
