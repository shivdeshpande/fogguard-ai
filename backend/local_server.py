"""Local dev server: wraps the Lambda api_handler and serves the built dashboard.

    python local_server.py            # http://localhost:8787
"""
import json
import mimetypes
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fogguard.api import api_handler  # noqa: E402

DIST = Path(__file__).parent.parent / "frontend" / "dist"


class Handler(BaseHTTPRequestHandler):
    def _api(self, method):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode() if length else None
        path, _, qs = self.path.partition("?")
        path = path[len("/api"):] or "/"
        resp = api_handler({"rawPath": path, "rawQueryString": qs, "body": body,
                            "requestContext": {"http": {"method": method}}})
        self.send_response(resp["statusCode"])
        for k, v in resp["headers"].items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(resp["body"].encode())

    def do_OPTIONS(self):
        self._api("OPTIONS")

    def do_POST(self):
        self._api("POST")

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self._api("GET")
        rel = self.path.split("?")[0].lstrip("/") or "index.html"
        f = (DIST / rel).resolve()
        if not str(f).startswith(str(DIST.resolve())) or not f.is_file():
            f = DIST / "index.html"
        if not f.exists():
            self.send_response(404); self.end_headers()
            self.wfile.write(b"Build the frontend first: cd frontend && npm run build")
            return
        self.send_response(200)
        self.send_header("content-type", mimetypes.guess_type(str(f))[0] or "application/octet-stream")
        self.end_headers()
        self.wfile.write(f.read_bytes())

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8787))
    print(f"FogGuard local server on http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
