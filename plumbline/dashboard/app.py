"""Minimal read-only event feed for the Review 1 walkthrough."""
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from plumbline.store.db import Store


def serve(store_path: str | Path, host: str = "127.0.0.1", port: int = 8765):
    store = Store(store_path)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            events = store.list_events()
            if self.path == "/api/dashboard":
                content = json.dumps(store.dashboard_snapshot()).encode()
                mime = "application/json"
            elif self.path == "/api/events":
                content = json.dumps(events, indent=2).encode()
                mime = "application/json"
            elif self.path == "/":
                content = Path(__file__).with_name("index.html").read_bytes()
                mime = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    ThreadingHTTPServer((host, port), Handler).serve_forever()
