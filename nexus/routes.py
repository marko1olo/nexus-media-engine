from __future__ import annotations

import os
import random
import subprocess
from typing import TYPE_CHECKING

from flask import Blueprint, Response, render_template, request

from .config import (
    AUDIO_DIR,
    AUDIO_EXTENSIONS,
    BROWSER_NATIVE_THUMB_EXTS,
    DEFAULT_BG_AUDIO,
    FOLDER_ALL,
    FOLDER_FAV,
    FOLDER_ROOT,
    GALLERY_ROOT,
    THUMB_MAX_SIZE,
    THUMB_MIME,
    VIDEO_EXTENSIONS,
    guess_mime,
)
from .io_utils import fast_key, is_local_request, json_bytes_response, json_response, make_thumb_key, resolve_safe_rel, win_io_path
from .streaming import _etag_matches, serve_fast_file, serve_stream

if TYPE_CHECKING:
    from . import NexusContext


def _static_version() -> str:
    static_dir = os.path.join(GALLERY_ROOT, "static")
    newest = 0
    for root, _, files in os.walk(static_dir):
        for fn in files:
            try:
                mt = int(os.stat(os.path.join(root, fn)).st_mtime)
                if mt > newest:
                    newest = mt
            except OSError:
                pass
    return str(newest or 1)


