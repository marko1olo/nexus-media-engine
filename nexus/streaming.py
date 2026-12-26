from __future__ import annotations

import os
import re
import stat as stat_mod

from flask import Response, request, send_file

from .config import STREAM_CHUNK_SIZE, guess_mime
from .io_utils import win_io_path


def _etag_matches(header_val: str | None, etag: str) -> bool:
    if not header_val:
        return False
    target = etag.strip()
    if target.startswith("W/"):
        target = target[2:].strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*":
            return True
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if tok == target:
            return True
    return False


def _stream_file_range(io_path: str, start: int, length: int):
    with open(io_path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            chunk = f.read(min(STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            yield chunk
            remaining -= len(chunk)


def _sniff_image_mime(io_path: str, fallback_mime: str) -> str:
    """Corrects Content-Type when files are misnamed (e.g. JPEG/WebP saved with .png extension) under nosniff."""
    if not fallback_mime.startswith("image/") or fallback_mime == "image/svg+xml":
        return fallback_mime
    try:
        with open(io_path, "rb") as f:
            hdr = f.read(16)
    except OSError:
        return fallback_mime
    if hdr.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if hdr.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP":
        return "image/webp"
    if hdr[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(hdr) >= 12 and hdr[4:8] == b"ftyp" and hdr[8:12] in (b"avif", b"avis", b"mif1"):
        return "image/avif"
    return fallback_mime


def serve_fast_file(filepath: str, mime_type: str, etag: str, cache_header: str, sniff_image: bool = False) -> Response:
    if _etag_matches(request.headers.get("If-None-Match"), etag):
        resp = Response(status=304)
        resp.headers["ETag"] = etag
        resp.headers["Cache-Control"] = cache_header
        return resp
    io_path = win_io_path(filepath)
    try:
        st = os.stat(io_path)
        if not stat_mod.S_ISREG(st.st_mode):
            raise FileNotFoundError
    except OSError:
        resp = Response("File not found", status=404)
        resp.headers["Content-Length"] = "14"
        return resp
    eff_mime = _sniff_image_mime(io_path, mime_type) if sniff_image else mime_type
    rv = send_file(io_path, mimetype=eff_mime, conditional=True, max_age=2592000)
    rv.headers["Cache-Control"] = cache_header
    rv.headers["ETag"] = etag
    rv.headers["X-Content-Type-Options"] = "nosniff"
    return rv


def serve_stream(filepath: str, cache_header: str = "public, max-age=604800") -> Response:
    io_path = win_io_path(filepath)
    try:
        st = os.stat(io_path)
        if not stat_mod.S_ISREG(st.st_mode):
            resp = Response("File not found", status=404)
            resp.headers["Content-Length"] = "14"
            return resp
        file_size = st.st_size
        etag = f'"{int(st.st_mtime)}-{file_size}"'
        if _etag_matches(request.headers.get("If-None-Match"), etag):
            resp = Response(status=304)
            resp.headers["ETag"] = etag
            resp.headers["Cache-Control"] = cache_header
            return resp

        mime_type = _sniff_image_mime(io_path, guess_mime(filepath))
        range_header = request.headers.get("Range")
        if not range_header and request.method != "HEAD":
            return serve_fast_file(filepath, mime_type, etag, cache_header, sniff_image=False)

        headers_base = {
            "Accept-Ranges": "bytes",
            "Cache-Control": cache_header,
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        }
        if request.method == "HEAD":
            resp = Response(b"", status=200, mimetype=mime_type)
            resp.headers["Content-Length"] = str(file_size)
            for k, v in headers_base.items():
                resp.headers[k] = v
            return resp

        m = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
        if not m or (m.group(1) == "" and m.group(2) == ""):
            return Response(status=416, headers={"Content-Range": f"bytes */{file_size}", "Content-Length": "0"})
        start_s, end_s = m.group(1), m.group(2)
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                return Response(status=416, headers={"Content-Range": f"bytes */{file_size}", "Content-Length": "0"})
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
        if start >= file_size or end < start:
            return Response(status=416, headers={"Content-Range": f"bytes */{file_size}", "Content-Length": "0"})
        end = min(end, file_size - 1)
        length = end - start + 1

        rv = Response(_stream_file_range(io_path, start, length), status=206, mimetype=mime_type, direct_passthrough=True)
        rv.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        rv.headers["Content-Length"] = str(length)
        for k, v in headers_base.items():
            rv.headers[k] = v
        return rv
    except OSError as exc:
        body = str(exc).encode("utf-8", errors="replace")
        resp = Response(body, status=500, mimetype="text/plain")
        resp.headers["Content-Length"] = str(len(body))
        return resp
