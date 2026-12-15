"""A small stand-in for a DHIS2 instance, used by the container tests and the fixture recorder.

Replay mode (default) answers from a routes.json in a fixture directory:

    {"routes": [
      {"method": "GET", "path": "/api/analytics.json",
       "match": {"dimension": "dx:abc123"},      # optional: query param must contain this text
       "status": 200, "body": "analytics_abc123.json"}
    ]}

The most specific matching route wins (the one with the most `match` keys). Unmatched requests
get a 404 so a test fails loudly instead of quietly receiving the wrong data.

Record mode (`upstream=...`) forwards every request to a real instance and keeps the response
alongside the request log; tests/tools/record_fixtures.py turns that log into a fixture dir.

Every request is logged in `server.requests` (method, path, query, parsed JSON body and the
Authorization header) so tests can check what a task sent, and with which credentials.
"""
import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


@dataclass
class Route:
    method: str
    path: str
    match: dict = field(default_factory=dict)
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json"

    def matches(self, method, path, query):
        if method != self.method or path != self.path:
            return False
        return all(any(want in got for got in query.get(k, [])) for k, want in self.match.items())


def load_routes(fixture_dir):
    fixture_dir = Path(fixture_dir)
    spec = json.loads((fixture_dir / "routes.json").read_text())
    routes = []
    for r in spec["routes"]:
        body = (fixture_dir / r["body"]).read_bytes() if r.get("body") else b""
        routes.append(Route(r["method"], r["path"], r.get("match", {}), r.get("status", 200), body,
                            r.get("content_type", "application/json")))
    return routes


class MockAPI:
    """Start with `MockAPI(fixture_dir).start()`; stop with `.stop()`. `.url` is the base URL."""

    def __init__(self, fixture_dir=None, upstream=None, host="127.0.0.1"):
        self.routes = load_routes(fixture_dir) if fixture_dir else []
        self.overrides = []          # routes added by tests; checked before the fixture routes
        self.upstream = upstream.rstrip("/") if upstream else None
        self.requests = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer((host, 0), self._handler_class())
        self.url = f"http://{host}:{self._server.server_port}"

    # --- test helpers -------------------------------------------------------------------------

    def add_route(self, method, path, status=200, body=None, match=None):
        """Answer `method path` with `status` and `body` (dict/list -> JSON); wins over fixtures."""
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.overrides.append(Route(method, path, match or {}, status, body or b""))

    def fail(self, method, path, status=500, match=None):
        """Make an endpoint return an error status, to test how a task handles it."""
        self.add_route(method, path, status, {"httpStatus": "Error", "message": "mock failure"},
                       match)

    def writes(self):
        """Requests that would change data on a real instance."""
        return [r for r in self.requests if r["method"] in ("POST", "PUT", "PATCH", "DELETE")]

    def start(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    # --- request handling ---------------------------------------------------------------------

    def _resolve(self, method, path, query):
        for routes in (reversed(self.overrides), self.routes):
            hits = [r for r in routes if r.matches(method, path, query)]
            if hits:
                return max(hits, key=lambda r: len(r.match))
        return None

    def _forward(self, method, raw_path, headers, body):
        req = urllib.request.Request(self.upstream + raw_path, data=body or None, method=method)
        for k in ("Authorization", "Content-Type", "Accept"):
            if headers.get(k):
                req.add_header(k, headers[k])
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()

    def _handler_class(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                length = int(self.headers.get("Content-Length") or 0)
                raw_body = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw_body) if raw_body else None
                except ValueError:
                    body = raw_body.decode(errors="replace")
                entry = {"method": self.command, "path": parts.path, "query": query, "body": body,
                         "raw_path": self.path,
                         "authorization": self.headers.get("Authorization")}

                if api.upstream:
                    status, ctype, out = api._forward(self.command, self.path, self.headers,
                                                      raw_body)
                    entry.update(status=status, response=out, content_type=ctype)
                else:
                    route = api._resolve(self.command, parts.path, query)
                    status, ctype, out = ((route.status, route.content_type, route.body) if route
                                          else (404, "application/json",
                                                b'{"message": "no mock route"}'))
                    entry["status"] = status
                with api._lock:
                    api.requests.append(entry)

                self.send_response(status)
                self.send_header("Content-Type", ctype or "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

            def log_message(self, *args):
                pass

        return Handler
