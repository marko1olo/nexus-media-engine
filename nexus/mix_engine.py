from __future__ import annotations

import gzip
import random
import threading
from collections import OrderedDict, defaultdict
from typing import Any

from .clustering import ClusterCache, DuplicateScanner, build_group_wire_meta, build_local_bursts
from .config import EXT_LIST, FOLDER_ALL, FOLDER_FAV, FOLDER_ROOT, MIX_MODES, SettingsStore
from .indexer import FavoritesStore, IndexStore
from .io_utils import json_dumps_bytes, natural_key, norm_rel
from .media_cache import MediaCache
from .models import MediaItem

SORTED_CACHE_MAX = 16
WIRE_CACHE_MAX = 18
NAT_CACHE_MAX = 60000


def _interleave_buckets(
    primary: list[list[MediaItem]],
    secondary: list[list[MediaItem]],
    rng: random.Random,
    ratio_min: int = 2,
    ratio_max: int = 4,
) -> list[MediaItem]:
    """Spreads high-value chapters (series / subfolders) evenly through singles/root bursts."""
    rng.shuffle(primary)
    rng.shuffle(secondary)
    if not primary:
        return [it for ch in secondary for it in ch]
    if not secondary:
        return [it for ch in primary for it in ch]

    out: list[MediaItem] = []
    pi = 0
    si = 0
    # Start directly with a primary chapter so mixes feel rich from slide 1
    out.extend(primary[pi])
    pi += 1
    while pi < len(primary) and si < len(secondary):
        gap = rng.randint(ratio_min, ratio_max)
        for _ in range(gap):
            if si >= len(secondary):
                break
            out.extend(secondary[si])
            si += 1
        out.extend(primary[pi])
        pi += 1
    while pi < len(primary):
        out.extend(primary[pi])
        pi += 1
    while si < len(secondary):
        out.extend(secondary[si])
        si += 1
    return out


def _avoid_adjacent_folder(singles: list[MediaItem], rng: random.Random) -> list[list[MediaItem]]:
    """Shuffles singles while reducing consecutive items from the exact same subfolder."""
    rng.shuffle(singles)
    if len(singles) <= 3:
        return [[it] for it in singles]
    out: list[MediaItem] = []
    deferred: list[MediaItem] = []
    last_f = None
    for it in singles:
        if it.folder and it.folder == last_f:
            deferred.append(it)
            continue
        out.append(it)
        last_f = it.folder
    for it in deferred:
        out.append(it)
    return [[it] for it in out]


def _spread_smart_semi(items: list[MediaItem], cinfo: dict[str, Any], rng: random.Random) -> list[MediaItem]:
    """Semi-random anti-repeat waves + even motion (video/GIF) interleaving."""
    series_map = cinfo["series_by_rel"]
    burst_map = cinfo["burst_by_rel"]
    photos = [it for it in items if it.kc == 0]
    motion = [it for it in items if it.kc != 0]

    def _interleave(pool: list[MediaItem]) -> list[MediaItem]:
        if len(pool) <= 2:
            out = list(pool)
            rng.shuffle(out)
            return out
        buckets: dict[str, list[MediaItem]] = defaultdict(list)
        for it in pool:
            s_info = series_map.get(it.rel)
            if s_info:
                bk = s_info[0]
            elif it.folder:
                bk = "dir:" + it.folder
            else:
                b_info = burst_map.get(it.rel)
                bk = b_info[0] if b_info else "s:" + it.rel
            buckets[bk].append(it)

        active: list[tuple[str, list[MediaItem]]] = []
        for bk, bl in buckets.items():
            rng.shuffle(bl)
            active.append((bk, bl))
        rng.shuffle(active)

        result: list[MediaItem] = []
        last_bk = ""
        while active:
            rng.shuffle(active)
            if len(active) > 1 and active[0][0] == last_bk:
                active[0], active[1] = active[1], active[0]
            next_active: list[tuple[str, list[MediaItem]]] = []
            for bk, bl in active:
                if bk == last_bk and len(active) > 1:
                    next_active.append((bk, bl))
                    continue
                result.append(bl.pop())
                last_bk = bk
                if bl:
                    next_active.append((bk, bl))
            active = next_active
        return result

    photo_seq = _interleave(photos)
    motion_seq = _interleave(motion)
    if not motion_seq:
        return photo_seq
    if not photo_seq:
        return motion_seq

    step = len(photo_seq) / float(len(motion_seq))
    merged: list[MediaItem] = []
    mi = 0
    next_at = max(2, int(step * rng.uniform(0.5, 1.1)))
    for pi, pit in enumerate(photo_seq):
        merged.append(pit)
        if mi < len(motion_seq) and (pi + 1) >= next_at:
            merged.append(motion_seq[mi])
            mi += 1
            next_at = pi + 1 + max(2, int(step * rng.uniform(0.75, 1.25)))
    while mi < len(motion_seq):
        merged.append(motion_seq[mi])
        mi += 1
    return merged


