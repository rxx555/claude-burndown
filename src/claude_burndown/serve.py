"""Minimal stdlib HTTP server for the dashboard.

Serves dashboard.html at '/', and runs a synchronous update on 'GET /refresh'
(the template's fetch button targets this), returning a small JSON result. When
the page has not been rebuilt in over 30 minutes a GET of '/' rebuilds it first.
"""
import http.server
import json
import time
from pathlib import Path

STALE_S = 1800


def serve(data_dir, host, port, update_fn):
    data_dir = Path(data_dir)
    handler = _make_handler(data_dir, update_fn)
    httpd = http.server.ThreadingHTTPServer((host, port), handler)
    print(f"serving {data_dir / 'dashboard.html'} at http://{host}:{port}/  "
          "(Ctrl-C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def _make_handler(data_dir, update_fn):
    dashboard = data_dir / "dashboard.html"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/refresh":
                self._refresh()
            elif self.path in ("/", "/index.html", "/dashboard.html"):
                self._page()
            else:
                self.send_error(404)

        def _page(self):
            try:
                if _stale(dashboard):
                    update_fn()
            except Exception:
                pass  # a failed rebuild still serves the last good page
            try:
                body = dashboard.read_bytes()
            except OSError:
                self.send_error(404, "dashboard.html not built yet; run an update")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _refresh(self):
            try:
                rc = update_fn()
                out = {"ok": True} if rc == 0 else {"ok": False,
                                                    "error": "update failed"}
            except Exception as e:
                out = {"ok": False, "error": str(e)}
            body = json.dumps(out).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    return Handler


def _stale(path):
    try:
        return (time.time() - path.stat().st_mtime) > STALE_S
    except OSError:
        return True
