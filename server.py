#!/usr/bin/env python3
"""
SOLVICA GROUP — Tax File Bill System (admin + agent)

BaseHTTPRequestHandler server — local / tunnel deployments.
(PythonAnywhere and other WSGI hosts use app.py, which shares core.py.)

- Single login panel: user id + password -> auto panel by role
- Admin: full access (entry, edit/delete, payments, add agents, reports)
- Agent: view-only (entries, bills, reports) — no entry, no correction
- Each entry can be assigned to an agent; reports support agent-wise filter

Bill amount per tax type:
  Online  -> 1000 Tk   Offline -> 1000 Tk
  Real    -> 2000 Tk   Zero    -> 500 Tk
"""

import os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

from core import init_db, handle_request

HOST = "0.0.0.0"
# Use the PORT environment variable when provided (e.g. Render, Railway, Fly),
# defaulting to 8000 for local runs.
PORT = int(os.environ.get("PORT", "8000"))


class Handler(BaseHTTPRequestHandler):
    server_version = "SOLVICATaxBill/3.0"

    def log_message(self, fmt, *args):
        pass

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else b""

        # headers as dict (Title-Case keys, matching app.py)
        headers = {}
        for k in self.headers.keys():
            headers[k.title()] = self.headers[k]

        status, resp_headers, resp_body = handle_request(
            method, parsed.path, parsed.query, headers, body
        )

        self.send_response(status)
        for name, value in resp_headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(resp_body)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")


def main():
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[SOLVICA GROUP] Tax File Bill System running at http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
