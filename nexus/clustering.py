from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from .config import DUPLICATES_CACHE_FILE, HASH_WORKERS
from .io_utils import atomic_write_json, load_json, natural_key, norm_case_path, win_io_path
from .models import MediaItem

_COPY_SUFFIX_RE = re.compile(r"\s*-\s*Copy(?:\s*\(\d+\))?$", re.I)
_PIXIV_PAGE_RE = re.compile(r"(?:^|[\s_\-/])(?:illust_)?(\d{5,12})(?:[-_][a-f0-9]{6,})?[_-]p(\d{1,4})(?:[_\-.\s]|$)", re.I)
_PIXIV_ILLUST_RE = re.compile(r"^illust_(\d{5,12})_(\d{8})_(\d{6})", re.I)
_YANDERE_RE = re.compile(r"^yande\.re\s+(\d+)\b", re.I)
_TG_PHOTO_RE = re.compile(r"^photo_(\d+)_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})", re.I)
_CHARA_RE = re.compile(r"^CharaStudio-(\d{4}-\d{2}-\d{2})-(\d{2})-(\d{2})-(\d{2})", re.I)
_PAREN_NUM_RE = re.compile(r"^(.*?)\s*\((\d{1,4})\)$")
_TRAIL_NUM_RE = re.compile(r"^(.*?)[ _\-]+(\d{1,4})$")
_HEX_HASH_RE = re.compile(r"^[a-f0-9\-_]{10,}$", re.I)
_GENERIC_SERIES_PREFIXES = frozenset({
    "download", "downloadedimage", "url", "image", "img", "photo", "picture",
    "file", "untitled", "sample", "frame", "video", "pic", "art", "screenshot",
    "preview", "thumb", "dsc", "pxl", "mvimg", "i", "oig", "high", "снимок",
    "tumblr", "gemini_generated_image", "image-800", "image_800", "copy",
})

TIME_BURST_GAP_SEC = 90
TIME_BURST_MAX = 16


