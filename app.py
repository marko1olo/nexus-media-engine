import colorsys
import gzip
import hashlib
import mimetypes
import os
import random
import re
import shutil
import stat as stat_mod
import subprocess
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from typing import Any

from flask import Flask, Response, render_template, request, send_file

try:
    import orjson
except ImportError:
    orjson = None
import json

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

try:
    from PIL import Image, ImageOps
    # В реальных коллекциях встречаются арты >160 МП; повышаем лимит, чтобы не падали с DecompressionBombError
    Image.MAX_IMAGE_PIXELS = 250_000_000
except ImportError:
    Image = None
    ImageOps = None

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    HAS_WATCHDOG = True
except ImportError:
    HAS_WATCHDOG = False
    FileSystemEventHandler = object
    Observer = None

app = Flask(__name__)
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 604800

# === Пути и константы ===
DEFAULT_BASE_DIR = r"V:\Amazing_Stray_3.4_final"
GALLERY_ROOT = os.path.dirname(os.path.abspath(__file__))
FAVORITES_DIR = os.path.join(GALLERY_ROOT, "FAVORITES")
CACHE_DIR = os.path.join(GALLERY_ROOT, "cache")
THUMBNAIL_DIR = os.path.join(CACHE_DIR, "thumbnails")
AUDIO_DIR = os.path.join(GALLERY_ROOT, "audio")
SETTINGS_FILE = os.path.join(CACHE_DIR, "settings.json")
INDEX_CACHE_FILE = os.path.join(CACHE_DIR, "index_v2.json")
COLOR_CACHE_FILE = os.path.join(CACHE_DIR, "colors.json")
FAVORITES_MAP_FILE = os.path.join(CACHE_DIR, "favorites_map.json")
DEFAULT_BG_AUDIO = os.path.join(GALLERY_ROOT, "bg_audio.mp3")

os.makedirs(FAVORITES_DIR, exist_ok=True)
os.makedirs(THUMBNAIL_DIR, exist_ok=True)
os.makedirs(AUDIO_DIR, exist_ok=True)

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.jfif', '.webp', '.avif', '.bmp', '.tif', '.tiff'}
GIF_EXTENSIONS = {'.gif'}
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.mkv', '.mov', '.m4v', '.avi'}
ALLOWED_EXTENSIONS = IMAGE_EXTENSIONS | GIF_EXTENSIONS | VIDEO_EXTENSIONS
AUDIO_EXTENSIONS = {'.mp3', '.wav', '.ogg', '.flac', '.m4a', '.opus'}

# Форматы без декодера в Pillow 10.4 / OpenCV — отдаём браузеру напрямую
BROWSER_NATIVE_THUMB_EXTS = {'.avif'}

SKIP_DIR_NAMES = {
    '$recycle.bin',
    'system volume information',
    '__pycache__',
}

# Явные MIME-типы для Windows
for _mime, _ext in [
    ('image/avif', '.avif'),
    ('image/webp', '.webp'),
    ('image/jpeg', '.jfif'),
    ('image/bmp', '.bmp'),
    ('image/tiff', '.tif'),
    ('image/tiff', '.tiff'),
    ('video/webm', '.webm'),
    ('video/mp4', '.mp4'),
    ('video/mp4', '.m4v'),
    ('video/x-matroska', '.mkv'),
    ('video/quicktime', '.mov'),
    ('video/x-msvideo', '.avi'),
    ('audio/opus', '.opus'),
]:
    mimetypes.add_type(_mime, _ext)

FOLDER_ALL = "__all__"
FOLDER_FAV = "__fav__"
FOLDER_ROOT = "__root__"

FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
THUMB_MAX_SIZE = 360
THUMB_EXT = ".webp"
THUMB_MIME = "image/webp"
STREAM_CHUNK_SIZE = 256 * 1024  # 256 KB для плавного 4K-стриминга без прожорливости RAM
CACHE_VERSION = 2

# Ограничители параллелизма (на 20-поточном CPU + NVMe SSD 12 потоков фото дают 2x ускорение!)
CPU_COUNT = os.cpu_count() or 4
IMG_GEN_WORKERS = max(4, min(12, max(4, CPU_COUNT - 2)))
IMG_GEN_SEM = threading.Semaphore(IMG_GEN_WORKERS)
VID_GEN_SEM = threading.Semaphore(2)

# Стабильная таблица расширений для мгновенного compact-ответа без пересчёта словарей
EXT_LIST: list[str] = sorted(ALLOWED_EXTENSIONS)
EXT_ID_MAP: dict[str, int] = {e: i for i, e in enumerate(EXT_LIST)}

MIX_MODES = {'random', 'series_mix', 'series_only', 'folder_mix', 'time_burst', 'smart_semi'}

# Паттерны серий, настроенные по реальным именам коллекции
_NAT_SPLIT_RE = re.compile(r'(\d+)')
_COPY_SUFFIX_RE = re.compile(r'\s*-\s*Copy(?:\s*\(\d+\))?$', re.I)
_PIXIV_PAGE_RE = re.compile(r'(?:^|[\s_\-/])(?:illust_)?(\d{5,12})(?:[-_][a-f0-9]{6,})?[_-]p(\d{1,4})(?:[_\-.\s]|$)', re.I)
_PIXIV_ILLUST_RE = re.compile(r'^illust_(\d{5,12})_(\d{8})_(\d{6})', re.I)
_YANDERE_RE = re.compile(r'^yande\.re\s+(\d+)\b', re.I)
_TG_PHOTO_RE = re.compile(r'^photo_(\d+)_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})', re.I)
_TG_VIDEO_RE = re.compile(r'^video_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})', re.I)
_CHARA_RE = re.compile(r'^CharaStudio-(\d{4}-\d{2}-\d{2})-(\d{2})-(\d{2})-(\d{2})', re.I)
_PAREN_NUM_RE = re.compile(r'^(.*?)\s*\((\d{1,4})\)$')
_TRAIL_NUM_RE = re.compile(r'^(.*?)[ _\-]+(\d{1,4})$')
_HEX_HASH_RE = re.compile(r'^[a-f0-9\-_]{10,}$', re.I)
_GENERIC_SERIES_PREFIXES = {
    'download', 'downloadedimage', 'url', 'image', 'img', 'photo', 'picture',
    'file', 'untitled', 'sample', 'frame', 'video', 'pic', 'art', 'screenshot',
    'preview', 'thumb', 'dsc', 'pxl', 'mvimg', 'i', 'oig', 'high', 'снимок',
    'tumblr', 'gemini_generated_image', 'image-800', 'image_800', 'copy',
}
_TIME_BURST_GAP_SEC = 90
_TIME_BURST_MAX = 16


# === Быстрый JSON (orjson -> в 6–10x быстрее stdlib json) ===
def _json_dumps_bytes(payload: Any) -> bytes:
    if orjson is not None:
        return orjson.dumps(payload)
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _json_loads_bytes(raw: bytes) -> Any:
    if orjson is not None:
        return orjson.loads(raw)
    return json.loads(raw.decode('utf-8'))


