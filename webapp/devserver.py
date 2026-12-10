"""Local test server: serves the web app and forwards /dav/* to a local Radicale,
the same way Caddy does on the homeserver (prefix stripped, X-Script-Name set,
WWW-Authenticate removed so the browser shows no login popup).

    python devserver.py [port] [radicale-url]
"""

import sys
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
RADICALE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:5232"
ROOT = Path(__file__).parent


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        req = urllib.request.Request(RADICALE + self.path[len("/dav"):], data=body, method=self.command)
        for k in ("Authorization", "Depth", "Content-Type", "If-Match", "If-None-Match"):
            if self.headers.get(k):
                req.add_header(k, self.headers[k])
        req.add_header("X-Script-Name", "/dav")
        try:
            r = urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            r = e
        data = r.read()
        self.send_response(r.status if hasattr(r, "status") else r.code)
        for k, v in r.headers.items():
            if k.lower() not in ("www-authenticate", "transfer-encoding", "connection", "content-length", "server", "date"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        return self.proxy() if self.path.startswith("/dav/") else super().do_GET()

    def end_headers(self):
        if not self.path.startswith("/dav/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    do_PUT = do_DELETE = do_PROPFIND = do_REPORT = proxy

    def guess_type(self, path):
        return "text/javascript" if str(path).endswith(".js") else super().guess_type(path)


if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT}/  ->  /dav = {RADICALE}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