def detect_series_candidate(folder: str, name: str) -> tuple[str, str, int | None] | None:
    """Detects natural series/albums across Pixiv, subfolders, TG bursts, CharaStudio, numbered sets."""
    if "_p" in name or "-p" in name or "_P" in name or "-P" in name:
        m = _PIXIV_PAGE_RE.search(name)
        if m:
            pid = m.group(1)
            return f"pixiv:{pid}", f"Pixiv #{pid}", int(m.group(2))

    if folder:
        slash = folder.rfind("/")
        return f"dir:{folder}", (folder[slash + 1:] if slash >= 0 else folder), None

    dot = name.rfind(".")
    stem = name[:dot] if dot > 0 else name
    if "copy" in stem.lower() and "-" in stem:
        stem = _COPY_SUFFIX_RE.sub("", stem).strip()
    else:
        stem = stem.strip()
    if not stem:
        return None

    stem_l = stem.lower()
    if stem_l.startswith("illust_"):
        m = _PIXIV_ILLUST_RE.match(stem)
        if m:
            pid = m.group(1)
            return f"illust:{pid}", f"Pixiv #{pid}", int(m.group(2) + m.group(3))
    elif stem_l.startswith("yande.re "):
        m = _YANDERE_RE.match(stem)
        if m:
            yid = m.group(1)
            return f"yandere:{yid}", f"Yande.re #{yid}", None
    elif stem_l.startswith("photo_"):
        m = _TG_PHOTO_RE.match(stem)
        if m:
            idx_num, date_s, hh_s, mm_s, _ = m.groups()
            slot_mm = (int(mm_s) // 5) * 5
            slot_key = f"{date_s}_{hh_s}-{slot_mm:02d}"
            return f"tg:{slot_key}", f"TG {date_s} {hh_s}:{slot_mm:02d}", int(idx_num)
    elif stem_l.startswith("charastudio-"):
        m = _CHARA_RE.match(stem)
        if m:
            date_s, hh_s, mm_s, ss_s = m.groups()
            return f"chara:{date_s}", f"CharaStudio {date_s}", int(hh_s + mm_s + ss_s)

    last_ch = stem[-1]
    if last_ch == ")" and "(" in stem:
        m = _PAREN_NUM_RE.match(stem)
        if m:
            prefix_raw = m.group(1).strip(" _-+")
            pdot = prefix_raw.rfind(".")
            prefix_base = (prefix_raw[:pdot] if pdot > 0 else prefix_raw).strip(" _-+")
            prefix_l = prefix_base.lower()
            if (
                len(prefix_l) >= 3
                and not prefix_l.isdigit()
                and not _HEX_HASH_RE.fullmatch(prefix_l)
                and prefix_l not in _GENERIC_SERIES_PREFIXES
                and not prefix_l.startswith(("photo_", "video_", "gemini_generated_image"))
                and not re.search(r"\d{4}-\d{2}-\d{2}$", prefix_l)
            ):
                return f"num:{prefix_l}", prefix_base, int(m.group(2))
    elif "0" <= last_ch <= "9":
        m = _TRAIL_NUM_RE.match(stem)
        if m:
            num = int(m.group(2))
            prefix_raw = m.group(1).strip(" _-+")
            prefix_l = prefix_raw.lower()
            if (
                num <= 500
                and len(prefix_l) >= 3
                and not prefix_l.isdigit()
                and not _HEX_HASH_RE.fullmatch(prefix_l)
                and prefix_l not in _GENERIC_SERIES_PREFIXES
                and not prefix_l.startswith(("photo_", "video_", "gemini_generated_image", "illust_"))
                and not re.search(r"\d{4}-\d{2}-\d{2}", prefix_l)
            ):
                return f"num:{prefix_l}", prefix_raw, num

    return None


def build_local_bursts(
    items: list[MediaItem],
    gap_sec: int = TIME_BURST_GAP_SEC,
    max_chunk: int = TIME_BURST_MAX,
) -> tuple[list[list[MediaItem]], dict[str, tuple[str, str, int, int]]]:
    ordered = sorted(items, key=lambda x: (x.time, x.name_l))
    clusters: list[list[MediaItem]] = []
    meta: dict[str, tuple[str, str, int, int]] = {}
    cur: list[MediaItem] = []
    prev_t = 0.0
    idx = 0

    def _flush() -> None:
        nonlocal cur, idx
        if not cur:
            return
        idx += 1
        clusters.append(cur)
        if len(cur) >= 2:
            try:
                lbl = datetime.fromtimestamp(cur[0].time).strftime("%Y-%m-%d %H:%M")
            except (OSError, ValueError, OverflowError):
                lbl = f"Сессия #{idx}"
            bk = f"burst:{idx}"
            total_c = len(cur)
            for p, it in enumerate(cur, start=1):
                meta[it.rel] = (bk, lbl, p, total_c)
        cur = []

    for it in ordered:
        t = it.time
        if cur and ((t - prev_t) > gap_sec or len(cur) >= max_chunk):
            _flush()
        cur.append(it)
        prev_t = t
    _flush()
    return clusters, meta


class ClusterCache:
    """Caches series & burst clustering keyed by (scope, version) with singleflight deduplication."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, int], dict[str, Any]] = {}
        self._inflight: dict[tuple[str, int], threading.Event] = {}

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def get(self, scope: str, ver: int, items: list[MediaItem]) -> dict[str, Any]:
        ck = (scope, ver)
        while True:
            with self._lock:
                cached = self._data.get(ck)
                if cached is not None:
                    return cached
                ev = self._inflight.get(ck)
                if ev is None:
                    ev = threading.Event()
                    self._inflight[ck] = ev
                    break
            ev.wait(timeout=15.0)
            with self._lock:
                cached = self._data.get(ck)
                if cached is not None:
                    return cached

        try:
            return self._compute_and_store(ck, items)
        finally:
            with self._lock:
                self._inflight.pop(ck, None)
                ev.set()

    def _compute_and_store(self, ck: tuple[str, int], items: list[MediaItem]) -> dict[str, Any]:

        raw_groups: dict[str, list[tuple[MediaItem, int | None]]] = defaultdict(list)
        labels: dict[str, str] = {}
        for it in items:
            cand = detect_series_candidate(it.folder, it.name)
            if cand is None:
                continue
            gkey, glabel, gpage = cand
            raw_groups[gkey].append((it, gpage))
            labels.setdefault(gkey, glabel)

        series_by_rel: dict[str, tuple[str, str, int, int]] = {}
        series_clusters: dict[str, list[MediaItem]] = {}
        series_catalog: list[dict[str, Any]] = []

        for gkey, members in raw_groups.items():
            if len(members) < 2:
                continue
            if gkey.startswith("num:") and len(members) > 80:
                continue
            members.sort(key=lambda pair: (pair[1] if pair[1] is not None else 10**9, natural_key(pair[0].name)))
            ordered = [p[0] for p in members]
            lbl = labels[gkey]

            if gkey.startswith(("tg:", "chara:")) and len(ordered) > 24:
                chunks = [
                    (f"{gkey}#{(ci // 24) + 1}", f"{lbl} · ч.{(ci // 24) + 1}", ordered[ci:ci + 24])
                    for ci in range(0, len(ordered), 24)
                ]
            else:
                chunks = [(gkey, lbl, ordered)]

            for skey, slbl, chunk in chunks:
                c_len = len(chunk)
                series_clusters[skey] = chunk
                for pos, it in enumerate(chunk, start=1):
                    series_by_rel[it.rel] = (skey, slbl, pos, c_len)
                cover = chunk[0]
                prefix = skey.split(":", 1)[0]
                series_catalog.append({
                    "key": skey,
                    "label": slbl,
                    "kind": prefix,
                    "count": c_len,
                    "size": sum(x.size for x in chunk),
                    "latest": max(x.time for x in chunk),
                    "cover_rel": cover.rel,
                    "cover_ext": cover.ext,
                    "cover_kind": cover.kind,
                    "videos": sum(1 for x in chunk if x.kc == 2),
                })

        series_catalog.sort(key=lambda s: (-s["count"], s["label"].lower()))

        burst_clusters, burst_by_rel = build_local_bursts(items)
        info = {
            "series_by_rel": series_by_rel,
            "series_clusters": series_clusters,
            "series_catalog": series_catalog,
            "series_count": len(series_clusters),
            "series_files": len(series_by_rel),
            "burst_by_rel": burst_by_rel,
            "burst_clusters": burst_clusters,
            "burst_count": sum(1 for c in burst_clusters if len(c) >= 2),
        }
        with self._lock:
            if len(self._data) >= 4:
                self._data.clear()
            self._data[ck] = info
        return info


def build_group_wire_meta(
    window: list[MediaItem],
    meta_map: dict[str, tuple[str, str, int, int]] | None,
) -> tuple[list[list[Any]], list[Any]] | None:
    if not meta_map:
        return None
    groups_table: list[list[Any]] = []
    group_id_to_idx: dict[str, int] = {}
    g_refs: list[Any] = [0] * len(window)
    meta_get = meta_map.get
    idx_get = group_id_to_idx.get
    tbl_append = groups_table.append
    has_any = False
    for i, it in enumerate(window):
        info = meta_get(it.rel)
        if info is None:
            continue
        has_any = True
        gkey, glabel, pos1, gtotal = info
        gi = idx_get(gkey)
        if gi is None:
            gi = len(groups_table) + 1
            group_id_to_idx[gkey] = gi
            tbl_append([gkey, glabel, gtotal])
        g_refs[i] = [gi, pos1]
    if not has_any:
        return None
    return groups_table, g_refs


def _partial_hash(path: str, size: int) -> str | None:
    try:
        with open(win_io_path(path), "rb") as f:
            head = f.read(32768)
            if size > 65536:
                f.seek(size - 32768)
                tail = f.read(32768)
            else:
                tail = b""
        return hashlib.blake2b(head + tail, digest_size=16).hexdigest()
    except OSError:
        return None


def _full_hash(path: str) -> str | None:
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(win_io_path(path), "rb") as f:
            while chunk := f.read(256 * 1024):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


class DuplicateScanner:
    """Fast 3-stage exact duplicate detector (size -> 64KB partial blake2b -> full blake2b) with disk cache."""

    def __init__(self, cache_file: str = DUPLICATES_CACHE_FILE) -> None:
        self._cache_file = cache_file
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "running": False,
            "stage": "",
            "done": 0,
            "total": 0,
            "sig": "",
            "groups": [],
            "groups_copy": [],
            "groups_cross": [],
            "groups_same": [],
            "counts": {"all": 0, "copy": 0, "cross_dir": 0, "same_dir": 0},
            "extra_rels": set(),
            "reclaimable_bytes": 0,
            "dup_files": 0,
            "scan_ms": 0.0,
            "scanned_at": 0.0,
        }
        self._load_disk_cache()

    @classmethod
    def _build_filter_index(cls, groups: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        g_copy: list[dict[str, Any]] = []
        g_cross: list[dict[str, Any]] = []
        g_same: list[dict[str, Any]] = []
        for g in groups:
            items = g.get("items") or []
            if any(_COPY_SUFFIX_RE.search(os.path.splitext(it.get("name", ""))[0]) for it in items):
                g_copy.append(g)
            folders = {it.get("folder", "") for it in items}
            if len(folders) > 1:
                g_cross.append(g)
            else:
                g_same.append(g)
        counts = {"all": len(groups), "copy": len(g_copy), "cross_dir": len(g_cross), "same_dir": len(g_same)}
        return g_copy, g_cross, g_same, counts

    @staticmethod
    def make_sig(base_dir: str, total_files: int, total_size: int) -> str:
        return f"{norm_case_path(base_dir)}|{total_files}|{total_size}"

    def _load_disk_cache(self) -> None:
        raw = load_json(self._cache_file, None)
        if not isinstance(raw, dict) or not raw.get("sig") or not isinstance(raw.get("groups"), list):
            return
        groups = raw["groups"]
        extra_rels = {
            it["rel"]
            for g in groups
            for it in g.get("items", [])
            if not it.get("keep") and it.get("rel")
        }
        g_copy, g_cross, g_same, counts = self._build_filter_index(groups)
        self._state.update({
            "sig": str(raw["sig"]),
            "groups": groups,
            "groups_copy": g_copy,
            "groups_cross": g_cross,
            "groups_same": g_same,
            "counts": counts,
            "extra_rels": extra_rels,
            "reclaimable_bytes": int(raw.get("reclaimable_bytes", 0)),
            "dup_files": int(raw.get("dup_files", len(extra_rels))),
            "scan_ms": float(raw.get("scan_ms", 0.0)),
            "scanned_at": float(raw.get("scanned_at", 0.0)),
        })

    def _persist_disk_cache(self, payload: dict[str, Any]) -> None:
        atomic_write_json(self._cache_file, payload)

    def clear(self) -> None:
        # Kept for API compatibility; staleness is tracked by content signature (base_dir|total|total_size).
        return

    def status(self, current_sig: str) -> dict[str, Any]:
        with self._lock:
            stale = not current_sig or self._state["sig"] != current_sig
            return {
                "running": self._state["running"],
                "stage": self._state["stage"],
                "done": self._state["done"],
                "total": self._state["total"],
                "ready": self._state["scanned_at"] > 0 and not stale,
                "groups_count": len(self._state["groups"]) if not stale else 0,
                "dup_files": self._state["dup_files"] if not stale else 0,
                "reclaimable_bytes": self._state["reclaimable_bytes"] if not stale else 0,
                "scan_ms": self._state["scan_ms"],
            }

    def extra_rels(self, current_sig: str) -> set[str]:
        with self._lock:
            if not current_sig or self._state["sig"] != current_sig:
                return set()
            return set(self._state["extra_rels"])

    def cache_token(self, current_sig: str) -> tuple[float, int]:
        with self._lock:
            if not current_sig or self._state["sig"] != current_sig:
                return (0.0, 0)
            return (self._state["scanned_at"], len(self._state["extra_rels"]))

    def groups(self, current_sig: str, limit: int = 120, offset: int = 0, filter_mode: str = "all") -> dict[str, Any]:
        with self._lock:
            if not current_sig or self._state["sig"] != current_sig:
                return {
                    "ready": False,
                    "running": self._state["running"],
                    "total_groups": 0,
                    "filtered_groups": 0,
                    "counts": {"all": 0, "copy": 0, "cross_dir": 0, "same_dir": 0},
                    "groups": [],
                    "reclaimable_bytes": 0,
                    "dup_files": 0,
                }
            all_g = self._state["groups"]
            if filter_mode == "copy":
                filtered = self._state["groups_copy"]
            elif filter_mode == "cross_dir":
                filtered = self._state["groups_cross"]
            elif filter_mode == "same_dir":
                filtered = self._state["groups_same"]
            else:
                filtered = all_g
                filter_mode = "all"
            return {
                "ready": True,
                "running": self._state["running"],
                "total_groups": len(all_g),
                "filtered_groups": len(filtered),
                "filter": filter_mode,
                "counts": dict(self._state["counts"]),
                "reclaimable_bytes": self._state["reclaimable_bytes"],
                "dup_files": self._state["dup_files"],
                "scan_ms": self._state["scan_ms"],
                "groups": filtered[offset:offset + limit],
            }

    def start_async(self, base_dir: str, items: list[MediaItem], current_sig: str) -> bool:
        with self._lock:
            if self._state["running"]:
                return False
            self._state.update({"running": True, "stage": "partial", "done": 0, "total": 0})
        threading.Thread(
            target=self._run,
            args=(base_dir, list(items), current_sig),
            daemon=True,
            name="NexusDupScan",
        ).start()
        return True

    def _run(self, base_dir: str, items: list[MediaItem], current_sig: str) -> None:
        t0 = time.perf_counter()
        try:
            by_sz: dict[int, list[MediaItem]] = defaultdict(list)
            for it in items:
                if it.size > 0:
                    by_sz[it.size].append(it)
            candidates = [it for grp in by_sz.values() if len(grp) >= 2 for it in grp]
            with self._lock:
                self._state.update({"stage": "partial", "done": 0, "total": len(candidates)})

            if not candidates:
                self._finish(current_sig, [], set(), 0, 0, (time.perf_counter() - t0) * 1000)
                return

            # Stage 1: parallel 64KB head+tail hash
            partial_buckets: dict[tuple[int, str], list[MediaItem]] = defaultdict(list)
            done = 0
            with ThreadPoolExecutor(max_workers=HASH_WORKERS, thread_name_prefix="NexusHash1") as pool:
                futs = [
                    (it, pool.submit(_partial_hash, os.path.join(base_dir, it.rel.replace("/", os.sep)), it.size))
                    for it in candidates
                ]
                for it, fut in futs:
                    h = fut.result()
                    if h:
                        partial_buckets[(it.size, h)].append(it)
                    done += 1
                    if done % 64 == 0:
                        with self._lock:
                            self._state["done"] = done

            # Stage 2: full blake2b verification ONLY on partial collisions (0 false positives!)
            verify_items = [it for grp in partial_buckets.values() if len(grp) >= 2 for it in grp]
            with self._lock:
                self._state.update({"stage": "full", "done": 0, "total": len(verify_items)})
            full_buckets: dict[tuple[int, str], list[MediaItem]] = defaultdict(list)
            done2 = 0
            with ThreadPoolExecutor(max_workers=HASH_WORKERS, thread_name_prefix="NexusHash2") as pool:
                futs = [
                    (it, pool.submit(_full_hash, os.path.join(base_dir, it.rel.replace("/", os.sep))))
                    for it in verify_items
                ]
                for it, fut in futs:
                    fh = fut.result()
                    if fh:
                        full_buckets[(it.size, fh)].append(it)
                    done2 += 1
                    if done2 % 24 == 0:
                        with self._lock:
                            self._state["done"] = done2

            groups_out: list[dict[str, Any]] = []
            extra_rels: set[str] = set()
            reclaimable = 0
            dup_files = 0
            for (sz, fh), grp in full_buckets.items():
                if len(grp) < 2:
                    continue
                # Prefer keeping file without " - Copy", inside a subfolder, or oldest original
                grp.sort(key=lambda x: (
                    1 if _COPY_SUFFIX_RE.search(os.path.splitext(x.name)[0]) else 0,
                    0 if x.folder else 1,
                    x.time,
                    x.name_l,
                ))
                extra = grp[1:]
                for e in extra:
                    extra_rels.add(e.rel)
                dup_files += len(extra)
                reclaimable += sz * len(extra)
                groups_out.append({
                    "hash": fh,
                    "size": sz,
                    "reclaimable": sz * len(extra),
                    "items": [
                        {"rel": x.rel, "name": x.name, "folder": x.folder, "ext": x.ext, "kind": x.kind, "time": x.time, "keep": i == 0}
                        for i, x in enumerate(grp)
                    ],
                })

            groups_out.sort(key=lambda g: -g["reclaimable"])
            self._finish(current_sig, groups_out, extra_rels, reclaimable, dup_files, (time.perf_counter() - t0) * 1000)
        except Exception as exc:
            print(f"[WARN] Duplicate scan error: {exc}")
            with self._lock:
                self._state.update({"running": False, "stage": ""})

    def _finish(
        self,
        current_sig: str,
        groups_out: list[dict[str, Any]],
        extra_rels: set[str],
        reclaimable: int,
        dup_files: int,
        scan_ms: float,
    ) -> None:
        now = time.time()
        ms = round(scan_ms, 1)
        # Persist atomically BEFORE flipping running=False so observers never race disk state.
        self._persist_disk_cache({
            "sig": current_sig,
            "groups": groups_out,
            "reclaimable_bytes": reclaimable,
            "dup_files": dup_files,
            "scan_ms": ms,
            "scanned_at": now,
        })
        g_copy, g_cross, g_same, counts = self._build_filter_index(groups_out)
        with self._lock:
            self._state.update({
                "running": False,
                "stage": "",
                "done": self._state["total"],
                "sig": current_sig,
                "groups": groups_out,
                "groups_copy": g_copy,
                "groups_cross": g_cross,
                "groups_same": g_same,
                "counts": counts,
                "extra_rels": extra_rels,
                "reclaimable_bytes": reclaimable,
                "dup_files": dup_files,
                "scan_ms": ms,
                "scanned_at": now,
            })