class MixEngine:
    """Playlist filtering, deterministic seeded mixes, LRU sorted & gzipped wire caches."""

    def __init__(
        self,
        settings: SettingsStore,
        index: IndexStore,
        favorites: FavoritesStore,
        clusters: ClusterCache,
        dups: DuplicateScanner,
        media_cache: MediaCache,
    ) -> None:
        self._settings = settings
        self._index = index
        self._favorites = favorites
        self._clusters = clusters
        self._dups = dups
        self._media_cache = media_cache

        self._lock = threading.Lock()
        self._sorted_cache: OrderedDict[tuple[Any, ...], tuple[list[MediaItem], int, dict[str, tuple[str, str, int, int]] | None]] = OrderedDict()
        self._wire_cache: OrderedDict[tuple[Any, ...], tuple[bytes, bytes | None]] = OrderedDict()
        self._nat_cache: dict[str, tuple[tuple[int, int | str], ...]] = {}

    def _nat(self, name: str) -> tuple[tuple[int, int | str], ...]:
        cached = self._nat_cache.get(name)
        if cached is not None:
            return cached
        val = natural_key(name)
        if len(self._nat_cache) < NAT_CACHE_MAX:
            self._nat_cache[name] = val
        return val

    def invalidate(self) -> None:
        with self._lock:
            self._sorted_cache.clear()
            self._wire_cache.clear()
            self._nat_cache.clear()

    def invalidate_favorites(self) -> None:
        """Toggling a favorite only changes row[5] and scope='fav'; keep base sorted & natural_key caches warm."""
        with self._lock:
            for k in [k for k in self._sorted_cache if k[0] == "fav"]:
                self._sorted_cache.pop(k, None)
            self._wire_cache.clear()

    def build_playlist(
        self,
        folder: str,
        sort_mode: str,
        kind_filter: str,
        query: str,
        include_sub: bool,
        group_key: str,
        fmt: str,
        offset: int,
        limit: int,
        seed: int | None,
        hide_dups: bool = False,
        want_gzip: bool = False,
    ) -> tuple[bytes, bytes | None]:
        if folder == "Все медиа":
            folder = FOLDER_ALL
        elif folder == "🔥 ИЗБРАННОЕ":
            folder = FOLDER_FAV

        is_fav = folder == FOLDER_FAV
        scope = "fav" if is_fav else "base"

        if is_fav:
            raw_items, _ = self._favorites.get_items_cached()
            base_dir = self._favorites.fav_dir
            idx_ver = self._favorites.version
            dup_content_sig = ""
        else:
            idx_ver, base_dir, raw_items, _, _, idx_stats, _ = self._index.snapshot()
            dup_content_sig = self._dups.make_sig(base_dir, idx_stats["total"], idx_stats["total_size"])

        fav_ver = self._favorites.version
        use_dups = bool(hide_dups and not is_fav)
        dup_sig = self._dups.cache_token(dup_content_sig) if use_dups else (0.0, 0)

        eff_seed = seed if sort_mode in MIX_MODES else None
        color_ver = self._media_cache.color_version if sort_mode == "flow" else 0
        can_cache = (sort_mode not in MIX_MODES) or (eff_seed is not None)
        wire_key = (scope, idx_ver, fav_ver, folder, sort_mode, kind_filter, query, include_sub, group_key, eff_seed, dup_sig, color_ver, fmt, offset, limit)
        if can_cache:
            with self._lock:
                cw = self._wire_cache.get(wire_key)
                if cw is not None:
                    self._wire_cache.move_to_end(wire_key)
                    raw_b, gz_b = cw
                    if want_gzip and gz_b is None and len(raw_b) > 24576:
                        gz_b = gzip.compress(raw_b, compresslevel=1)
                        self._wire_cache[wire_key] = (raw_b, gz_b)
                    return raw_b, gz_b

        sorted_key = (scope, idx_ver, folder, sort_mode, kind_filter, query, include_sub, group_key, eff_seed, dup_sig, color_ver)
        cached_sorted = None
        if can_cache:
            with self._lock:
                cached_sorted = self._sorted_cache.get(sorted_key)
                if cached_sorted is not None:
                    self._sorted_cache.move_to_end(sorted_key)

        if cached_sorted is not None:
            items_all, sub_cnt, meta_map = cached_sorted
        else:
            extra_dups = self._dups.extra_rels(dup_content_sig) if use_dups else set()
            items_all, sub_cnt, meta_map = self._compute(
                scope, idx_ver, base_dir, raw_items, folder, sort_mode, kind_filter, query, include_sub, group_key, eff_seed, extra_dups
            )
            if can_cache:
                with self._lock:
                    self._sorted_cache[sorted_key] = (items_all, sub_cnt, meta_map)
                    if len(self._sorted_cache) > SORTED_CACHE_MAX:
                        self._sorted_cache.popitem(last=False)

        total = len(items_all)
        window = items_all[offset:offset + limit] if limit > 0 else items_all[offset:]
        fav_keys = self._favorites.keys_snapshot()

        if fmt == "compact":
            if is_fav:
                rows = [it.to_fav_row() for it in window]
            elif not fav_keys:
                rows = [it.row0 for it in window]
            else:
                rows = [it.to_fav_row() if it.norm_key in fav_keys else it.row0 for it in window]
            payload: dict[str, Any] = {
                "fmt": "compact",
                "scope": scope,
                "base_dir": base_dir,
                "index_version": idx_ver,
                "total": total,
                "offset": offset,
                "subfolder_count": sub_cnt,
                "group_key": group_key,
                "exts": EXT_LIST,
                "rows": rows,
                "color_job": self._media_cache.color_job_status(),
            }
            g_wire = build_group_wire_meta(window, meta_map)
            if g_wire is not None:
                payload["groups"] = g_wire[0]
                payload["g"] = g_wire[1]
        else:
            out_items = [
                it.to_full_dict(
                    is_fav=True if is_fav else (it.norm_key in fav_keys),
                    group_info=meta_map.get(it.rel) if meta_map else None,
                )
                for it in window
            ]
            payload = {
                "scope": scope,
                "base_dir": base_dir,
                "index_version": idx_ver,
                "total": total,
                "offset": offset,
                "subfolder_count": sub_cnt,
                "group_key": group_key,
                "items": out_items,
                "color_job": self._media_cache.color_job_status(),
            }

        raw_bytes = json_dumps_bytes(payload)
        gz_bytes = gzip.compress(raw_bytes, compresslevel=1) if (want_gzip and len(raw_bytes) > 24576) else None
        if can_cache:
            with self._lock:
                self._wire_cache[wire_key] = (raw_bytes, gz_bytes)
                if len(self._wire_cache) > WIRE_CACHE_MAX:
                    self._wire_cache.popitem(last=False)
        return raw_bytes, gz_bytes

    def _compute(
        self,
        scope: str,
        idx_ver: int,
        base_dir: str,
        raw_items: list[MediaItem],
        folder: str,
        sort_mode: str,
        kind_filter: str,
        query: str,
        include_sub: bool,
        group_key: str,
        eff_seed: int | None,
        extra_dups: set[str],
    ) -> tuple[list[MediaItem], int, dict[str, tuple[str, str, int, int]] | None]:
        is_fav = scope == "fav"
        if is_fav or folder == FOLDER_ALL:
            filtered = list(raw_items) if (is_fav or include_sub) else [it for it in raw_items if not it.folder]
        elif folder == FOLDER_ROOT:
            filtered = [it for it in raw_items if not it.folder]
        else:
            nf = norm_rel(folder)
            prefix = nf + "/"
            if include_sub:
                filtered = [it for it in raw_items if it.folder == nf or it.folder.startswith(prefix)]
            else:
                filtered = [it for it in raw_items if it.folder == nf]

        if extra_dups:
            filtered = [it for it in filtered if it.rel not in extra_dups]

        if kind_filter == "image":
            filtered = [it for it in filtered if it.kc == 0]
        elif kind_filter == "gif":
            filtered = [it for it in filtered if it.kc == 1]
        elif kind_filter == "video":
            filtered = [it for it in filtered if it.kc == 2]
        elif kind_filter == "motion":
            filtered = [it for it in filtered if it.kc != 0]

        if query:
            terms = [t for t in query.split() if t]
            filtered = [it for it in filtered if all(t in it.name_l or t in it.folder_l for t in terms)]

        cinfo = self._clusters.get(scope, idx_ver, raw_items)
        meta_map: dict[str, tuple[str, str, int, int]] | None = cinfo["series_by_rel"]

        if group_key:
            if group_key.startswith("burst:"):
                _, bmeta = build_local_bursts(filtered)
                filtered = [it for it in filtered if bmeta.get(it.rel, ("",))[0] == group_key]
                meta_map = bmeta
            else:
                filtered = [it for it in filtered if cinfo["series_by_rel"].get(it.rel, ("",))[0] == group_key]
                filtered.sort(key=lambda it: (cinfo["series_by_rel"][it.rel][2], self._nat(it.name)))

        rng = random.Random(eff_seed) if eff_seed is not None else random.Random()

        if group_key and sort_mode in ("newest", "folder"):
            pass
        elif sort_mode == "flow":
            self._media_cache.trigger_color_scan(base_dir, filtered)
            filtered.sort(key=self._media_cache.flow_sort_key)
        elif sort_mode == "random":
            rng.shuffle(filtered)
        elif sort_mode in ("series_mix", "series_only"):
            grouped: dict[str, list[MediaItem]] = defaultdict(list)
            singles_raw: list[MediaItem] = []
            series_map = cinfo["series_by_rel"]
            for it in filtered:
                s_info = series_map.get(it.rel)
                if s_info:
                    grouped[s_info[0]].append(it)
                else:
                    singles_raw.append(it)
            series_clusters: list[list[MediaItem]] = []
            for items_g in grouped.values():
                if sort_mode == "series_only" and len(items_g) < 2:
                    continue
                items_g.sort(key=lambda it: (series_map[it.rel][2], self._nat(it.name)))
                series_clusters.append(items_g)
            if sort_mode == "series_only":
                rng.shuffle(series_clusters)
                filtered = [it for cl in series_clusters for it in cl]
            else:
                # Evenly pace full series (every 3-5 singles) so series never drown in huge solo pools
                singles_chapters = _avoid_adjacent_folder(singles_raw, rng)
                filtered = _interleave_buckets(series_clusters, singles_chapters, rng, ratio_min=3, ratio_max=5)
        elif sort_mode == "folder_mix":
            by_dir: dict[str, list[MediaItem]] = defaultdict(list)
            root_items: list[MediaItem] = []
            for it in filtered:
                if it.folder:
                    by_dir[it.folder].append(it)
                else:
                    root_items.append(it)
            sub_chapters: list[list[MediaItem]] = []
            folder_meta: dict[str, tuple[str, str, int, int]] = {}
            for fdir, flist in by_dir.items():
                flist.sort(key=lambda x: self._nat(x.name))
                sub_chapters.append(flist)
                if len(flist) >= 2:
                    lbl = fdir.rsplit("/", 1)[-1]
                    tot = len(flist)
                    for p, it in enumerate(flist, start=1):
                        folder_meta[it.rel] = (f"dir:{fdir}", lbl, p, tot)
            root_chapters: list[list[MediaItem]] = []
            if root_items:
                r_bursts, r_meta = build_local_bursts(root_items, gap_sec=90, max_chunk=12)
                root_chapters.extend(r_bursts)
                folder_meta.update(r_meta)
            # Spread subfolder chapters prominently alongside root bursts
            filtered = _interleave_buckets(sub_chapters, root_chapters, rng, ratio_min=2, ratio_max=4)
            meta_map = folder_meta
        elif sort_mode == "time_burst":
            b_clusters, b_meta = build_local_bursts(filtered)
            big_bursts = [ch for ch in b_clusters if len(ch) >= 2]
            tiny_bursts = [ch for ch in b_clusters if len(ch) < 2]
            filtered = _interleave_buckets(big_bursts, tiny_bursts, rng, ratio_min=1, ratio_max=3)
            meta_map = b_meta
        elif sort_mode == "smart_semi":
            filtered = _spread_smart_semi(filtered, cinfo, rng)
        elif sort_mode == "oldest":
            filtered.sort(key=lambda x: x.time)
        elif sort_mode == "az":
            filtered.sort(key=lambda x: self._nat(x.name))
        elif sort_mode == "za":
            filtered.sort(key=lambda x: self._nat(x.name), reverse=True)
        elif sort_mode == "size_desc":
            filtered.sort(key=lambda x: x.size, reverse=True)
        elif sort_mode == "size_asc":
            filtered.sort(key=lambda x: x.size)
        elif sort_mode == "folder":
            filtered.sort(key=lambda x: (x.folder_l, self._nat(x.name)))
        else:
            filtered.sort(key=lambda x: x.time, reverse=True)

        sub_cnt = sum(1 for it in filtered if it.folder)
        return filtered, sub_cnt, meta_map

    def get_series_catalog(self, kind: str = "all", query: str = "", sort: str = "count", offset: int = 0, limit: int = 60) -> dict[str, Any]:
        idx_ver, _, raw_items, _, _, _, _ = self._index.snapshot()
        cinfo = self._clusters.get("base", idx_ver, raw_items)
        catalog = cinfo["series_catalog"]
        if kind and kind != "all":
            if kind == "pixiv":
                # Include both page-numbered Pixiv (_pN) and illust_ID sets under Pixiv tab.
                catalog = [s for s in catalog if s["kind"] in ("pixiv", "illust")]
            else:
                catalog = [s for s in catalog if s["kind"] == kind]
        if query:
            q = query.strip().lower()
            catalog = [s for s in catalog if q in s["label"].lower() or q in s["key"].lower()]
        if sort == "latest":
            catalog = sorted(catalog, key=lambda s: -s["latest"])
        elif sort == "size":
            catalog = sorted(catalog, key=lambda s: -s["size"])
        elif sort == "az":
            catalog = sorted(catalog, key=lambda s: s["label"].lower())
        elif sort != "count":
            catalog = sorted(catalog, key=lambda s: (-s["count"], s["label"].lower()))
        total = len(catalog)
        return {
            "total": total,
            "offset": offset,
            "items": catalog[offset:offset + limit] if limit > 0 else catalog[offset:],
        }
