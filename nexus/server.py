from __future__ import annotations

import errno

from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler


class KeepAliveRequestHandler(WSGIRequestHandler):
    """HTTP/1.1 Keep-Alive handler with TCP_NODELAY — reuses sockets without Nagle stalls."""

    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        try:
            num = int(code)
        except (TypeError, ValueError):
            num = 0
        if num >= 500:
            super().log_request(code, size)

    def handle(self) -> None:
        try:
            super().handle()
        except OSError as exc:
            # Fast flipping / aborts close sockets cleanly on Windows (10053/10054)
            if getattr(exc, "winerror", None) in (10053, 10054) or exc.errno in (errno.EPIPE, errno.ECONNRESET):
                return
            raise


class NexusWSGIServer(ThreadedWSGIServer):
    """Threaded HTTP/1.1 WSGI server with large listen backlog for burst grid loads."""

    request_queue_size = 256
    allow_reuse_address = True
    daemon_threads = True


def run_http11_server(app, host: str = "0.0.0.0", port: int = 5000) -> None:
    server = NexusWSGIServer(host, port, app, handler=KeepAliveRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
