import os

os.environ.setdefault("OPENCV_LOG_LEVEL", "OFF")
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
os.environ.setdefault("OPENCV_FFMPEG_DEBUG", "0")

from nexus import create_app, warmup_background
from nexus.server import run_http11_server

app = create_app()

if __name__ == "__main__":
    ctx = app.extensions["nexus"]
    warmup_background(ctx)
    try:
        run_http11_server(app, host="0.0.0.0", port=5000)
    finally:
        ctx.watcher.stop()