def _atomic_write_json(target_path: str, payload: Any) -> bool:
    tmp_path = f"{target_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        raw = _json_dumps_bytes(payload)
        with open(tmp_path, 'wb') as f:
            f.write(raw)
        os.replace(tmp_path, target_path)
        return True
    except OSError as exc:
        print(f"[WARN] Failed to write {target_path}: {exc}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False


def _load_json(target_path: str, default: Any) -> Any:
    if not os.path.exists(target_path):
        return default
    try:
        with open(target_path, 'rb') as f:
            return _json_loads_bytes(f.read())
    except (OSError, ValueError) as exc:
        print(f"[WARN] Failed to load {target_path}: {exc}")
        return default


def _json_bytes_response(raw: bytes, status: int = 200, precompressed_gz: bytes | None = None) -> Response:
    accept_enc = request.headers.get('Accept-Encoding', '')
    if precompressed_gz is not None and 'gzip' in accept_enc:
        resp = Response(precompressed_gz, status=status, mimetype='application/json')
        resp.headers['Content-Encoding'] = 'gzip'
        resp.headers['Vary'] = 'Accept-Encoding'
        resp.headers['Content-Length'] = str(len(precompressed_gz))
        return resp
    if len(raw) > 24576 and 'gzip' in accept_enc:
        gz = gzip.compress(raw, compresslevel=1)
        resp = Response(gz, status=status, mimetype='application/json')
        resp.headers['Content-Encoding'] = 'gzip'
        resp.headers['Vary'] = 'Accept-Encoding'
        resp.headers['Content-Length'] = str(len(gz))
        return resp
    resp = Response(raw, status=status, mimetype='application/json')
    resp.headers['Content-Length'] = str(len(raw))
    return resp


def _json_response(payload: Any, status: int = 200) -> Response:
    return _json_bytes_response(_json_dumps_bytes(payload), status=status)


# === Пути, безопасность и MIME ===
def _win_io_path(path: str) -> str:
    """Префикс \\\\?\\ для длинных путей Windows (>= 248 символов)."""
    if os.name != 'nt' or not path:
        return path
    norm = os.path.abspath(path)
    if norm.startswith('\\\\?\\'):
        return norm
    if len(norm) >= 248:
        if norm.startswith('\\\\'):
            return '\\\\?\\UNC\\' + norm[2:]
        return '\\\\?\\' + norm
    return norm


def _strip_win_prefix(path: str) -> str:
    if path.startswith('\\\\?\\UNC\\'):
        return '\\\\' + path[8:]
    if path.startswith('\\\\?\\'):
        return path[4:]
    return path


def _norm_case_path(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _fast_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _is_within_dir(target_path: str, base_dir: str) -> bool:
    try:
        t = _norm_case_path(target_path)
        b = _norm_case_path(base_dir)
        return os.path.commonpath([t, b]) == b
    except (ValueError, OSError):
        return False


def _is_reparse_point(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, 'st_file_attributes', 0)
        return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True


def _is_local_request() -> bool:
    addr = request.remote_addr or ''
    return addr in ('127.0.0.1', '::1', 'localhost') or addr.startswith('::ffff:127.0.0.1')


def _media_kind(ext: str) -> str:
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in GIF_EXTENSIONS:
        return "gif"
    return "image"


def _kind_code(kind: str) -> int:
    if kind == "video":
        return 2
    if kind == "gif":
        return 1
    return 0


def _guess_mime(filepath: str) -> str:
    ext = os.path.splitext(filepath)[1].lower()
    if ext == '.webp':
        return 'image/webp'
    if ext == '.avif':
        return 'image/avif'
    if ext == '.jfif':
        return 'image/jpeg'
    if ext == '.mkv':
        return 'video/x-matroska'
    if ext in ('.mp4', '.m4v'):
        return 'video/mp4'
    if ext == '.webm':
        return 'video/webm'
    if ext == '.mov':
        return 'video/quicktime'
    if ext == '.avi':
        return 'video/x-msvideo'
    mime_type, _ = mimetypes.guess_type(filepath)
    return mime_type or 'application/octet-stream'


def _norm_rel(rel_path: str) -> str:
    return rel_path.replace('\\', '/').strip('/')


def _resolve_safe_rel(base_dir: str, rel_path: str) -> str | None:
    if not rel_path or '\x00' in rel_path:
        return None
    cleaned = rel_path.replace('/', os.sep).replace('\\', os.sep).lstrip(os.sep)
    candidate = os.path.normpath(os.path.join(base_dir, cleaned))
    if not _is_within_dir(candidate, base_dir):
        return None
    return candidate


def _make_thumb_key(norm_key: str, mtime: float, size: int) -> str:
    raw = f"{norm_key}|{int(mtime * 10)}|{size}|{THUMB_MAX_SIZE}".encode('utf-8')
    return hashlib.blake2b(raw, digest_size=12).hexdigest()


def _thumb_path_from_key(thumb_key: str) -> str:
    return os.path.join(THUMBNAIL_DIR, f"{thumb_key}{THUMB_EXT}")


# === Состояние, блокировки и кэши ===
SETTINGS_LOCK = threading.Lock()
INDEX_LOCK = threading.Lock()
CACHE_LOCK = threading.Lock()
FAV_LOCK = threading.Lock()
PLAYLIST_CACHE_LOCK = threading.Lock()
THUMBS_LOCK = threading.Lock()
INFLIGHT_LOCK = threading.Lock()
FAILED_LOCK = threading.Lock()
COLOR_JOB_LOCK = threading.Lock()
PREWARM_LOCK = threading.Lock()

# Реестр готовых миниатюр в RAM (0 syscall на проверку кэш-хита!)
KNOWN_THUMBS: set[str] = set()
INFLIGHT_THUMBS: dict[str, threading.Event] = {}
FAILED_THUMBS: dict[str, float] = {}
FAILED_THUMB_TTL = 600.0

# LRU-кэш отсортированных списков и сжатых ответов (сбрасывается при росте index_version/fav_version)
SORTED_LIST_CACHE: OrderedDict[tuple, tuple[list[dict[str, Any]], int, dict[str, Any] | None]] = OrderedDict()
SORTED_CACHE_MAX = 24
WIRE_CACHE: OrderedDict[tuple, tuple[bytes, bytes | None]] = OrderedDict()
WIRE_CACHE_MAX = 24

# Кэш кластеризации серий / временных сессий (инвалидируется по (scope, version))
CLUSTER_CACHE_LOCK = threading.Lock()
CLUSTER_CACHE: dict[tuple[str, int], dict[str, Any]] = {}

# Кэш избранного в RAM (с проверкой mtime папки FAVORITES на случай ручных правок)
FAV_LIST_CACHE: dict[str, Any] = {"version": -1, "dir_mtime_ns": -1, "items": [], "by_rel": {}}

# Статус фонового прогрева миниатюр и Flow
PREWARM_STATE = {"running": False, "stop": False, "done": 0, "total": 0, "errors": 0, "skipped": 0}
COLOR_JOB = {"running": False, "done": 0, "total": 0}

# Префетч-пул (тихо греет следующую страницу сетки / соседей плеера)
PREFETCH_POOL = ThreadPoolExecutor(max_workers=max(4, min(8, IMG_GEN_WORKERS)), thread_name_prefix="NexusPrefetch")
PREFETCH_QUEUE_SET: set[str] = set()
PREFETCH_SET_LOCK = threading.Lock()


def _load_known_thumbs() -> None:
    found: set[str] = set()
    try:
        with os.scandir(THUMBNAIL_DIR) as it:
            for e in it:
                name = e.name
                if name.endswith(THUMB_EXT):
                    found.add(name[:-len(THUMB_EXT)])
    except OSError:
        pass
    with THUMBS_LOCK:
        KNOWN_THUMBS.clear()
        KNOWN_THUMBS.update(found)


_load_known_thumbs()


def _load_settings() -> dict[str, Any]:
    raw = _load_json(SETTINGS_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    base_dir = str(raw.get("base_dir", DEFAULT_BASE_DIR)).strip() or DEFAULT_BASE_DIR
    if not os.path.isdir(base_dir) and os.path.isdir(DEFAULT_BASE_DIR):
        base_dir = DEFAULT_BASE_DIR
    recent_raw = raw.get("recent_dirs", [])
    recent: list[str] = []
    if isinstance(recent_raw, list):
        for p in recent_raw:
            if isinstance(p, str) and p.strip():
                norm_p = os.path.normpath(p.strip())
                if norm_p not in recent:
                    recent.append(norm_p)
    base_norm = os.path.normpath(base_dir)
    if base_norm not in recent:
        recent.insert(0, base_norm)
    return {
        "base_dir": base_norm,
        "recent_dirs": recent[:10],
        "include_subfolders": bool(raw.get("include_subfolders", True)),
    }


def _save_settings() -> None:
    with SETTINGS_LOCK:
        _atomic_write_json(SETTINGS_FILE, SETTINGS)


SETTINGS = _load_settings()

COLOR_CACHE: dict[str, list[float]] = {}


def _load_color_cache() -> None:
    global COLOR_CACHE
    raw = _load_json(COLOR_CACHE_FILE, {})
    if not isinstance(raw, dict):
        COLOR_CACHE = {}
        return
    cleaned: dict[str, list[float]] = {}
    for k, v in raw.items():
        nk = _fast_key(k)
        if isinstance(v, (int, float)):
            if v != 0.0:
                cleaned[nk] = [float(v), 0.7, 0.7]
        elif isinstance(v, list) and len(v) == 3:
            try:
                cleaned[nk] = [float(v[0]), float(v[1]), float(v[2])]
            except (TypeError, ValueError):
                pass
    COLOR_CACHE = cleaned


_load_color_cache()

FAV_MAP: dict[str, str] = {}
FAV_VERSION = 1


def _load_fav_map() -> None:
    global FAV_MAP
    raw = _load_json(FAVORITES_MAP_FILE, {})
    cleaned: dict[str, str] = {}
    if isinstance(raw, dict):
        for src_norm, fname in raw.items():
            if isinstance(src_norm, str) and isinstance(fname, str):
                if os.path.isfile(os.path.join(FAVORITES_DIR, fname)):
                    cleaned[_fast_key(src_norm)] = fname
    FAV_MAP = cleaned


def _save_fav_map() -> None:
    global FAV_VERSION
    FAV_VERSION += 1
    _atomic_write_json(FAVORITES_MAP_FILE, FAV_MAP)
    _invalidate_playlist_caches()


_load_fav_map()

# Глобальный индекс
INDEX_STATE: dict[str, Any] = {
    "version": 0,
    "base_dir": "",
    "items": [],
    "by_rel": {},   # быстрый O(1) lookup rel -> item (0 os.stat при запросе /media/thumbnail!)
    "folders": [],
    "stats": {
        "total": 0,
        "images": 0,
        "videos": 0,
        "gifs": 0,
        "root_files": 0,
        "subfolder_files": 0,
        "folders_count": 0,
        "all_folders_count": 0,
        "empty_folders": 0,
        "total_size": 0,
        "scan_ms": 0.0,
        "errors": 0,
        "indexed_at": 0.0,
    },
    "scanning": False,
}


def _invalidate_playlist_caches() -> None:
    with PLAYLIST_CACHE_LOCK:
        SORTED_LIST_CACHE.clear()
        WIRE_CACHE.clear()
    with CLUSTER_CACHE_LOCK:
        CLUSTER_CACHE.clear()


def _natural_key(text: str) -> tuple:
    parts = _NAT_SPLIT_RE.split(text.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _detect_series_candidate(folder: str, name: str) -> tuple[str, str, int | None] | None:
    """Определяет естественную серию/альбом (Pixiv, TG-сессии, CharaStudio, подпапки, нумерованные сеты)."""
    # 1. Pixiv multi-page: 102213410-hash_p10_master1200.jpg (даже если внутри ' - Copy')
    m = _PIXIV_PAGE_RE.search(name)
    if m:
        pid = m.group(1)
        return f"pixiv:{pid}", f"Pixiv #{pid}", int(m.group(2))

    # 2. Подпапка как готовая глава/сет (Black Mai Marriage, ARTIST LoonaNudes, krtnL/krtnL...)
    if folder:
        short_label = folder.rsplit('/', 1)[-1]
        return f"dir:{folder}", short_label, None

    stem = os.path.splitext(name)[0]
    stem = _COPY_SUFFIX_RE.sub('', stem).strip()

    # 3. Pixiv illust_ID_YYYYMMDD_HHMMSS
    m = _PIXIV_ILLUST_RE.match(stem)
    if m:
        pid = m.group(1)
        return f"illust:{pid}", f"Pixiv #{pid}", int(m.group(2) + m.group(3))

    # 4. Yande.re ID
    m = _YANDERE_RE.match(stem)
    if m:
        yid = m.group(1)
        return f"yandere:{yid}", f"Yande.re #{yid}", None

    # 5. Telegram photo_N_YYYY-MM-DD_HH-MM-SS -> окно по 5 минут (без гигантских 200-файловых простыней)
    m = _TG_PHOTO_RE.match(stem)
    if m:
        idx_num, date_s, hh_s, mm_s, _ = m.groups()
        slot_mm = (int(mm_s) // 5) * 5
        slot_key = f"{date_s}_{hh_s}-{slot_mm:02d}"
        return f"tg:{slot_key}", f"TG {date_s} {hh_s}:{slot_mm:02d}", int(idx_num)

    # 6. CharaStudio рендеры одного дня
    m = _CHARA_RE.match(stem)
    if m:
        date_s, hh_s, mm_s, ss_s = m.groups()
        return f"chara:{date_s}", f"CharaStudio {date_s}", int(hh_s + mm_s + ss_s)

    # 7. Нумерованные наборы: "hoshino+ (16)", "dog bride (2)"
    m = _PAREN_NUM_RE.match(stem)
    if m:
        prefix_raw = m.group(1).strip(' _-+')
        prefix_base = os.path.splitext(prefix_raw)[0].strip(' _-+')
        prefix_l = prefix_base.lower()
        if (
            len(prefix_l) >= 3
            and not prefix_l.isdigit()
            and not _HEX_HASH_RE.fullmatch(prefix_l)
            and prefix_l not in _GENERIC_SERIES_PREFIXES
            and not prefix_l.startswith(('photo_', 'video_', 'gemini_generated_image'))
            and not re.search(r'\d{4}-\d{2}-\d{2}$', prefix_l)
        ):
            return f"num:{prefix_l}", prefix_base, int(m.group(2))

    # 8. Хвостовой номер: "krtn08 1", "title_02"
    m = _TRAIL_NUM_RE.match(stem)
    if m:
        num = int(m.group(2))
        prefix_raw = m.group(1).strip(' _-+')
        prefix_l = prefix_raw.lower()
        if (
            num <= 500
            and len(prefix_l) >= 3
            and not prefix_l.isdigit()
            and not _HEX_HASH_RE.fullmatch(prefix_l)
            and prefix_l not in _GENERIC_SERIES_PREFIXES
            and not prefix_l.startswith(('photo_', 'video_', 'gemini_generated_image', 'illust_'))
            and not re.search(r'\d{4}-\d{2}-\d{2}', prefix_l)
        ):
            return f"num:{prefix_l}", prefix_raw, num

    return None


def _get_cluster_info(scope: str, ver: int, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Строит и кэширует карту серий и временных сессий для всего индекса."""
    ck = (scope, ver)
    with CLUSTER_CACHE_LOCK:
        cached = CLUSTER_CACHE.get(ck)
        if cached is not None:
            return cached

    # 1. Группы по сериям / подпапкам / именам
    raw_groups: dict[str, list[tuple[dict[str, Any], int | None]]] = defaultdict(list)
    labels: dict[str, str] = {}
    for it in items:
        cand = _detect_series_candidate(it["folder"], it["name"])
        if cand is None:
            continue
        gkey, glabel, gpage = cand
        raw_groups[gkey].append((it, gpage))
        labels.setdefault(gkey, glabel)

    series_by_rel: dict[str, tuple[str, str, int, int]] = {}  # rel -> (gkey, label, pos1, total)
    series_clusters: dict[str, list[dict[str, Any]]] = {}

    for gkey, members in raw_groups.items():
        if len(members) < 2:
            continue
        # Для эвристики num: режем гигантские случайные совпадения (> 80 файлов в корне)
        if gkey.startswith("num:") and len(members) > 80:
            continue
        members.sort(key=lambda pair: (pair[1] if pair[1] is not None else 10**9, _natural_key(pair[0]["name"])))
        ordered = [p[0] for p in members]
        lbl = labels[gkey]
        # Крупные TG / CharaStudio сессии режем на удобные главы по 24 кадра (и в series_mix, и в smart_semi!)
        if gkey.startswith(("tg:", "chara:")) and len(ordered) > 24:
            for ci in range(0, len(ordered), 24):
                chunk = ordered[ci:ci + 24]
                part_num = (ci // 24) + 1
                sub_key = f"{gkey}#{part_num}"
                sub_lbl = f"{lbl} · ч.{part_num}"
                series_clusters[sub_key] = chunk
                c_len = len(chunk)
                for idx, it in enumerate(chunk, start=1):
                    series_by_rel[it["rel"]] = (sub_key, sub_lbl, idx, c_len)
        else:
            total_m = len(ordered)
            series_clusters[gkey] = ordered
            for idx, it in enumerate(ordered, start=1):
                series_by_rel[it["rel"]] = (gkey, lbl, idx, total_m)

    # 2. Временные сессии (burst clusters) по mtime
    by_time = sorted(items, key=lambda x: (x["time"], x["name_l"]))
    burst_by_rel: dict[str, tuple[str, str, int, int]] = {}
    burst_clusters: list[tuple[str, str, list[dict[str, Any]]]] = []
    cur: list[dict[str, Any]] = []
    prev_t = 0.0
    burst_idx = 0

    def _flush_burst():
        nonlocal burst_idx, cur
        if not cur:
            return
        burst_idx += 1
        bkey = f"burst:{burst_idx}"
        try:
            dt = datetime.fromtimestamp(cur[0]["time"])
            blabel = dt.strftime("%Y-%m-%d %H:%M")
        except (OSError, ValueError, OverflowError):
            blabel = f"Сессия #{burst_idx}"
        b_len = len(cur)
        burst_clusters.append((bkey, blabel, cur))
        if b_len >= 2:
            for pos, it in enumerate(cur, start=1):
                burst_by_rel[it["rel"]] = (bkey, blabel, pos, b_len)
        cur = []

    for it in by_time:
        t = it["time"]
        if cur and ((t - prev_t) > _TIME_BURST_GAP_SEC or len(cur) >= _TIME_BURST_MAX):
            _flush_burst()
        cur.append(it)
        prev_t = t
    _flush_burst()

    info = {
        "series_by_rel": series_by_rel,
        "series_clusters": series_clusters,
        "series_count": len(series_clusters),
        "series_files": len(series_by_rel),
        "burst_by_rel": burst_by_rel,
        "burst_clusters": burst_clusters,
        "burst_count": sum(1 for _, _, c in burst_clusters if len(c) >= 2),
    }
    with CLUSTER_CACHE_LOCK:
        # Храним только 2 последних среза (base + fav)
        if len(CLUSTER_CACHE) >= 4:
            CLUSTER_CACHE.clear()
        CLUSTER_CACHE[ck] = info
    return info


def _build_group_wire_meta(
    window: list[dict[str, Any]],
    meta_map: dict[str, tuple[str, str, int, int]] | None,
) -> tuple[list[list[Any]], list[Any]] | None:
    """Компактная таблица групп только для элементов текущего окна."""
    if not meta_map:
        return None
    groups_table: list[list[Any]] = []
    group_id_to_idx: dict[str, int] = {}
    g_refs: list[Any] = []
    has_any = False
    for it in window:
        info = meta_map.get(it["rel"])
        if not info:
            g_refs.append(0)
            continue
        has_any = True
        gkey, glabel, pos1, gtotal = info
        gi = group_id_to_idx.get(gkey)
        if gi is None:
            gi = len(groups_table) + 1  # 1-based, 0 = без группы
            group_id_to_idx[gkey] = gi
            groups_table.append([gkey, glabel, gtotal])
        g_refs.append([gi, pos1])
    if not has_any:
        return None
    return groups_table, g_refs


def _make_item_record(base_abs: str, cur_rel: str, name: str, ext: str, mtime: float, size: int) -> dict[str, Any]:
    rel = f"{cur_rel}/{name}" if cur_rel else name
    abs_p = os.path.join(base_abs, rel.replace('/', os.sep))
    norm_key = _fast_key(abs_p)
    kind = _media_kind(ext)
    kc = _kind_code(kind)
    ei = EXT_ID_MAP.get(ext, 0)
    return {
        "rel": rel,
        "name": name,
        "name_l": name.lower(),
        "folder": cur_rel,
        "folder_l": cur_rel.lower(),
        "ext": ext,
        "ei": ei,
        "kind": kind,
        "kc": kc,
        "time": mtime,
        "size": size,
        "norm_key": norm_key,
        "tkey": _make_thumb_key(norm_key, mtime, size),
        "row0": [rel, ei, kc, int(mtime), size, 0],
    }


def _rebuild_folders_and_stats(base_abs: str, items: list[dict[str, Any]], extra_dirs: set[str] | None = None, scan_ms: float = 0.0, errors: int = 0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dir_direct_counts: dict[str, int] = {"": 0}
    dir_children: dict[str, set[str]] = {"": set()}

    def ensure_node(rel_folder: str) -> None:
        if rel_folder in dir_direct_counts:
            return
        dir_direct_counts[rel_folder] = 0
        dir_children.setdefault(rel_folder, set())
        parent = rel_folder.rsplit('/', 1)[0] if '/' in rel_folder else ""
        ensure_node(parent)
        dir_children.setdefault(parent, set()).add(rel_folder)

    if extra_dirs:
        for d in extra_dirs:
            if d:
                ensure_node(d)

    images = videos = gifs = root_files = subfolder_files = total_size = 0
    for it in items:
        f = it["folder"]
        ensure_node(f)
        dir_direct_counts[f] = dir_direct_counts.get(f, 0) + 1
        if f:
            subfolder_files += 1
        else:
            root_files += 1
        kc = it["kc"]
        if kc == 2:
            videos += 1
        elif kc == 1:
            gifs += 1
        else:
            images += 1
        total_size += it["size"]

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
        children = sorted(dir_children.get(parent_rel, ()), key=lambda p: p.rsplit('/', 1)[-1].lower())
        for child in children:
            rc = recursive_counts.get(child, 0)
            dc = dir_direct_counts.get(child, 0)
            if rc == 0:
                empty_folders += 1
            folders_tree.append({
                "path": child,
                "name": child.rsplit('/', 1)[-1],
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


def _scan_directory_recursive(base_dir: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    base_abs = os.path.normpath(os.path.abspath(base_dir))
    base_io = _win_io_path(base_abs)

    items: list[dict[str, Any]] = []
    all_dirs: set[str] = set()
    seen_dirs: set[tuple[int, int]] = set()
    errors = 0

    excluded_roots = {
        _norm_case_path(CACHE_DIR),
        _norm_case_path(FAVORITES_DIR),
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
                        if name.startswith('.'):
                            continue
                        if _is_reparse_point(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() in SKIP_DIR_NAMES:
                                continue
                            clean_cur = _strip_win_prefix(entry.path)
                            if _norm_case_path(clean_cur) in excluded_roots:
                                continue
                            child_rel = f"{cur_rel}/{name}" if cur_rel else name
                            all_dirs.add(child_rel)
                            stack.append((entry.path, child_rel))
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in ALLOWED_EXTENSIONS:
                                continue
                            st = entry.stat(follow_symlinks=False)
                            items.append(_make_item_record(base_abs, cur_rel, name, ext, st.st_mtime, st.st_size))
                    except OSError:
                        errors += 1
                        continue
        except OSError:
            errors += 1
            continue

    scan_ms = (time.perf_counter() - t0) * 1000
    folders_tree, stats = _rebuild_folders_and_stats(base_abs, items, extra_dirs=all_dirs, scan_ms=scan_ms, errors=errors)
    by_rel = {it["rel"]: it for it in items}
    return {
        "v": CACHE_VERSION,
        "base_dir": base_abs,
        "items": items,
        "by_rel": by_rel,
        "folders": folders_tree,
        "stats": stats,
    }


def _persist_index_snapshot(snapshot: dict[str, Any]) -> None:
    # Сохраняем компактные строки без предвычисленных полей -> файл в ~2x меньше и быстрее грузится!
    compact_rows = [
        [it["rel"], it["ext"], it["time"], it["size"]]
        for it in snapshot["items"]
    ]
    payload = {
        "v": CACHE_VERSION,
        "base_dir": snapshot["base_dir"],
        "dirs": [f["path"] for f in snapshot["folders"]],
        "rows": compact_rows,
        "stats": snapshot["stats"],
    }
    _atomic_write_json(INDEX_CACHE_FILE, payload)


_PERSIST_TIMER: threading.Timer | None = None
_PERSIST_LOCK = threading.Lock()


def _schedule_persist_index(delay_sec: float = 2.0) -> None:
    global _PERSIST_TIMER
    with _PERSIST_LOCK:
        if _PERSIST_TIMER is not None:
            _PERSIST_TIMER.cancel()

        def _flush():
            with INDEX_LOCK:
                snap = {
                    "base_dir": INDEX_STATE["base_dir"],
                    "items": list(INDEX_STATE["items"]),
                    "folders": list(INDEX_STATE["folders"]),
                    "stats": dict(INDEX_STATE["stats"]),
                }
            if snap["base_dir"]:
                _persist_index_snapshot(snap)

        _PERSIST_TIMER = threading.Timer(delay_sec, _flush)
        _PERSIST_TIMER.daemon = True
        _PERSIST_TIMER.start()


def _load_index_from_disk(expected_base_dir: str) -> bool:
    raw = _load_json(INDEX_CACHE_FILE, None)
    if not isinstance(raw, dict) or raw.get("v") != CACHE_VERSION:
        return False
    cached_base = raw.get("base_dir", "")
    if not cached_base or _norm_case_path(cached_base) != _norm_case_path(expected_base_dir):
        return False
    rows = raw.get("rows")
    if not isinstance(rows, list):
        return False

    t0 = time.perf_counter()
    base_abs = os.path.normpath(os.path.abspath(cached_base))
    items: list[dict[str, Any]] = []
    by_rel: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            continue
        rel, ext, mtime, size = row
        if '/' in rel:
            cur_rel, name = rel.rsplit('/', 1)
        else:
            cur_rel, name = "", rel
        rec = _make_item_record(base_abs, cur_rel, name, ext, float(mtime), int(size))
        items.append(rec)
        by_rel[rel] = rec

    extra_dirs = set(raw.get("dirs", [])) if isinstance(raw.get("dirs"), list) else set()
    folders_tree, stats = _rebuild_folders_and_stats(base_abs, items, extra_dirs=extra_dirs, scan_ms=(time.perf_counter() - t0) * 1000)

    with INDEX_LOCK:
        INDEX_STATE["version"] += 1
        INDEX_STATE["base_dir"] = base_abs
        INDEX_STATE["items"] = items
        INDEX_STATE["by_rel"] = by_rel
        INDEX_STATE["folders"] = folders_tree
        INDEX_STATE["stats"] = stats
    _invalidate_playlist_caches()
    return True


def refresh_index(base_dir: str | None = None, async_persist: bool = True) -> dict[str, Any]:
    target_dir = base_dir or SETTINGS["base_dir"]
    with INDEX_LOCK:
        INDEX_STATE["scanning"] = True
    try:
        snapshot = _scan_directory_recursive(target_dir)
        with INDEX_LOCK:
            INDEX_STATE["version"] += 1
            INDEX_STATE["base_dir"] = snapshot["base_dir"]
            INDEX_STATE["items"] = snapshot["items"]
            INDEX_STATE["by_rel"] = snapshot["by_rel"]
            INDEX_STATE["folders"] = snapshot["folders"]
            INDEX_STATE["stats"] = snapshot["stats"]
            INDEX_STATE["scanning"] = False
        _invalidate_playlist_caches()
        if async_persist:
            _schedule_persist_index(0.5)
        else:
            _persist_index_snapshot(snapshot)
        return snapshot["stats"]
    except Exception as exc:
        with INDEX_LOCK:
            INDEX_STATE["scanning"] = False
        print(f"[ERROR] Index scan failed for {target_dir}: {exc}")
        raise


def _ensure_index_ready() -> None:
    base_dir = SETTINGS["base_dir"]
    with INDEX_LOCK:
        same = INDEX_STATE["base_dir"] and _norm_case_path(INDEX_STATE["base_dir"]) == _norm_case_path(base_dir)
        has_data = INDEX_STATE["version"] > 0
    if same and has_data:
        return
    if _load_index_from_disk(base_dir):
        threading.Thread(target=refresh_index, args=(base_dir, True), daemon=True).start()
        return
    refresh_index(base_dir, async_persist=True)


def _get_favorites_cached() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    with FAV_LOCK:
        ver = FAV_VERSION
    try:
        dir_mtime_ns = os.stat(FAVORITES_DIR).st_mtime_ns
    except OSError:
        dir_mtime_ns = -1
    if FAV_LIST_CACHE["version"] == ver and FAV_LIST_CACHE["dir_mtime_ns"] == dir_mtime_ns:
        return FAV_LIST_CACHE["items"], FAV_LIST_CACHE["by_rel"]
    snap = _scan_directory_recursive(FAVORITES_DIR)
    items = snap["items"]
    for it in items:
        it["scope"] = "fav"
    FAV_LIST_CACHE["version"] = ver
    FAV_LIST_CACHE["dir_mtime_ns"] = dir_mtime_ns
    FAV_LIST_CACHE["items"] = items
    FAV_LIST_CACHE["by_rel"] = snap["by_rel"]
    return items, snap["by_rel"]


def _get_allowed_item(path_arg: str | None, scope_arg: str | None, rel_arg: str | None) -> tuple[str | None, str, dict[str, Any] | None]:
    """O(1) резолв пути из индекса (0 syscall os.stat для кэш-хита миниатюр!)."""
    base_dir = SETTINGS["base_dir"]

    if rel_arg:
        scope = scope_arg or "base"
        rel_norm = _norm_rel(rel_arg)
        if scope == "fav":
            _, fav_by_rel = _get_favorites_cached()
            rec = fav_by_rel.get(rel_norm)
            if rec:
                return os.path.join(FAVORITES_DIR, rel_norm.replace('/', os.sep)), "fav", rec
            resolved = _resolve_safe_rel(FAVORITES_DIR, rel_norm)
            if resolved and os.path.isfile(_win_io_path(resolved)):
                return resolved, "fav", None
            return None, "fav", None

        with INDEX_LOCK:
            rec = INDEX_STATE["by_rel"].get(rel_norm)
            idx_base = INDEX_STATE["base_dir"] or base_dir
        if rec:
            return os.path.join(idx_base, rel_norm.replace('/', os.sep)), "base", rec
        resolved = _resolve_safe_rel(base_dir, rel_norm)
        if resolved and os.path.isfile(_win_io_path(resolved)):
            return resolved, "base", None
        return None, "base", None

    if not path_arg or '\x00' in path_arg:
        return None, "base", None

    if _is_within_dir(path_arg, FAVORITES_DIR) and os.path.isfile(_win_io_path(path_arg)):
        return path_arg, "fav", None
    if _is_within_dir(path_arg, base_dir) and os.path.isfile(_win_io_path(path_arg)):
        return path_arg, "base", None
    if _is_within_dir(path_arg, AUDIO_DIR) and os.path.isfile(_win_io_path(path_arg)):
        return path_arg, "audio", None
    if _norm_case_path(path_arg) == _norm_case_path(DEFAULT_BG_AUDIO) and os.path.isfile(DEFAULT_BG_AUDIO):
        return DEFAULT_BG_AUDIO, "audio", None
    return None, "base", None


# === Watchdog Live Sync (инкрементальное обновление индекса без рескана!) ===
class _LiveIndexHandler(FileSystemEventHandler):
    def __init__(self, base_abs: str):
        super().__init__()
        self.base_abs = os.path.normpath(os.path.abspath(base_abs))
        self.base_norm = _norm_case_path(self.base_abs)
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}  # abs_path -> (op, ts)
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._loop, daemon=True, name="NexusLiveWatcher")
        self._worker.start()

    def _rel_if_valid(self, abs_path: str) -> str | None:
        clean = _strip_win_prefix(abs_path)
        try:
            if not _is_within_dir(clean, self.base_abs):
                return None
            rel = os.path.relpath(clean, self.base_abs).replace('\\', '/')
            if rel.startswith('..') or any(part.startswith('.') for part in rel.split('/')):
                return None
            if any(part.lower() in SKIP_DIR_NAMES for part in rel.split('/')[:-1]):
                return None
            return rel
        except (ValueError, OSError):
            return None

    def _enqueue(self, path: str, op: str) -> None:
        with self._lock:
            self._pending[path] = (op, time.time())

    def on_created(self, event):
        if not getattr(event, 'is_directory', False):
            ext = os.path.splitext(event.src_path)[1].lower()
            if ext in ALLOWED_EXTENSIONS:
                self._enqueue(event.src_path, "upsert")

    def on_modified(self, event):
        if not getattr(event, 'is_directory', False):
            ext = os.path.splitext(event.src_path)[1].lower()
            if ext in ALLOWED_EXTENSIONS:
                self._enqueue(event.src_path, "upsert")

    def on_deleted(self, event):
        if getattr(event, 'is_directory', False):
            self._enqueue(event.src_path, "del_dir")
        else:
            ext = os.path.splitext(event.src_path)[1].lower()
            if ext in ALLOWED_EXTENSIONS:
                self._enqueue(event.src_path, "del")

    def on_moved(self, event):
        if getattr(event, 'is_directory', False):
            self._enqueue(event.src_path, "rescan")
        else:
            self._enqueue(event.src_path, "del")
            ext = os.path.splitext(event.dest_path)[1].lower()
            if ext in ALLOWED_EXTENSIONS:
                self._enqueue(event.dest_path, "upsert")

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.5)
            now = time.time()
            batch: list[tuple[str, str]] = []
            with self._lock:
                for p, (op, ts) in list(self._pending.items()):
                    if now - ts >= 0.7:
                        batch.append((p, op))
                        del self._pending[p]
            if not batch:
                continue

            if any(op == "rescan" for _, op in batch):
                refresh_index(self.base_abs, async_persist=True)
                continue

            changed = False
            with INDEX_LOCK:
                if _norm_case_path(INDEX_STATE["base_dir"] or "") != self.base_norm:
                    continue
                by_rel = INDEX_STATE["by_rel"]
                for abs_p, op in batch:
                    rel = self._rel_if_valid(abs_p)
                    if not rel:
                        continue
                    if op == "del_dir":
                        prefix = rel + '/'
                        stale = [k for k in by_rel if k.startswith(prefix)]
                        for k in stale:
                            by_rel.pop(k, None)
                            changed = True
                    elif op == "del":
                        if by_rel.pop(rel, None) is not None:
                            changed = True
                    elif op == "upsert":
                        io_p = _win_io_path(abs_p)
                        try:
                            st = os.stat(io_p)
                            if st.st_size <= 0:
                                continue
                            cur_rel, name = rel.rsplit('/', 1) if '/' in rel else ("", rel)
                            ext = os.path.splitext(name)[1].lower()
                            rec = _make_item_record(self.base_abs, cur_rel, name, ext, st.st_mtime, st.st_size)
                            old = by_rel.get(rel)
                            if not old or old["tkey"] != rec["tkey"]:
                                by_rel[rel] = rec
                                changed = True
                        except OSError:
                            continue

                if changed:
                    new_items = list(by_rel.values())
                    extra_dirs = {f["path"] for f in INDEX_STATE["folders"]}
                    folders_tree, stats = _rebuild_folders_and_stats(self.base_abs, new_items, extra_dirs=extra_dirs)
                    INDEX_STATE["items"] = new_items
                    INDEX_STATE["folders"] = folders_tree
                    INDEX_STATE["stats"] = stats
                    INDEX_STATE["version"] += 1

            if changed:
                _invalidate_playlist_caches()
                _schedule_persist_index(2.0)

    def stop(self) -> None:
        self._stop.set()


_WATCHER_LOCK = threading.Lock()
_WATCHER_OBS = None
_WATCHER_HANDLER: _LiveIndexHandler | None = None
_WATCHED_DIR = ""


def start_live_watcher(target_dir: str) -> None:
    global _WATCHER_OBS, _WATCHER_HANDLER, _WATCHED_DIR
    if not HAS_WATCHDOG or not os.path.isdir(target_dir):
        return
    norm_t = os.path.normpath(os.path.abspath(target_dir))
    with _WATCHER_LOCK:
        if _WATCHER_OBS is not None and _norm_case_path(_WATCHED_DIR) == _norm_case_path(norm_t):
            return
        stop_live_watcher_locked()
        try:
            handler = _LiveIndexHandler(norm_t)
            obs = Observer()
            obs.schedule(handler, norm_t, recursive=True)
            obs.start()
            _WATCHER_HANDLER = handler
            _WATCHER_OBS = obs
            _WATCHED_DIR = norm_t
        except Exception as exc:
            print(f"[WARN] Live watcher failed: {exc}")


def stop_live_watcher_locked() -> None:
    global _WATCHER_OBS, _WATCHER_HANDLER, _WATCHED_DIR
    if _WATCHER_HANDLER is not None:
        _WATCHER_HANDLER.stop()
        _WATCHER_HANDLER = None
    if _WATCHER_OBS is not None:
        try:
            _WATCHER_OBS.stop()
            _WATCHER_OBS.join(timeout=1.5)
        except Exception:
            pass
        _WATCHER_OBS = None
    _WATCHED_DIR = ""


# === Цвета (Flow) ===
def _save_color_cache() -> None:
    with CACHE_LOCK:
        snapshot = dict(COLOR_CACHE)
    _atomic_write_json(COLOR_CACHE_FILE, snapshot)


def _extract_color_hsv(abs_path: str, thumb_key: str) -> list[float] | None:
    if not Image:
        return None
    tp = _thumb_path_from_key(thumb_key)
    source = tp if thumb_key in KNOWN_THUMBS else _win_io_path(abs_path)
    try:
        with Image.open(source) as img:
            if img.format == 'JPEG':
                img.draft('RGB', (64, 64))
            rgb = img.convert('RGB')
            rgb.thumbnail((48, 48), Image.Resampling.BILINEAR)
            r, g, b = rgb.resize((1, 1)).getpixel((0, 0))
            h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            return [round(h, 4), round(s, 4), round(v, 4)]
    except Exception:
        return None


def _extract_colors_worker(targets: list[tuple[str, str, str]]) -> None:
    processed = new_count = 0
    try:
        for norm_key, abs_path, tkey in targets:
            res = _extract_color_hsv(abs_path, tkey)
            if res is not None:
                with CACHE_LOCK:
                    COLOR_CACHE[norm_key] = res
                new_count += 1
            processed += 1
            if processed % 60 == 0:
                with COLOR_JOB_LOCK:
                    COLOR_JOB["done"] = processed
            if new_count > 0 and new_count % 240 == 0:
                _save_color_cache()
        if new_count > 0:
            _save_color_cache()
    finally:
        with COLOR_JOB_LOCK:
            COLOR_JOB["running"] = False
            COLOR_JOB["done"] = processed


def _flow_sort_key(it: dict[str, Any]) -> tuple[int, float, float, str]:
    hsv = COLOR_CACHE.get(it["norm_key"])
    if not hsv:
        return (2, 0.0, 0.0, it["name_l"])
    h, s, v = hsv
    if s < 0.14 or v < 0.12:
        return (1, v, h, it["name_l"])
    return (0, h, -s, it["name_l"])


# === Генерация WebP миниатюр (draft + BILINEAR + method=0 + Singleflight + Semaphore) ===
def _save_bytes_atomic(target_path: str, data: bytes) -> bool:
    tmp_path = f"{target_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, 'wb') as f:
            f.write(data)
        os.replace(tmp_path, target_path)
        return True
    except OSError:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False


def _build_thumbnail_webp(abs_path: str, thumb_key: str, ext: str) -> bool:
    if ext in BROWSER_NATIVE_THUMB_EXTS:
        return False
    thumb_path = _thumb_path_from_key(thumb_key)
    io_path = _win_io_path(abs_path)

    if ext in VIDEO_EXTENSIONS:
        if not cv2:
            return False
        with VID_GEN_SEM:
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
                # Кодируем в WebP напрямую через OpenCV (если поддерживается), иначе Pillow
                ok, buf = cv2.imencode('.webp', frame, [int(cv2.IMWRITE_WEBP_QUALITY), 78])
                if not ok:
                    return False
                if _save_bytes_atomic(thumb_path, buf.tobytes()):
                    with THUMBS_LOCK:
                        KNOWN_THUMBS.add(thumb_key)
                    return True
                return False
            except Exception:
                return False
            finally:
                if cap is not None:
                    cap.release()

    if not Image and not cv2:
        return False

    with IMG_GEN_SEM:
        # Быстрый путь для PNG через OpenCV (~22% быстрее и компактнее Pillow на 10–12 потоках)
        if ext == '.png' and cv2 is not None and np is not None:
            try:
                raw_buf = np.fromfile(io_path, dtype=np.uint8)
                arr = cv2.imdecode(raw_buf, cv2.IMREAD_UNCHANGED)
                if arr is not None and arr.size > 0:
                    if arr.ndim == 2:
                        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
                    elif arr.ndim == 3 and arr.shape[2] == 4:
                        pass
                    elif arr.ndim == 3 and arr.shape[2] > 4:
                        arr = arr[:, :, :3]
                    h, w = arr.shape[:2]
                    if h > 0 and w > 0:
                        scale = min(1.0, THUMB_MAX_SIZE / float(max(h, w)))
                        if scale < 1.0:
                            arr = cv2.resize(arr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                        ok, enc = cv2.imencode('.webp', arr, [int(cv2.IMWRITE_WEBP_QUALITY), 78])
                        if ok and _save_bytes_atomic(thumb_path, enc.tobytes()):
                            with THUMBS_LOCK:
                                KNOWN_THUMBS.add(thumb_key)
                            return True
            except Exception:
                pass

        if not Image:
            return False

        try:
            with Image.open(io_path) as img:
                # 1/2, 1/4, 1/8 быстрое DCT-декодирование JPEG прямо в libjpeg!
                if img.format == 'JPEG':
                    try:
                        img.draft('RGB', (THUMB_MAX_SIZE * 2, THUMB_MAX_SIZE * 2))
                    except Exception:
                        pass
                if getattr(img, 'is_animated', False):
                    img.seek(0)
                if ImageOps is not None:
                    try:
                        # Для JPEG применяем EXIF-поворот только если есть тег Orientation != 1
                        exif = img.getexif()
                        if exif and exif.get(274, 1) != 1:
                            img = ImageOps.exif_transpose(img)
                    except Exception:
                        pass
                if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                    img = img.convert('RGBA')
                elif img.mode != 'RGB':
                    img = img.convert('RGB')
                img.thumbnail((THUMB_MAX_SIZE, THUMB_MAX_SIZE), Image.Resampling.BILINEAR)
                bio = BytesIO()
                img.save(bio, format='WEBP', quality=78, method=0)
                if _save_bytes_atomic(thumb_path, bio.getvalue()):
                    with THUMBS_LOCK:
                        KNOWN_THUMBS.add(thumb_key)
                    return True
                return False
        except Exception:
            return False


def _ensure_thumbnail(abs_path: str, thumb_key: str, ext: str) -> bool:
    """Singleflight: гарантирует, что одна миниатюра не генерируется одновременно двумя потоками."""
    if thumb_key in KNOWN_THUMBS:
        return True
    if ext in BROWSER_NATIVE_THUMB_EXTS:
        return False

    with FAILED_LOCK:
        failed_at = FAILED_THUMBS.get(thumb_key)
    if failed_at and (time.time() - failed_at) < FAILED_THUMB_TTL:
        return False

    with INFLIGHT_LOCK:
        if thumb_key in KNOWN_THUMBS:
            return True
        ev = INFLIGHT_THUMBS.get(thumb_key)
        is_owner = ev is None
        if is_owner:
            ev = threading.Event()
            INFLIGHT_THUMBS[thumb_key] = ev

    if not is_owner:
        ev.wait(timeout=15.0)
        return thumb_key in KNOWN_THUMBS

    try:
        ok = _build_thumbnail_webp(abs_path, thumb_key, ext)
        if not ok:
            with FAILED_LOCK:
                FAILED_THUMBS[thumb_key] = time.time()
        return ok
    finally:
        with INFLIGHT_LOCK:
            INFLIGHT_THUMBS.pop(thumb_key, None)
            ev.set()


def _schedule_prefetch_thumbs(scope: str, rels: list[str]) -> int:
    scheduled = 0
    if scope == "fav":
        _, by_rel = _get_favorites_cached()
        base_dir = FAVORITES_DIR
    else:
        with INDEX_LOCK:
            by_rel = INDEX_STATE["by_rel"]
            base_dir = INDEX_STATE["base_dir"] or SETTINGS["base_dir"]

    for rel in rels[:240]:
        rec = by_rel.get(_norm_rel(str(rel)))
        if not rec or rec["ext"] in BROWSER_NATIVE_THUMB_EXTS:
            continue
        tkey = rec["tkey"]
        if tkey in KNOWN_THUMBS:
            continue
        with PREFETCH_SET_LOCK:
            if tkey in PREFETCH_QUEUE_SET:
                continue
            PREFETCH_QUEUE_SET.add(tkey)
        abs_p = os.path.join(base_dir, rec["rel"].replace('/', os.sep))

        def _job(ap=abs_p, tk=tkey, ex=rec["ext"]):
            try:
                _ensure_thumbnail(ap, tk, ex)
            finally:
                with PREFETCH_SET_LOCK:
                    PREFETCH_QUEUE_SET.discard(tk)

        PREFETCH_POOL.submit(_job)
        scheduled += 1
    return scheduled


def _run_prewarm_all(folder: str = FOLDER_ALL) -> None:
    try:
        with INDEX_LOCK:
            items = list(INDEX_STATE["items"])
            base_dir = INDEX_STATE["base_dir"] or SETTINGS["base_dir"]
        if folder and folder not in (FOLDER_ALL, FOLDER_ROOT):
            nf = _norm_rel(folder)
            items = [it for it in items if it["folder"] == nf or it["folder"].startswith(nf + '/')]
        elif folder == FOLDER_ROOT:
            items = [it for it in items if not it["folder"]]

        todo = [it for it in items if it["ext"] not in BROWSER_NATIVE_THUMB_EXTS and it["tkey"] not in KNOWN_THUMBS]
        skipped = len(items) - len(todo)
        with PREWARM_LOCK:
            PREWARM_STATE.update({"total": len(items), "done": skipped, "skipped": skipped, "errors": 0})

        if not todo:
            return

        with ThreadPoolExecutor(max_workers=IMG_GEN_WORKERS, thread_name_prefix="NexusPrewarm") as pool:
            for i in range(0, len(todo), 64):
                with PREWARM_LOCK:
                    if PREWARM_STATE["stop"]:
                        break
                chunk = todo[i:i + 64]
                futs = [
                    pool.submit(_ensure_thumbnail, os.path.join(base_dir, it["rel"].replace('/', os.sep)), it["tkey"], it["ext"])
                    for it in chunk
                ]
                for f in futs:
                    ok = False
                    try:
                        ok = f.result()
                    except Exception:
                        pass
                    with PREWARM_LOCK:
                        PREWARM_STATE["done"] += 1
                        if not ok:
                            PREWARM_STATE["errors"] += 1
    finally:
        with PREWARM_LOCK:
            PREWARM_STATE["running"] = False
            PREWARM_STATE["stop"] = False


# === Стриминг и ETag/304 ===
def _stream_file_range(io_path: str, start: int, length: int):
    with open(io_path, 'rb') as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            chunk = f.read(min(STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            yield chunk
            remaining -= len(chunk)


def _serve_fast_file(filepath: str, mime_type: str, etag: str, cache_header: str) -> Response:
    if request.headers.get('If-None-Match') == etag:
        resp = Response(status=304)
        resp.headers['ETag'] = etag
        resp.headers['Cache-Control'] = cache_header
        return resp
    io_path = _win_io_path(filepath)
    if not os.path.isfile(io_path):
        return Response("File not found", status=404)
    rv = send_file(io_path, mimetype=mime_type, conditional=True, max_age=2592000)
    rv.headers['Cache-Control'] = cache_header
    rv.headers['ETag'] = etag
    rv.headers['X-Content-Type-Options'] = 'nosniff'
    return rv


def _serve_stream(filepath: str, cache_header: str = "public, max-age=604800") -> Response:
    io_path = _win_io_path(filepath)
    if not os.path.isfile(io_path):
        return Response("File not found", status=404)
    try:
        st = os.stat(io_path)
        file_size = st.st_size
        etag = f'"{int(st.st_mtime)}-{file_size}"'
        if request.headers.get('If-None-Match') == etag:
            resp = Response(status=304)
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = cache_header
            return resp

        mime_type = _guess_mime(filepath)
        range_header = request.headers.get('Range')
        if not range_header and request.method != 'HEAD':
            return _serve_fast_file(filepath, mime_type, etag, cache_header)

        headers_base = {
            'Accept-Ranges': 'bytes',
            'Cache-Control': cache_header,
            'ETag': etag,
            'X-Content-Type-Options': 'nosniff',
        }
        if request.method == 'HEAD':
            resp = Response(b'', status=200, mimetype=mime_type)
            resp.headers['Content-Length'] = str(file_size)
            for k, v in headers_base.items():
                resp.headers[k] = v
            return resp

        m = re.match(r'^bytes=(\d*)-(\d*)$', range_header.strip())
        if not m or (m.group(1) == '' and m.group(2) == ''):
            return Response(status=416, headers={'Content-Range': f'bytes */{file_size}'})
        start_s, end_s = m.group(1), m.group(2)
        if start_s == '':
            suffix = int(end_s)
            if suffix <= 0:
                return Response(status=416, headers={'Content-Range': f'bytes */{file_size}'})
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
        if start >= file_size or end < start:
            return Response(status=416, headers={'Content-Range': f'bytes */{file_size}'})
        end = min(end, file_size - 1)
        length = end - start + 1

        rv = Response(_stream_file_range(io_path, start, length), status=206, mimetype=mime_type, direct_passthrough=True)
        rv.headers['Content-Range'] = f'bytes {start}-{end}/{file_size}'
        rv.headers['Content-Length'] = str(length)
        for k, v in headers_base.items():
            rv.headers[k] = v
        return rv
    except OSError as exc:
        return Response(str(exc), status=500)


# === Фильтрация / сортировка / умные миксы с LRU-кэшем ===
def _spread_smart_semi(items: list[dict[str, Any]], cinfo: dict[str, Any], rng: random.Random) -> list[dict[str, Any]]:
    """Полурандом: анти-повтор соседних серий/папок/волн + равномерное вплетение видео/GIF."""
    series_map = cinfo["series_by_rel"]
    burst_map = cinfo["burst_by_rel"]

    photos = [it for it in items if it["kc"] == 0]
    motion = [it for it in items if it["kc"] != 0]

    def _interleave_buckets(pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(pool) <= 2:
            out = list(pool)
            rng.shuffle(out)
            return out
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in pool:
            s_info = series_map.get(it["rel"])
            if s_info:
                bk = s_info[0]
            elif it["folder"]:
                bk = "dir:" + it["folder"]
            else:
                b_info = burst_map.get(it["rel"])
                bk = b_info[0] if b_info else "s:" + it["rel"]
            buckets[bk].append(it)

        b_lists: list[tuple[str, list[dict[str, Any]]]] = []
        for bk, bl in buckets.items():
            rng.shuffle(bl)
            b_lists.append((bk, bl))
        rng.shuffle(b_lists)

        # Раунд-робин волнами с перемешиванием порядка бакетов на каждом витке (0 подряд одной серии!)
        result: list[dict[str, Any]] = []
        last_bk = ""
        active = b_lists
        while active:
            rng.shuffle(active)
            # Если 1-й бакет совпадает с последним выданным — меняем местами со 2-м
            if len(active) > 1 and active[0][0] == last_bk:
                active[0], active[1] = active[1], active[0]
            next_active: list[tuple[str, list[dict[str, Any]]]] = []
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

    photo_seq = _interleave_buckets(photos)
    motion_seq = _interleave_buckets(motion)
    if not motion_seq:
        return photo_seq
    if not photo_seq:
        return motion_seq

    # Равномерно вплетаем видео и GIF в поток фото с небольшим джиттером
    step = len(photo_seq) / float(len(motion_seq))
    merged: list[dict[str, Any]] = []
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


def _build_local_bursts(items: list[dict[str, Any]], gap_sec: int = _TIME_BURST_GAP_SEC, max_chunk: int = _TIME_BURST_MAX) -> tuple[list[list[dict[str, Any]]], dict[str, tuple[str, str, int, int]]]:
    ordered = sorted(items, key=lambda x: (x["time"], x["name_l"]))
    clusters: list[list[dict[str, Any]]] = []
    meta: dict[str, tuple[str, str, int, int]] = {}
    cur: list[dict[str, Any]] = []
    prev_t = 0.0
    idx = 0

    def _flush():
        nonlocal cur, idx
        if not cur:
            return
        idx += 1
        clusters.append(cur)
        if len(cur) >= 2:
            try:
                lbl = datetime.fromtimestamp(cur[0]["time"]).strftime("%Y-%m-%d %H:%M")
            except (OSError, ValueError, OverflowError):
                lbl = f"Сессия #{idx}"
            bk = f"burst:{idx}"
            total_c = len(cur)
            for p, it in enumerate(cur, start=1):
                meta[it["rel"]] = (bk, lbl, p, total_c)
        cur = []

    for it in ordered:
        t = it["time"]
        if cur and ((t - prev_t) > gap_sec or len(cur) >= max_chunk):
            _flush()
        cur.append(it)
        prev_t = t
    _flush()
    return clusters, meta


def _get_filtered_sorted(
    folder: str,
    sort_mode: str,
    kind_filter: str,
    query: str,
    include_sub: bool,
    group_key: str = "",
    seed: int | None = None,
) -> tuple[str, str, list[dict[str, Any]], int, dict[str, tuple[str, str, int, int]] | None]:
    is_fav = folder == FOLDER_FAV
    scope = "fav" if is_fav else "base"

    if is_fav:
        raw_items, _ = _get_favorites_cached()
        base_dir = FAVORITES_DIR
        ver = FAV_VERSION
    else:
        with INDEX_LOCK:
            raw_items = INDEX_STATE["items"]
            base_dir = INDEX_STATE["base_dir"] or SETTINGS["base_dir"]
            ver = INDEX_STATE["version"]

    eff_seed = seed if (sort_mode in MIX_MODES) else None
    can_cache = (sort_mode not in MIX_MODES) or (eff_seed is not None)
    cache_key = (scope, ver, folder, sort_mode, kind_filter, query, include_sub, group_key, eff_seed)
    if can_cache:
        with PLAYLIST_CACHE_LOCK:
            cached = SORTED_LIST_CACHE.get(cache_key)
            if cached is not None:
                SORTED_LIST_CACHE.move_to_end(cache_key)
                return scope, base_dir, cached[0], cached[1], cached[2]

    # Фильтр папки
    if is_fav or folder == FOLDER_ALL:
        filtered = list(raw_items) if (is_fav or include_sub) else [it for it in raw_items if not it["folder"]]
    elif folder == FOLDER_ROOT:
        filtered = [it for it in raw_items if not it["folder"]]
    else:
        nf = _norm_rel(folder)
        prefix = nf + '/'
        if include_sub:
            filtered = [it for it in raw_items if it["folder"] == nf or it["folder"].startswith(prefix)]
        else:
            filtered = [it for it in raw_items if it["folder"] == nf]

    # Фильтр типа
    if kind_filter == 'image':
        filtered = [it for it in filtered if it["kc"] == 0]
    elif kind_filter == 'gif':
        filtered = [it for it in filtered if it["kc"] == 1]
    elif kind_filter == 'video':
        filtered = [it for it in filtered if it["kc"] == 2]

    # Поиск по всем словам (предвычисленные name_l и folder_l)
    if query:
        terms = [t for t in query.split() if t]
        filtered = [
            it for it in filtered
            if all(t in it["name_l"] or t in it["folder_l"] for t in terms)
        ]

    # Кластеризация (кэшируется на весь индекс)
    cinfo = _get_cluster_info(scope, ver, raw_items)
    meta_map: dict[str, tuple[str, str, int, int]] | None = cinfo["series_by_rel"]

    # Опциональный фильтр конкретной серии / папки / сессии (клик по бейджу в плеере!)
    if group_key:
        if group_key.startswith("burst:"):
            _, bmeta = _build_local_bursts(filtered)
            filtered = [it for it in filtered if bmeta.get(it["rel"], ("",))[0] == group_key]
            meta_map = bmeta
        else:
            filtered = [it for it in filtered if cinfo["series_by_rel"].get(it["rel"], ("",))[0] == group_key]
            filtered.sort(key=lambda it: (cinfo["series_by_rel"][it["rel"]][2], _natural_key(it["name"])))

    rng = random.Random(eff_seed) if eff_seed is not None else random.Random()

    # Сортировка и миксы (внутри явно открытой серии сохраняем порядок страниц для newest/folder)
    if group_key and sort_mode in ('newest', 'folder'):
        pass
    elif sort_mode == 'flow':
        missing_targets: list[tuple[str, str, str]] = []
        for it in filtered:
            if it["kc"] == 2:
                continue
            if it["norm_key"] not in COLOR_CACHE:
                missing_targets.append((it["norm_key"], os.path.join(base_dir, it["rel"].replace('/', os.sep)), it["tkey"]))
        if missing_targets:
            with COLOR_JOB_LOCK:
                if not COLOR_JOB["running"]:
                    COLOR_JOB["running"] = True
                    COLOR_JOB["done"] = 0
                    COLOR_JOB["total"] = len(missing_targets)
                    threading.Thread(target=_extract_colors_worker, args=(missing_targets,), daemon=True).start()
        filtered.sort(key=_flow_sort_key)
    elif sort_mode == 'random':
        rng.shuffle(filtered)
    elif sort_mode in ('series_mix', 'series_only'):
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        singles: list[list[dict[str, Any]]] = []
        series_map = cinfo["series_by_rel"]
        for it in filtered:
            s_info = series_map.get(it["rel"])
            if s_info:
                grouped[s_info[0]].append(it)
            else:
                singles.append([it])
        clusters: list[list[dict[str, Any]]] = []
        for gk, items_g in grouped.items():
            if sort_mode == 'series_only' and len(items_g) < 2:
                continue
            items_g.sort(key=lambda it: (series_map[it["rel"]][2], _natural_key(it["name"])))
            clusters.append(items_g)
        if sort_mode == 'series_mix':
            clusters.extend(singles)
        rng.shuffle(clusters)
        filtered = [it for cl in clusters for it in cl]
    elif sort_mode == 'folder_mix':
        by_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)
        root_items: list[dict[str, Any]] = []
        for it in filtered:
            if it["folder"]:
                by_dir[it["folder"]].append(it)
            else:
                root_items.append(it)
        chapters: list[list[dict[str, Any]]] = []
        folder_meta: dict[str, tuple[str, str, int, int]] = {}
        for fdir, flist in by_dir.items():
            flist.sort(key=lambda x: _natural_key(x["name"]))
            chapters.append(flist)
            if len(flist) >= 2:
                lbl = fdir.rsplit('/', 1)[-1]
                tot = len(flist)
                for p, it in enumerate(flist, start=1):
                    folder_meta[it["rel"]] = (f"dir:{fdir}", lbl, p, tot)
        if root_items:
            r_bursts, r_meta = _build_local_bursts(root_items, gap_sec=90, max_chunk=12)
            chapters.extend(r_bursts)
            folder_meta.update(r_meta)
        rng.shuffle(chapters)
        filtered = [it for ch in chapters for it in ch]
        meta_map = folder_meta
    elif sort_mode == 'time_burst':
        b_clusters, b_meta = _build_local_bursts(filtered)
        rng.shuffle(b_clusters)
        filtered = [it for ch in b_clusters for it in ch]
        meta_map = b_meta
    elif sort_mode == 'smart_semi':
        filtered = _spread_smart_semi(filtered, cinfo, rng)
    elif sort_mode == 'oldest':
        filtered.sort(key=lambda x: x["time"])
    elif sort_mode == 'az':
        filtered.sort(key=lambda x: _natural_key(x["name"]))
    elif sort_mode == 'za':
        filtered.sort(key=lambda x: _natural_key(x["name"]), reverse=True)
    elif sort_mode == 'size_desc':
        filtered.sort(key=lambda x: x["size"], reverse=True)
    elif sort_mode == 'size_asc':
        filtered.sort(key=lambda x: x["size"])
    elif sort_mode == 'folder':
        filtered.sort(key=lambda x: (x["folder_l"], _natural_key(x["name"])))
    else:
        filtered.sort(key=lambda x: x["time"], reverse=True)

    sub_cnt = sum(1 for it in filtered if it["folder"])
    if can_cache:
        with PLAYLIST_CACHE_LOCK:
            SORTED_LIST_CACHE[cache_key] = (filtered, sub_cnt, meta_map)
            if len(SORTED_LIST_CACHE) > SORTED_CACHE_MAX:
                SORTED_LIST_CACHE.popitem(last=False)

    return scope, base_dir, filtered, sub_cnt, meta_map


# === Маршруты ===
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/config')
def api_config():
    _ensure_index_ready()
    fav_items, _ = _get_favorites_cached()
    with INDEX_LOCK:
        folders = list(INDEX_STATE["folders"])
        stats = dict(INDEX_STATE["stats"])
        scanning = INDEX_STATE["scanning"]
        idx_ver = INDEX_STATE["version"]
        idx_items = INDEX_STATE["items"]
    cinfo = _get_cluster_info("base", idx_ver, idx_items)
    stats["series_count"] = cinfo["series_count"]
    stats["series_files"] = cinfo["series_files"]
    stats["burst_count"] = cinfo["burst_count"]
    with THUMBS_LOCK:
        thumbs_cached = len(KNOWN_THUMBS)
    with PREWARM_LOCK:
        prewarm = dict(PREWARM_STATE)

    folder_entries = [
        {"value": FOLDER_ALL, "label": "Все медиа (включая подпапки)", "count": stats["total"], "depth": 0, "kind": "all"},
        {"value": FOLDER_FAV, "label": "Избранное", "count": len(fav_items), "depth": 0, "kind": "fav"},
        {"value": FOLDER_ROOT, "label": "Только корень", "count": stats["root_files"], "depth": 0, "kind": "root"},
    ]
    for f in folders:
        folder_entries.append({
            "value": f["path"],
            "label": f["name"],
            "full_path": f["path"],
            "count": f["count"],
            "direct_count": f["direct_count"],
            "depth": f["depth"],
            "kind": "dir",
        })

    return _json_response({
        "current_dir": SETTINGS["base_dir"],
        "recent_dirs": SETTINGS["recent_dirs"],
        "include_subfolders": SETTINGS["include_subfolders"],
        "folders": folder_entries,
        "stats": stats,
        "index_version": idx_ver,
        "scanning": scanning,
        "watcher_active": _WATCHER_OBS is not None and _WATCHER_OBS.is_alive(),
        "thumbs_cached": thumbs_cached,
        "prewarm": prewarm,
        "fav_count": len(fav_items),
        "is_local": _is_local_request(),
        "color_job": dict(COLOR_JOB),
    })


@app.route('/api/status')
def api_status():
    with INDEX_LOCK:
        stats = dict(INDEX_STATE["stats"])
        scanning = INDEX_STATE["scanning"]
        idx_ver = INDEX_STATE["version"]
    with COLOR_JOB_LOCK:
        cjob = dict(COLOR_JOB)
    with PREWARM_LOCK:
        prewarm = dict(PREWARM_STATE)
    with THUMBS_LOCK:
        thumbs_cached = len(KNOWN_THUMBS)
    return _json_response({
        "scanning": scanning,
        "index_version": idx_ver,
        "stats": stats,
        "color_job": cjob,
        "color_cached": len(COLOR_CACHE),
        "thumbs_cached": thumbs_cached,
        "prewarm": prewarm,
    })


@app.route('/api/rescan', methods=['POST'])
def api_rescan():
    try:
        stats = refresh_index(SETTINGS["base_dir"], async_persist=True)
        return _json_response({"success": True, "stats": stats})
    except Exception as exc:
        return _json_response({"success": False, "msg": str(exc)}, 500)


@app.route('/api/settings', methods=['POST'])
def api_settings():
    data = request.get_json(silent=True) or {}
    if "include_subfolders" in data:
        SETTINGS["include_subfolders"] = bool(data["include_subfolders"])
    _save_settings()
    return _json_response({"success": True, "include_subfolders": SETTINGS["include_subfolders"]})


@app.route('/api/change_root', methods=['POST'])
def api_change_root():
    if not _is_local_request():
        return _json_response({"success": False, "msg": "Смена папки доступна только локально"}, 403)
    data = request.get_json(silent=True) or {}
    new_path = str(data.get("path", "")).strip().strip('"')
    if not new_path or not os.path.isdir(new_path):
        return _json_response({"success": False, "msg": "Указанный путь не существует или это не папка"}, 400)

    norm_path = os.path.normpath(os.path.abspath(new_path))
    SETTINGS["base_dir"] = norm_path
    recent = [p for p in SETTINGS["recent_dirs"] if _norm_case_path(p) != _norm_case_path(norm_path)]
    recent.insert(0, norm_path)
    SETTINGS["recent_dirs"] = recent[:10]
    _save_settings()

    stats = refresh_index(norm_path, async_persist=True)
    start_live_watcher(norm_path)
    return _json_response({
        "success": True,
        "msg": f"Папка изменена: {norm_path} ({stats['total']} файлов в {stats['folders_count']} папках)",
        "current_dir": norm_path,
        "stats": stats,
    })


@app.route('/api/pick_folder', methods=['POST'])
def api_pick_folder():
    if not _is_local_request():
        return _json_response({"success": False, "msg": "Выбор папки доступен только локально"}, 403)
    if os.name != 'nt':
        return _json_response({"success": False, "msg": "Нативный диалог доступен только на Windows"}, 400)

    initial_dir = SETTINGS["base_dir"].replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description = 'Выбери корневую папку для галереи Nexus'; "
        f"if (Test-Path -LiteralPath '{initial_dir}') {{ $d.SelectedPath = '{initial_dir}' }}; "
        "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; "
        "if ($d.ShowDialog($top) -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }; "
        "$top.Dispose(); $d.Dispose()"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120,
        )
        chosen = proc.stdout.strip()
        if not chosen:
            return _json_response({"success": False, "cancelled": True})
        if not os.path.isdir(chosen):
            return _json_response({"success": False, "msg": "Выбранный путь не является папкой"}, 400)
        return _json_response({"success": True, "path": os.path.normpath(chosen)})
    except subprocess.TimeoutExpired:
        return _json_response({"success": False, "msg": "Время ожидания диалога истекло"}, 408)
    except OSError as exc:
        return _json_response({"success": False, "msg": str(exc)}, 500)


@app.route('/api/reveal', methods=['POST'])
def api_reveal():
    if not _is_local_request():
        return _json_response({"success": False, "msg": "Доступно только локально"}, 403)
    data = request.get_json(silent=True) or {}
    rel_arg = data.get("rel")
    scope_arg = data.get("scope")
    path_arg = data.get("path")
    if data.get("is_dir"):
        target_dir = SETTINGS["base_dir"]
        if rel_arg:
            resolved = _resolve_safe_rel(target_dir, str(rel_arg))
            if resolved and os.path.isdir(_win_io_path(resolved)):
                target_dir = resolved
        if not os.path.isdir(target_dir):
            return _json_response({"success": False, "msg": "Папка не найдена"}, 404)
        try:
            subprocess.Popen(["explorer.exe", os.path.normpath(target_dir)])
            return _json_response({"success": True})
        except OSError as exc:
            return _json_response({"success": False, "msg": str(exc)}, 500)

    abs_path, _, _ = _get_allowed_item(path_arg, scope_arg, rel_arg)
    if not abs_path:
        return _json_response({"success": False, "msg": "Файл не найден"}, 404)
    try:
        subprocess.Popen(["explorer.exe", f"/select,{os.path.normpath(abs_path)}"])
        return _json_response({"success": True})
    except OSError as exc:
        return _json_response({"success": False, "msg": str(exc)}, 500)


@app.route('/api/prefetch_thumbs', methods=['POST'])
def api_prefetch_thumbs():
    data = request.get_json(silent=True) or {}
    scope = str(data.get("scope", "base"))
    rels = data.get("rels", [])
    if not isinstance(rels, list):
        return _json_response({"scheduled": 0})
    scheduled = _schedule_prefetch_thumbs(scope, rels)
    return _json_response({"scheduled": scheduled})


@app.route('/api/thumbs/prewarm', methods=['POST'])
def api_thumbs_prewarm():
    if not _is_local_request():
        return _json_response({"success": False, "msg": "Доступно только локально"}, 403)
    data = request.get_json(silent=True) or {}
    folder = str(data.get("folder", FOLDER_ALL))
    with PREWARM_LOCK:
        if PREWARM_STATE["running"]:
            return _json_response({"success": True, "already_running": True, "prewarm": dict(PREWARM_STATE)})
        PREWARM_STATE.update({"running": True, "stop": False, "done": 0, "total": 0, "errors": 0, "skipped": 0})
    threading.Thread(target=_run_prewarm_all, args=(folder,), daemon=True).start()
    return _json_response({"success": True, "prewarm": dict(PREWARM_STATE)})


@app.route('/api/thumbs/stop', methods=['POST'])
def api_thumbs_stop():
    with PREWARM_LOCK:
        PREWARM_STATE["stop"] = True
        st = dict(PREWARM_STATE)
    return _json_response({"success": True, "prewarm": st})


@app.route('/api/playlist')
def api_playlist():
    _ensure_index_ready()

    folder = request.args.get('folder', FOLDER_ALL)
    sort_mode = request.args.get('sort', 'newest')
    kind_filter = request.args.get('kind', 'all')
    query = request.args.get('q', '').strip().lower()
    group_key = request.args.get('group_key', '').strip()
    fmt = request.args.get('fmt', 'full')
    include_sub_param = request.args.get('subfolders')
    include_sub = SETTINGS["include_subfolders"] if include_sub_param is None else include_sub_param not in ('0', 'false', 'no')
    offset = max(0, request.args.get('offset', 0, type=int))
    limit = request.args.get('limit', 0, type=int)
    seed_param = request.args.get('seed')
    seed: int | None = None
    if seed_param is not None and seed_param != '':
        try:
            seed = int(seed_param)
        except ValueError:
            seed = None

    if folder == "Все медиа":
        folder = FOLDER_ALL
    elif folder == "🔥 ИЗБРАННОЕ":
        folder = FOLDER_FAV

    if request.args.get('refresh') in ('1', 'true') and folder != FOLDER_FAV:
        refresh_index(SETTINGS["base_dir"], async_persist=True)

    scope, base_dir, items_all, sub_cnt, meta_map = _get_filtered_sorted(
        folder, sort_mode, kind_filter, query, include_sub, group_key=group_key, seed=seed
    )
    total = len(items_all)

    # Проверяем готовый сжатый wire-кэш (для не-случайных и сидированных миксов = ~1 мс!)
    idx_ver = INDEX_STATE["version"] if scope == "base" else FAV_VERSION
    can_wire_cache = (sort_mode not in MIX_MODES) or (seed is not None)
    wire_key = (scope, idx_ver, FAV_VERSION, folder, sort_mode, kind_filter, query, include_sub, group_key, seed if sort_mode in MIX_MODES else None, fmt, offset, limit)
    if can_wire_cache:
        with PLAYLIST_CACHE_LOCK:
            cached_wire = WIRE_CACHE.get(wire_key)
            if cached_wire is not None:
                WIRE_CACHE.move_to_end(wire_key)
                return _json_bytes_response(cached_wire[0], precompressed_gz=cached_wire[1])

    window = items_all[offset:offset + limit] if limit > 0 else items_all[offset:]

    with FAV_LOCK:
        fav_keys = set(FAV_MAP.keys())

    if fmt == 'compact':
        is_fav_scope = scope == "fav"
        if is_fav_scope:
            rows = [[it["rel"], it["ei"], it["kc"], int(it["time"]), it["size"], 1] for it in window]
        elif not fav_keys:
            rows = [it["row0"] for it in window]
        else:
            rows = [
                [it["rel"], it["ei"], it["kc"], int(it["time"]), it["size"], 1]
                if it["norm_key"] in fav_keys else it["row0"]
                for it in window
            ]
        payload = {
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
            "color_job": dict(COLOR_JOB),
        }
        g_wire = _build_group_wire_meta(window, meta_map)
        if g_wire is not None:
            payload["groups"] = g_wire[0]
            payload["g"] = g_wire[1]
    else:
        is_fav_scope = scope == "fav"
        out_items = []
        for it in window:
            gi = meta_map.get(it["rel"]) if meta_map else None
            entry = {
                "rel": it["rel"],
                "name": it["name"],
                "folder": it["folder"],
                "ext": it["ext"],
                "kind": it["kind"],
                "time": it["time"],
                "size": it["size"],
                "fav": True if is_fav_scope else (it["norm_key"] in fav_keys),
            }
            if gi:
                entry["gk"] = gi[0]
                entry["gl"] = gi[1]
                entry["gp"] = gi[2]
                entry["gt"] = gi[3]
            out_items.append(entry)
        payload = {
            "scope": scope,
            "base_dir": base_dir,
            "index_version": idx_ver,
            "total": total,
            "offset": offset,
            "subfolder_count": sub_cnt,
            "group_key": group_key,
            "items": out_items,
            "color_job": dict(COLOR_JOB),
        }

    raw_bytes = _json_dumps_bytes(payload)
    gz_bytes = gzip.compress(raw_bytes, compresslevel=1) if len(raw_bytes) > 24576 else None

    if can_wire_cache:
        with PLAYLIST_CACHE_LOCK:
            WIRE_CACHE[wire_key] = (raw_bytes, gz_bytes)
            if len(WIRE_CACHE) > WIRE_CACHE_MAX:
                WIRE_CACHE.popitem(last=False)

    return _json_bytes_response(raw_bytes, precompressed_gz=gz_bytes)


def _make_fav_filename(src_path: str) -> str:
    base_name = os.path.basename(src_path)
    stem, ext = os.path.splitext(base_name)
    norm_src = _fast_key(src_path)
    short_hash = hashlib.blake2b(norm_src.encode('utf-8'), digest_size=4).hexdigest()
    candidate = base_name
    dest = os.path.join(FAVORITES_DIR, candidate)
    if os.path.exists(dest):
        if FAV_MAP.get(norm_src) == candidate:
            return candidate
        candidate = f"{stem}__{short_hash}{ext}"
    return candidate


@app.route('/api/favorite', methods=['POST'])
def api_favorite():
    data = request.get_json(silent=True) or {}
    rel_arg = data.get("rel")
    scope_arg = data.get("scope", "base")
    path_arg = data.get("path")
    mode = data.get("mode", "toggle")

    abs_path, actual_scope, _ = _get_allowed_item(path_arg, scope_arg, rel_arg)
    if not abs_path:
        return _json_response({"success": False, "msg": "Файл не найден"}, 404)

    if actual_scope == "fav":
        if mode == "add":
            return _json_response({"success": True, "fav": True, "msg": "Уже в Избранном"})
        try:
            os.remove(_win_io_path(abs_path))
            fav_basename = os.path.basename(abs_path)
            with FAV_LOCK:
                for k in [k for k, v in FAV_MAP.items() if v == fav_basename]:
                    FAV_MAP.pop(k, None)
                _save_fav_map()
            return _json_response({"success": True, "fav": False, "removed": True, "msg": "Убрано из Избранного"})
        except OSError as exc:
            return _json_response({"success": False, "msg": str(exc)}, 500)

    norm_src = _fast_key(abs_path)
    with FAV_LOCK:
        existing_fname = FAV_MAP.get(norm_src)
        already = bool(existing_fname and os.path.isfile(os.path.join(FAVORITES_DIR, existing_fname)))
        if already and mode in ("toggle", "remove"):
            try:
                os.remove(os.path.join(FAVORITES_DIR, existing_fname))
            except OSError as exc:
                return _json_response({"success": False, "msg": str(exc)}, 500)
            FAV_MAP.pop(norm_src, None)
            _save_fav_map()
            return _json_response({"success": True, "fav": False, "msg": "Убрано из Избранного"})
        if already and mode == "add":
            return _json_response({"success": True, "fav": True, "msg": "Уже в Избранном"})
        if not already and mode == "remove":
            return _json_response({"success": True, "fav": False, "msg": "Файла нет в Избранном"})

        fname = _make_fav_filename(abs_path)
        dest = os.path.join(FAVORITES_DIR, fname)
        try:
            shutil.copy2(_win_io_path(abs_path), dest)
            FAV_MAP[norm_src] = fname
            _save_fav_map()
            return _json_response({"success": True, "fav": True, "msg": "Добавлено в Избранное"})
        except OSError as exc:
            return _json_response({"success": False, "msg": str(exc)}, 500)


@app.route('/api/audio_playlist')
def api_audio_playlist():
    playlist: list[str] = []
    if os.path.isdir(AUDIO_DIR):
        for entry in sorted(os.listdir(AUDIO_DIR)):
            ext = os.path.splitext(entry)[1].lower()
            full = os.path.join(AUDIO_DIR, entry)
            if ext in AUDIO_EXTENSIONS and os.path.isfile(full):
                playlist.append(full)
    if os.path.isfile(DEFAULT_BG_AUDIO):
        playlist.append(DEFAULT_BG_AUDIO)
    random.shuffle(playlist)
    return _json_response({"playlist": playlist})


@app.route('/media/thumbnail')
def serve_thumbnail():
    abs_path, _, rec = _get_allowed_item(
        request.args.get('path'),
        request.args.get('scope'),
        request.args.get('rel'),
    )
    if not abs_path:
        return Response("File not found", status=404)

    if rec is not None:
        ext = rec["ext"]
        tkey = rec["tkey"]
    else:
        ext = os.path.splitext(abs_path)[1].lower()
        try:
            st = os.stat(_win_io_path(abs_path))
            tkey = _make_thumb_key(_fast_key(abs_path), st.st_mtime, st.st_size)
        except OSError:
            return Response("File not found", status=404)

    if ext in BROWSER_NATIVE_THUMB_EXTS:
        return _serve_fast_file(abs_path, _guess_mime(abs_path), f'"{tkey}"', "public, max-age=604800")

    etag = f'"{tkey}"'
    if request.headers.get('If-None-Match') == etag and tkey in KNOWN_THUMBS:
        resp = Response(status=304)
        resp.headers['ETag'] = etag
        resp.headers['Cache-Control'] = "public, max-age=2592000, immutable"
        return resp

    if tkey in KNOWN_THUMBS:
        return _serve_fast_file(_thumb_path_from_key(tkey), THUMB_MIME, etag, "public, max-age=2592000, immutable")

    if _ensure_thumbnail(abs_path, tkey, ext):
        return _serve_fast_file(_thumb_path_from_key(tkey), THUMB_MIME, etag, "public, max-age=2592000, immutable")

    if ext in VIDEO_EXTENSIONS:
        return Response("Thumbnail unavailable", status=404)
    return _serve_fast_file(abs_path, _guess_mime(abs_path), etag, "private, max-age=600")


@app.route('/media/stream', methods=['GET', 'HEAD'])
def serve_media():
    abs_path, _, _ = _get_allowed_item(
        request.args.get('path'),
        request.args.get('scope'),
        request.args.get('rel'),
    )
    if not abs_path:
        return Response("File not found", status=404)
    return _serve_stream(abs_path, cache_header="public, max-age=604800")


if __name__ == '__main__':
    print("=" * 56)
    print("  IMMERSION NEXUS CLASSIC — Turbo Engine")
    print("=" * 56)
    print(f"  Media Root : {SETTINGS['base_dir']}")
    print(f"  Subfolders : {'ON' if SETTINGS['include_subfolders'] else 'OFF'}")
    print(f"  Thumb Pool : {IMG_GEN_WORKERS} img / 2 vid workers (WebP {THUMB_MAX_SIZE}px)")
    print(f"  JSON Engine: {'orjson (C/Rust)' if orjson else 'stdlib'}")
    print(f"  Live Watch : {'watchdog ON' if HAS_WATCHDOG else 'manual rescan'}")
    if _load_index_from_disk(SETTINGS['base_dir']):
        st = INDEX_STATE['stats']
        print(f"  Index Cache: {st['total']} files in {st['folders_count']} folders ({st['scan_ms']} ms)")
        threading.Thread(
            target=lambda: _get_cluster_info("base", INDEX_STATE["version"], INDEX_STATE["items"]),
            daemon=True,
        ).start()
        threading.Thread(target=refresh_index, args=(SETTINGS['base_dir'], True), daemon=True).start()
    else:
        st = refresh_index(SETTINGS['base_dir'], async_persist=True)
        print(f"  Indexed    : {st['total']} files in {st['folders_count']} folders ({st['scan_ms']} ms)")
    start_live_watcher(SETTINGS['base_dir'])
    print(f"  Thumbs RAM : {len(KNOWN_THUMBS)} ready")
    print("  URL        : http://127.0.0.1:5000")
    print("=" * 56)
    app.run(host='0.0.0.0', port=5000, threaded=True, use_reloader=False)