def build_blueprint(ctx: NexusContext) -> Blueprint:
    bp = Blueprint("nexus", __name__)

    @bp.route("/")
    def index():
        return render_template("index.html", asset_v=_static_version())

    @bp.route("/api/config")
    def api_config():
        ctx.index.ensure_ready()
        fav_items, _ = ctx.favorites.get_items_cached()
        idx_ver, base_dir, raw_items, _, folders, stats, scanning = ctx.index.snapshot()
        dup_sig = ctx.dups.make_sig(base_dir, stats["total"], stats["total_size"])
        cinfo = ctx.clusters.get("base", idx_ver, raw_items)
        stats["series_count"] = cinfo["series_count"]
        stats["series_files"] = cinfo["series_files"]
        stats["burst_count"] = cinfo["burst_count"]

        folder_entries = [
            {"value": FOLDER_ALL, "label": "Все медиа (с подпапками)", "count": stats["total"], "depth": 0, "kind": "all"},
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

        return json_response({
            "current_dir": ctx.settings.base_dir,
            "recent_dirs": ctx.settings.recent_dirs,
            "include_subfolders": ctx.settings.include_subfolders,
            "folders": folder_entries,
            "stats": stats,
            "index_version": idx_ver,
            "scanning": scanning,
            "watcher_active": ctx.watcher.active,
            "thumbs_cached": ctx.media_cache.known_count(),
            "stale_jpg": ctx.media_cache.stale_jpg_stats(),
            "prewarm": ctx.media_cache.prewarm_status(),
            "dups": ctx.dups.status(dup_sig),
            "fav_count": len(fav_items),
            "is_local": is_local_request(),
            "color_job": ctx.media_cache.color_job_status(),
        })

    @bp.route("/api/status")
    def api_status():
        idx_ver, base_dir, _, _, _, stats, scanning = ctx.index.snapshot()
        dup_sig = ctx.dups.make_sig(base_dir, stats["total"], stats["total_size"])
        return json_response({
            "scanning": scanning,
            "index_version": idx_ver,
            "stats": stats,
            "color_job": ctx.media_cache.color_job_status(),
            "color_cached": ctx.media_cache.color_cached_count(),
            "thumbs_cached": ctx.media_cache.known_count(),
            "prewarm": ctx.media_cache.prewarm_status(),
            "dups": ctx.dups.status(dup_sig),
        })

    @bp.route("/api/rescan", methods=["POST"])
    def api_rescan():
        try:
            stats = ctx.index.refresh(ctx.settings.base_dir, async_persist=True)
            return json_response({"success": True, "stats": stats})
        except Exception as exc:
            return json_response({"success": False, "msg": str(exc)}, 500)

    @bp.route("/api/settings", methods=["POST"])
    def api_settings():
        data = request.get_json(silent=True) or {}
        if "include_subfolders" in data:
            ctx.settings.set_include_subfolders(bool(data["include_subfolders"]))
        return json_response({"success": True, "include_subfolders": ctx.settings.include_subfolders})

    @bp.route("/api/change_root", methods=["POST"])
    def api_change_root():
        if not is_local_request():
            return json_response({"success": False, "msg": "Смена папки доступна только локально"}, 403)
        data = request.get_json(silent=True) or {}
        new_path = str(data.get("path", "")).strip().strip('"')
        if not new_path or not os.path.isdir(new_path):
            return json_response({"success": False, "msg": "Указанный путь не существует или это не папка"}, 400)
        norm_path = ctx.settings.set_base_dir(new_path)
        stats = ctx.index.refresh(norm_path, async_persist=True)
        ctx.watcher.start(norm_path)
        return json_response({
            "success": True,
            "msg": f"Папка изменена: {norm_path} ({stats['total']} файлов в {stats['folders_count']} папках)",
            "current_dir": norm_path,
            "stats": stats,
        })

    @bp.route("/api/pick_folder", methods=["POST"])
    def api_pick_folder():
        if not is_local_request():
            return json_response({"success": False, "msg": "Выбор папки доступен только локально"}, 403)
        if os.name != "nt":
            return json_response({"success": False, "msg": "Нативный диалог доступен только на Windows"}, 400)
        initial_dir = ctx.settings.base_dir.replace("'", "''")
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
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
            chosen = proc.stdout.strip()
            if not chosen:
                return json_response({"success": False, "cancelled": True})
            if not os.path.isdir(chosen):
                return json_response({"success": False, "msg": "Выбранный путь не является папкой"}, 400)
            return json_response({"success": True, "path": os.path.normpath(chosen)})
        except subprocess.TimeoutExpired:
            return json_response({"success": False, "msg": "Время ожидания диалога истекло"}, 408)
        except OSError as exc:
            return json_response({"success": False, "msg": str(exc)}, 500)

    @bp.route("/api/reveal", methods=["POST"])
    def api_reveal():
        if not is_local_request():
            return json_response({"success": False, "msg": "Доступно только локально"}, 403)
        data = request.get_json(silent=True) or {}
        rel_arg = data.get("rel")
        scope_arg = data.get("scope")
        path_arg = data.get("path")
        if data.get("is_dir"):
            target_dir = ctx.settings.base_dir
            if rel_arg:
                resolved = resolve_safe_rel(target_dir, str(rel_arg))
                if resolved and os.path.isdir(win_io_path(resolved)):
                    target_dir = resolved
            if not os.path.isdir(target_dir):
                return json_response({"success": False, "msg": "Папка не найдена"}, 404)
            try:
                subprocess.Popen(["explorer.exe", os.path.normpath(target_dir)])
                return json_response({"success": True})
            except OSError as exc:
                return json_response({"success": False, "msg": str(exc)}, 500)

        abs_path, _, _ = ctx.index.resolve_allowed(path_arg, scope_arg, rel_arg, AUDIO_DIR)
        if not abs_path:
            return json_response({"success": False, "msg": "Файл не найден"}, 404)
        try:
            subprocess.Popen(["explorer.exe", f"/select,{os.path.normpath(abs_path)}"])
            return json_response({"success": True})
        except OSError as exc:
            return json_response({"success": False, "msg": str(exc)}, 500)

    @bp.route("/api/prefetch_thumbs", methods=["POST"])
    def api_prefetch_thumbs():
        data = request.get_json(silent=True) or {}
        scope = str(data.get("scope", "base"))
        rels = data.get("rels", [])
        priority = bool(data.get("priority", False))
        if not isinstance(rels, list):
            return json_response({"scheduled": 0})
        scheduled = ctx.media_cache.schedule_prefetch(scope, rels, ctx.index, ctx.favorites, priority=priority)
        return json_response({"scheduled": scheduled})

    @bp.route("/api/thumbs/prewarm", methods=["POST"])
    def api_thumbs_prewarm():
        if not is_local_request():
            return json_response({"success": False, "msg": "Доступно только локально"}, 403)
        data = request.get_json(silent=True) or {}
        already, st = ctx.media_cache.start_prewarm(ctx.index, str(data.get("folder", FOLDER_ALL)))
        return json_response({"success": True, "already_running": already, "prewarm": st})

    @bp.route("/api/thumbs/stop", methods=["POST"])
    def api_thumbs_stop():
        return json_response({"success": True, "prewarm": ctx.media_cache.stop_prewarm()})

    @bp.route("/api/cache/cleanup", methods=["POST"])
    def api_cache_cleanup():
        if not is_local_request():
            return json_response({"success": False, "msg": "Доступно только локально"}, 403)
        res = ctx.media_cache.cleanup_stale_jpgs()
        return json_response({"success": True, **res})

    @bp.route("/api/series_catalog")
    def api_series_catalog():
        ctx.index.ensure_ready()
        kind = request.args.get("kind", "all").strip()
        q = request.args.get("q", "").strip()
        sort = request.args.get("sort", "count").strip()
        offset = max(0, request.args.get("offset", 0, type=int))
        limit = request.args.get("limit", 80, type=int)
        return json_response(ctx.mix_engine.get_series_catalog(kind=kind, query=q, sort=sort, offset=offset, limit=limit))

    @bp.route("/api/duplicates/scan", methods=["POST"])
    def api_duplicates_scan():
        if not is_local_request():
            return json_response({"success": False, "msg": "Доступно только локально"}, 403)
        ctx.index.ensure_ready()
        _, base_dir, raw_items, _, _, stats, _ = ctx.index.snapshot()
        dup_sig = ctx.dups.make_sig(base_dir, stats["total"], stats["total_size"])
        started = ctx.dups.start_async(base_dir, raw_items, dup_sig)
        return json_response({"success": True, "started": started, "dups": ctx.dups.status(dup_sig)})

    @bp.route("/api/duplicates")
    def api_duplicates():
        ctx.index.ensure_ready()
        _, base_dir, _, _, _, stats, _ = ctx.index.snapshot()
        dup_sig = ctx.dups.make_sig(base_dir, stats["total"], stats["total_size"])
        limit = max(1, min(300, request.args.get("limit", 100, type=int)))
        offset = max(0, request.args.get("offset", 0, type=int))
        filter_mode = request.args.get("filter", "all").strip()
        if filter_mode not in ("all", "copy", "cross_dir", "same_dir"):
            filter_mode = "all"
        return json_response(ctx.dups.groups(dup_sig, limit=limit, offset=offset, filter_mode=filter_mode))

    @bp.route("/api/item_info")
    def api_item_info():
        ctx.index.ensure_ready()
        abs_path, scope, rec = ctx.index.resolve_allowed(
            request.args.get("path"),
            request.args.get("scope"),
            request.args.get("rel"),
            AUDIO_DIR,
        )
        if not abs_path:
            return json_response({"success": False, "msg": "Файл не найден"}, 404)
        info = ctx.media_cache.inspect_item(abs_path, rec)
        if info is None:
            return json_response({"success": False, "msg": "Файл недоступен или удалён"}, 404)
        info["scope"] = scope
        if rec is not None:
            idx_ver, _, raw_items, _, _, _, _ = ctx.index.snapshot()
            if scope == "base":
                cinfo = ctx.clusters.get("base", idx_ver, raw_items)
                s_info = cinfo["series_by_rel"].get(rec.rel)
                if s_info:
                    info["series"] = {"key": s_info[0], "label": s_info[1], "pos": s_info[2], "total": s_info[3]}
        return json_response({"success": True, "info": info})

    @bp.route("/api/playlist")
    def api_playlist():
        ctx.index.ensure_ready()
        folder = request.args.get("folder", FOLDER_ALL)
        sort_mode = request.args.get("sort", "newest")
        kind_filter = request.args.get("kind", "all")
        query = request.args.get("q", "").strip().lower()
        group_key = request.args.get("group_key", "").strip()
        fmt = request.args.get("fmt", "full")
        include_sub_param = request.args.get("subfolders")
        include_sub = ctx.settings.include_subfolders if include_sub_param is None else include_sub_param not in ("0", "false", "no")
        hide_dups = request.args.get("hide_dups") in ("1", "true")
        offset = max(0, request.args.get("offset", 0, type=int))
        limit = max(0, request.args.get("limit", 0, type=int))
        seed_param = request.args.get("seed")
        seed: int | None = None
        if seed_param is not None and seed_param != "":
            try:
                seed = int(seed_param)
            except ValueError:
                seed = None

        if request.args.get("refresh") in ("1", "true") and folder not in (FOLDER_FAV, "🔥 ИЗБРАННОЕ"):
            ctx.index.refresh(ctx.settings.base_dir, async_persist=True)

        # Skip gzip CPU burn on loopback (1.7 MB transfers in <1 ms locally); compress for LAN/mobile.
        use_gzip = (not is_local_request()) and ("gzip" in request.headers.get("Accept-Encoding", ""))
        raw_bytes, gz_bytes = ctx.mix_engine.build_playlist(
            folder=folder,
            sort_mode=sort_mode,
            kind_filter=kind_filter,
            query=query,
            include_sub=include_sub,
            group_key=group_key,
            fmt=fmt,
            offset=offset,
            limit=limit,
            seed=seed,
            hide_dups=hide_dups,
            want_gzip=use_gzip,
        )
        return json_bytes_response(raw_bytes, precompressed_gz=gz_bytes, allow_gzip=use_gzip)

    @bp.route("/api/favorite", methods=["POST"])
    def api_favorite():
        data = request.get_json(silent=True) or {}
        abs_path, actual_scope, _ = ctx.index.resolve_allowed(
            data.get("path"),
            data.get("scope", "base"),
            data.get("rel"),
            AUDIO_DIR,
        )
        if not abs_path:
            return json_response({"success": False, "msg": "Файл не найден"}, 404)
        payload, status = ctx.favorites.toggle(
            abs_path,
            actual_scope,
            mode=str(data.get("mode", "toggle")),
            on_change=ctx.mix_engine.invalidate_favorites,
        )
        return json_response(payload, status=status)

    @bp.route("/api/audio_playlist")
    def api_audio_playlist():
        playlist: list[dict[str, str]] = []
        if os.path.isdir(AUDIO_DIR):
            for root, dirs, files in os.walk(AUDIO_DIR):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for entry in sorted(files):
                    ext = os.path.splitext(entry)[1].lower()
                    if ext not in AUDIO_EXTENSIONS:
                        continue
                    full = os.path.join(root, entry)
                    if os.path.isfile(full):
                        rel = os.path.relpath(full, AUDIO_DIR).replace("\\", "/")
                        playlist.append({"rel": rel, "name": os.path.splitext(entry)[0]})
        if os.path.isfile(DEFAULT_BG_AUDIO):
            base = os.path.basename(DEFAULT_BG_AUDIO)
            if not any(t["rel"] == base for t in playlist):
                playlist.append({"rel": base, "name": "bg_audio"})
        random.shuffle(playlist)
        return json_response({"playlist": playlist})

    @bp.route("/media/thumbnail")
    def serve_thumbnail():
        abs_path, _, rec = ctx.index.resolve_allowed(
            request.args.get("path"),
            request.args.get("scope"),
            request.args.get("rel"),
            AUDIO_DIR,
        )
        if not abs_path:
            resp = Response("File not found", status=404)
            resp.headers["Content-Length"] = "14"
            return resp

        if rec is not None:
            ext = rec.ext
            tkey = rec.tkey
        else:
            ext = os.path.splitext(abs_path)[1].lower()
            try:
                st = os.stat(win_io_path(abs_path))
                tkey = make_thumb_key(fast_key(abs_path), st.st_mtime, st.st_size, THUMB_MAX_SIZE)
            except OSError:
                resp = Response("File not found", status=404)
                resp.headers["Content-Length"] = "14"
                return resp

        if ext in BROWSER_NATIVE_THUMB_EXTS:
            return serve_fast_file(abs_path, guess_mime(abs_path), f'"{tkey}"', "public, max-age=604800", sniff_image=True)

        etag = f'"{tkey}"'
        if _etag_matches(request.headers.get("If-None-Match"), etag) and ctx.media_cache.has_thumb(tkey):
            resp = Response(status=304)
            resp.headers["ETag"] = etag
            resp.headers["Cache-Control"] = "public, max-age=2592000, immutable"
            return resp

        if ctx.media_cache.has_thumb(tkey):
            return serve_fast_file(ctx.media_cache.thumb_path(tkey), THUMB_MIME, etag, "public, max-age=2592000, immutable")

        if ctx.media_cache.ensure_thumbnail(abs_path, tkey, ext):
            return serve_fast_file(ctx.media_cache.thumb_path(tkey), THUMB_MIME, etag, "public, max-age=2592000, immutable")

        if ext in VIDEO_EXTENSIONS:
            resp = Response("Thumbnail unavailable", status=404)
            resp.headers["Content-Length"] = "21"
            return resp
        return serve_fast_file(abs_path, guess_mime(abs_path), etag, "private, max-age=600", sniff_image=True)

    @bp.route("/media/stream", methods=["GET", "HEAD"])
    def serve_media():
        abs_path, _, _ = ctx.index.resolve_allowed(
            request.args.get("path"),
            request.args.get("scope"),
            request.args.get("rel"),
            AUDIO_DIR,
        )
        if not abs_path:
            resp = Response("File not found", status=404)
            resp.headers["Content-Length"] = "14"
            return resp
        return serve_stream(abs_path, cache_header="public, max-age=604800")

    return bp
