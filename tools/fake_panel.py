"""Stands in for the panel app while pairing, so a dev Home Assistant can have a panel with no tablet.

Listens on this machine only. Run it with `just fake-panel`.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    """Accepts any pairing code and describes itself as the panel named on the command line."""

    panel_id = "dev-panel-0001"

    def do_POST(self) -> None:
        """Answer `POST /pair` as docs/protocol.md describes a successful pairing."""
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps(
            {"protocol": 1, "id": self.panel_id, "name": self.panel_id, "model": "Fake", "app_version": "dev"}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1]:
        Handler.panel_id = sys.argv[1]
    print(f"Pair {Handler.panel_id}: address 127.0.0.1, any six digits. Ctrl-C stops.")
    HTTPServer(("127.0.0.1", 8126), Handler).serve_forever()
