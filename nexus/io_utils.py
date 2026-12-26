from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import stat as stat_mod
import threading
from typing import Any

from flask import Response, request

try:
    import orjson
except ImportError:
    orjson = None

_NAT_SPLIT_RE = re.compile(r"(\d+)")
_REPARSE_FLAG = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def json_dumps_bytes(payload: Any) -> bytes:
    if orjson is not None:
        return orjson.dumps(payload)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def json_loads_bytes(raw: bytes) -> Any:
    if orjson is not None:
        return orjson.loads(raw)
    return json.loads(raw.decode("utf-8"))


def has_orjson() -> bool:
    return orjson is not None


def atomic_write_bytes(target_path: str, data: bytes) -> bool:
    tmp_path = f"{target_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "wb") as f:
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


def atomic_write_json(target_path: str, payload: Any) -> bool:
    try:
        return atomic_write_bytes(target_path, json_dumps_bytes(payload))
    except (TypeError, ValueError) as exc:
        print(f"[WARN] Failed to serialize {target_path}: {exc}")
        return False


def load_json(target_path: str, default: Any) -> Any:
    if not os.path.exists(target_path):
        return default
    try:
        with open(target_path, "rb") as f:
            return json_loads_bytes(f.read())
    except (OSError, ValueError) as exc:
        print(f"[WARN] Failed to load {target_path}: {exc}")
        return default


def json_bytes_response(raw: bytes, status: int = 200, precompressed_gz: bytes | None = None, allow_gzip: bool = True) -> Response:
    accept_enc = request.headers.get("Accept-Encoding", "") if allow_gzip else ""
    if precompressed_gz is not None and "gzip" in accept_enc:
        resp = Response(precompressed_gz, status=status, mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
        resp.headers["Content-Length"] = str(len(precompressed_gz))
        return resp
    if allow_gzip and len(raw) > 24576 and "gzip" in accept_enc:
        gz = gzip.compress(raw, compresslevel=1)
        resp = Response(gz, status=status, mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
        resp.headers["Content-Length"] = str(len(gz))
        return resp
    resp = Response(raw, status=status, mimetype="application/json")
    resp.headers["Content-Length"] = str(len(raw))
    return resp


def json_response(payload: Any, status: int = 200) -> Response:
    return json_bytes_response(json_dumps_bytes(payload), status=status)


def win_io_path(path: str) -> str:
    """Adds \\\\?\\ prefix on Windows for paths >= 248 chars."""
    if os.name != "nt" or not path:
        return path
    norm = os.path.abspath(path)
    if norm.startswith("\\\\?\\"):
        return norm
    if len(norm) >= 248:
        if norm.startswith("\\\\"):
            return "\\\\?\\UNC\\" + norm[2:]
        return "\\\\?\\" + norm
    return norm


def strip_win_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def norm_case_path(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def fast_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def norm_rel(rel_path: str) -> str:
    return rel_path.replace("\\", "/").strip("/")


def is_within_dir(target_path: str, base_dir: str) -> bool:
    try:
        t = norm_case_path(target_path)
        b = norm_case_path(base_dir)
        return os.path.commonpath([t, b]) == b
    except (ValueError, OSError):
        return False


def resolve_safe_rel(base_dir: str, rel_path: str) -> str | None:
    if not rel_path or "\x00" in rel_path:
        return None
    cleaned = rel_path.replace("/", os.sep).replace("\\", os.sep).lstrip(os.sep)
    candidate = os.path.normpath(os.path.join(base_dir, cleaned))
    if not is_within_dir(candidate, base_dir):
        return None
    return candidate


def is_reparse_point(entry: os.DirEntry[str]) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_FLAG)
    except OSError:
        return True


def is_local_request() -> bool:
    addr = request.remote_addr or ""
    return addr in ("127.0.0.1", "::1", "localhost") or addr.startswith("::ffff:127.0.0.1")


def natural_key(text: str) -> tuple[tuple[int, int | str], ...]:
    parts = _NAT_SPLIT_RE.split(text.lower())
    # re.split with one capturing group always alternates: even=text, odd=digits
    return tuple((1, p) if not (i & 1) else (0, int(p)) for i, p in enumerate(parts) if p)


def make_thumb_key(norm_key: str, mtime: float, size: int, thumb_max_size: int) -> str:
    raw = f"{norm_key}|{int(mtime * 10)}|{size}|{thumb_max_size}".encode("utf-8")
    return hashlib.blake2b(raw, digest_size=12).hexdigest()
