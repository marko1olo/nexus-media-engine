from __future__ import annotations

import mimetypes
import os
import stat as stat_mod
import threading
from typing import Any

from .io_utils import atomic_write_json, fast_key, load_json

DEFAULT_BASE_DIR = r"V:\Amazing_Stray_3.4_final"
GALLERY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAVORITES_DIR = os.path.join(GALLERY_ROOT, "FAVORITES")
CACHE_DIR = os.path.join(GALLERY_ROOT, "cache")
THUMBNAIL_DIR = os.path.join(CACHE_DIR, "thumbnails")
AUDIO_DIR = os.path.join(GALLERY_ROOT, "audio")
SETTINGS_FILE = os.path.join(CACHE_DIR, "settings.json")
INDEX_CACHE_FILE = os.path.join(CACHE_DIR, "index_v2.json")
COLOR_CACHE_FILE = os.path.join(CACHE_DIR, "colors.json")
FAVORITES_MAP_FILE = os.path.join(CACHE_DIR, "favorites_map.json")
DUPLICATES_CACHE_FILE = os.path.join(CACHE_DIR, "duplicates.json")
DEFAULT_BG_AUDIO = os.path.join(GALLERY_ROOT, "bg_audio.mp3")

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".jfif", ".webp", ".avif", ".bmp", ".tif", ".tiff"})
GIF_EXTENSIONS = frozenset({".gif"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"})
ALLOWED_EXTENSIONS = IMAGE_EXTENSIONS | GIF_EXTENSIONS | VIDEO_EXTENSIONS
AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus"})

# Formats that Pillow 10.4 / OpenCV cannot decode natively -> served directly to browser
BROWSER_NATIVE_THUMB_EXTS = frozenset({".avif"})

SKIP_DIR_NAMES = frozenset({
    "$recycle.bin",
    "system volume information",
    "__pycache__",
})

EXT_LIST: tuple[str, ...] = tuple(sorted(ALLOWED_EXTENSIONS))
EXT_ID_MAP: dict[str, int] = {ext: idx for idx, ext in enumerate(EXT_LIST)}

FOLDER_ALL = "__all__"
FOLDER_FAV = "__fav__"
FOLDER_ROOT = "__root__"

MIX_MODES = frozenset({"random", "series_mix", "series_only", "folder_mix", "time_burst", "smart_semi"})

FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
THUMB_MAX_SIZE = 360
THUMB_EXT = ".webp"
THUMB_MIME = "image/webp"
STREAM_CHUNK_SIZE = 256 * 1024
CACHE_VERSION = 2

CPU_COUNT = os.cpu_count() or 4
IMG_GEN_WORKERS = max(4, min(12, max(4, CPU_COUNT - 2)))
COLOR_WORKERS = max(4, min(8, max(4, CPU_COUNT // 2)))
HASH_WORKERS = max(4, min(8, max(4, CPU_COUNT // 2)))

MIME_OVERRIDES = {
    ".avif": "image/avif",
    ".webp": "image/webp",
    ".jfif": "image/jpeg",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".opus": "audio/opus",
}


def ensure_runtime_dirs() -> None:
    os.makedirs(FAVORITES_DIR, exist_ok=True)
    os.makedirs(THUMBNAIL_DIR, exist_ok=True)
    os.makedirs(AUDIO_DIR, exist_ok=True)
    for ext, mime in MIME_OVERRIDES.items():
        mimetypes.add_type(mime, ext)


def media_kind(ext: str) -> str:
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in GIF_EXTENSIONS:
        return "gif"
    return "image"


def kind_code(kind: str) -> int:
    if kind == "video":
        return 2
    if kind == "gif":
        return 1
    return 0


def guess_mime(filepath: str) -> str:
    ext = os.path.splitext(filepath)[1].lower()
    override = MIME_OVERRIDES.get(ext)
    if override:
        return override
    mime_type, _ = mimetypes.guess_type(filepath)
    return mime_type or "application/octet-stream"


class SettingsStore:
    """Thread-safe persisted user settings."""

    def __init__(self, settings_file: str = SETTINGS_FILE) -> None:
        self._file = settings_file
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        raw = load_json(self._file, {})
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

    @property
    def base_dir(self) -> str:
        with self._lock:
            return self._data["base_dir"]

    @property
    def recent_dirs(self) -> list[str]:
        with self._lock:
            return list(self._data["recent_dirs"])

    @property
    def include_subfolders(self) -> bool:
        with self._lock:
            return bool(self._data["include_subfolders"])

    def set_include_subfolders(self, value: bool) -> bool:
        with self._lock:
            self._data["include_subfolders"] = bool(value)
            atomic_write_json(self._file, self._data)
            return self._data["include_subfolders"]

    def set_base_dir(self, new_path: str) -> str:
        norm_path = os.path.normpath(os.path.abspath(new_path))
        new_key = fast_key(norm_path)
        with self._lock:
            self._data["base_dir"] = norm_path
            recent = [p for p in self._data["recent_dirs"] if fast_key(p) != new_key]
            recent.insert(0, norm_path)
            self._data["recent_dirs"] = recent[:10]
            atomic_write_json(self._file, self._data)
        return norm_path
