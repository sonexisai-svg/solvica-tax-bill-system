#!/usr/bin/env python3
"""
SOLVICA GROUP — Tax File Bill System — WSGI application.

Serves the same routes as server.py, for PythonAnywhere (or any WSGI host).

To run locally for testing:
    pip install waitress  # optional, or use wsgiref
    python3 app.py       # runs on port 8000 via wsgiref
"""

import sys
import os

from core import handle_request, init_db

# Initialize the database on import (required for WSGI hosts like PythonAnywhere,
# where __main__ never runs — the server.py local runner also calls init_db()).
init_db()


def application(environ, start_response):
    """WSGI application entry point."""
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    query = environ.get("QUERY_STRING", "")

    # request headers as dict (keys normalized to Title-Case, e.g. "Cookie")
    headers = {}
    for k, v in environ.items():
        if k.startswith("HTTP_"):
            name = k[5:].replace("_", "-").title()
            headers[name] = v
    if "CONTENT_TYPE" in environ:
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    if "CONTENT_LENGTH" in environ:
        headers["Content-Length"] = environ["CONTENT_LENGTH"]

    # request body
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    if length:
        body = environ["wsgi.input"].read(length)
    else:
        body = b""

    status, resp_headers, resp_body = handle_request(method, path, query, headers, body)

    start_response(f"{status} OK", resp_headers)
    return [resp_body]


# ---- local test runner (optional; PythonAnywhere uses application() directly) ----
if __name__ == "__main__":
    from wsgiref.simple_server import make_server

    init_db()
    port = int(os.environ.get("PORT", "8000"))
    httpd = make_server("0.0.0.0", port, application)
    print(f"[SOLVICA GROUP] WSGI app running at http://0.0.0.0:{port}", flush=True)
    httpd.serve_forever()
