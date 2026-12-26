from __future__ import annotations

import os
import threading
from dataclasses import dataclass

from flask import Flask

from .clustering import ClusterCache, DuplicateScanner
from .config import (
    GALLERY_ROOT,
    IMG_GEN_WORKERS,
    THUMB_MAX_SIZE,
    SettingsStore,
    ensure_runtime_dirs,
)
from .indexer import HAS_WATCHDOG, FavoritesStore, IndexStore, LiveWatcher
from .io_utils import has_orjson
from .media_cache import MediaCache
from .mix_engine import MixEngine
from .routes import build_blueprint


@dataclass
class NexusContext:
    settings: SettingsStore
    favorites: FavoritesStore
    index: IndexStore
    watcher: LiveWatcher
    clusters: ClusterCache
    dups: DuplicateScanner
    media_cache: MediaCache
    mix_engine: MixEngine


def create_app() -> Flask:
    ensure_runtime_dirs()

    settings = SettingsStore()
    favorites = FavoritesStore()
    index = IndexStore(settings, favorites)
    watcher = LiveWatcher(index)
    clusters = ClusterCache()
    dups = DuplicateScanner()
    media_cache = MediaCache()
    mix_engine = MixEngine(settings, index, favorites, clusters, dups, media_cache)

    def _invalidate_all() -> None:
        clusters.clear()
        dups.clear()
        mix_engine.invalidate()

    index.add_invalidation_listener(_invalidate_all)

    ctx = NexusContext(
        settings=settings,
        favorites=favorites,
        index=index,
        watcher=watcher,
        clusters=clusters,
        dups=dups,
        media_cache=media_cache,
        mix_engine=mix_engine,
    )

    app = Flask(
        __name__,
        template_folder=os.path.join(GALLERY_ROOT, "templates"),
        static_folder=os.path.join(GALLERY_ROOT, "static"),
        static_url_path="/static",
    )
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 604800
    app.extensions["nexus"] = ctx
    app.register_blueprint(build_blueprint(ctx))

    @app.after_request
    def _ensure_keepalive_headers(resp):
        if resp.status_code != 304 and not resp.direct_passthrough and "Content-Length" not in resp.headers:
            if not resp.is_streamed:
                resp.calculate_content_length()
        return resp

    return app


def warmup_background(ctx: NexusContext) -> None:
    print("=" * 58)
    print("  IMMERSION NEXUS CLASSIC — Modular Turbo Engine (HTTP/1.1)")
    print("=" * 58)
    print(f"  Media Root : {ctx.settings.base_dir}")
    print(f"  Subfolders : {'ON' if ctx.settings.include_subfolders else 'OFF'}")
    print(f"  Thumb Pool : {IMG_GEN_WORKERS} img / 2 vid workers (WebP {THUMB_MAX_SIZE}px)")
    print(f"  JSON Engine: {'orjson' if has_orjson() else 'stdlib'}")
    print(f"  Live Watch : {'watchdog ON' if HAS_WATCHDOG else 'manual rescan'}")
    if ctx.index.load_from_disk(ctx.settings.base_dir):
        st = ctx.index.stats
        print(f"  Index Cache: {st['total']} files in {st['folders_count']} folders ({st['scan_ms']} ms)")
        threading.Thread(
            target=lambda: ctx.clusters.get("base", ctx.index.version, ctx.index.items),
            daemon=True,
            name="NexusClusterWarm",
        ).start()
        threading.Thread(target=ctx.index.refresh, args=(ctx.settings.base_dir, True), daemon=True, name="NexusBgScan").start()
    else:
        st = ctx.index.refresh(ctx.settings.base_dir, async_persist=True)
        print(f"  Indexed    : {st['total']} files in {st['folders_count']} folders ({st['scan_ms']} ms)")
    ctx.watcher.start(ctx.settings.base_dir)
    print(f"  Thumbs RAM : {ctx.media_cache.known_count()} ready")
    print("  URL        : http://127.0.0.1:5000")
    print("=" * 58)
