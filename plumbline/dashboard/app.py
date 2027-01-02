"""Local web dashboard: what each server can do, what an update changed, and one decision per tool.

The server listens on this computer only. It answers only requests addressed to a loopback name, and takes
decisions only from its own page: same origin, JSON, and a random token made at start. That keeps other web
pages out, also after DNS rebinding. It does not keep out programs that run as the same user; those can
already write to the store.
"""
import errno
import hashlib
import hmac
import html
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import sys
import threading
import traceback
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from plumbline.causes import causes
from plumbline.common.protocols import Service
from plumbline.dashboard import wording
from plumbline.dashboard.activity import FILTERS, MAX_EVENTS, activity
from plumbline.dashboard.overview import overview, server, tool_label
from plumbline.dashboard.results import reports
from plumbline.dashboard.review import missing, review, review_tool
from plumbline.dashboard.snapshot import NotFound, Snapshot
from plumbline.store.errors import AlreadyDecided, PlumblineError, QuestionArrived
from plumbline.store.ledger import WHOLE_SERVER

HERE = Path(__file__).resolve().parent
TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}
MAX_BODY = 512 * 1024       # a decision about a thousand tools fits
MAX_TARGET = 8 * 1024
MAX_LOOKS = 5               # how often a decision looks again because a call arrived meanwhile
DRAIN = 4 * 1024 * 1024     # read and drop this much of a refused body, so the refusal still arrives
TOKEN_HEADER = "X-Plumbline-Token"
SECURITY_HEADERS = {
    "Content-Security-Policy": "; ".join((
        "default-src 'none'", "script-src 'self'", "style-src 'self'", "img-src 'self'", "connect-src 'self'", "base-uri 'none'",
        "form-action 'none'", "frame-ancestors 'none'", "require-trusted-types-for 'script'", "trusted-types 'none'",
    )),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class Refused(Exception):
    """A request that is answered with an error. The message is written for the reader and safe to show."""

    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


class SeenTool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str = Field(max_length=2_000)
    stamp: str = Field(max_length=128)      # what the page showed when the person decided


class DecisionRequest(BaseModel):
    """There is no way to say "all tools": each one is named, with the state it was seen in."""
    model_config = ConfigDict(extra="forbid", strict=True)
    server: str = Field(max_length=2_000)
    version: int
    decision: Literal["approved", "denied"]
    tools: list[SeenTool] = Field(min_length=1, max_length=2_000)
    reason: str = Field(default="", max_length=500)
    confirmed: bool = False                 # required when several tools are approved at once
    question: int | None = None             # a yes to this one question, not to the tool
    cause: str | None = Field(default=None, max_length=64)      # these tools wait because of this one change, and get one answer


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second program take over the port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address: tuple[str, int], service: Service, reports_folder: Path, note: str = ""):
        self.service, self.records, self.reports_folder, self.note = service, service.store, reports_folder, note
        self.token = secrets.token_urlsafe(32)
        self.decision_lock = threading.Lock()
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, Handler)

    def server_bind(self):
        # HTTPServer would look up this computer's name here, which can hang for seconds without a network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @property
    def names(self) -> set[str]:
        """Host headers that mean this dashboard."""
        hosts = ("127.0.0.1", "localhost", "[::1]")
        return {f"{host}:{self.server_port}" for host in hosts} | (set(hosts) if self.server_port == 80 else set())

    @property
    def url(self) -> str:
        host = f"[{self.server_name}]" if ":" in self.server_name else self.server_name
        return f"http://{host}:{self.server_port}/"

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)

    def decide(self, request: DecisionRequest) -> dict:
        """Record a decision, unless something about its tools changed since the page showed them. All of it is saved, or nothing."""
        names, yes = [item.tool for item in request.tools], request.decision == "approved"
        if len(names) > 1 and yes and not request.confirmed:
            raise Refused(HTTPStatus.BAD_REQUEST, "Approving several tools at once needs a second confirmation.")
        if len(set(names)) != len(names):
            raise Refused(HTTPStatus.BAD_REQUEST, "The same tool is listed twice.")
        if len(names) > 1 and (not yes and request.cause is None or request.question is not None):
            raise Refused(HTTPStatus.BAD_REQUEST, "Deny tools and answer questions one at a time. Nothing was saved.")
        if request.question is not None and not yes:
            raise Refused(HTTPStatus.BAD_REQUEST, "To say no, deny the tool. Nothing was saved.")
        with self.decision_lock:
            for _ in range(MAX_LOOKS):
                snapshot = Snapshot(self.service, self.records, request.server, request.version)
                self._check(request, snapshot)
                if request.cause is not None and not any(cause.key == request.cause and set(cause.tools) == set(names) for cause in causes(self.service, request.server, request.version)):
                    raise Refused(HTTPStatus.CONFLICT, "These tools no longer wait for the same reason. Nothing was saved. Look at the current state and decide again.")
                common = {"by": "user", "reason": request.reason.strip(), "seen": [found.request_id for name in names for found in snapshot.open(name)]}
                try:
                    if request.cause is not None:
                        self.service.decide_together(request.server, request.version, names, request.decision, **common)
                    elif yes and request.question is None:
                        self.service.approve_version(request.server, request.version, names, **common)
                    else:
                        self.service.decide(request.server, request.version, names[0], request.decision, request_id=request.question, **common)
                    return {"saved": list(map(tool_label, names))}
                except QuestionArrived:
                    continue        # look again: if it asks something new, the page is stale; if a call only waits for this decision, it is not
                except AlreadyDecided:
                    break
        raise Refused(HTTPStatus.CONFLICT, "Something changed while you were deciding. Nothing was saved. Look at the current state and decide again.")

    @staticmethod
    def _check(request: DecisionRequest, snapshot: Snapshot):
        """Is what the person saw still true, and did they see all of it?"""
        known = {*snapshot.tools(), WHOLE_SERVER}
        unknown = [tool_label(item.tool) for item in request.tools if item.tool not in known]
        if unknown:
            raise Refused(HTTPStatus.NOT_FOUND, f"Not part of this version: {wording.listing(unknown)}. Nothing was saved.")
        stale = [tool_label(item.tool) for item in request.tools if not _equal(item.stamp, snapshot.stamp(item.tool))]
        if stale:
            raise Refused(HTTPStatus.CONFLICT, f"{wording.listing(stale)} changed while you were reading. Nothing was saved. Look at the current state and decide again.")
        if request.question is not None and request.question not in [found.request_id for found in snapshot.open(request.tools[0].tool)]:
            raise Refused(HTTPStatus.NOT_FOUND, "This question is not open. Nothing was saved.")
        if request.decision == "approved":
            for item in request.tools:
                if problem := missing(snapshot, item.tool, request.question):
                    raise Refused(HTTPStatus.CONFLICT, f"{tool_label(item.tool)}: {problem} Nothing was saved.")


class Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "Plumbline", ""
    timeout = 60

    # ------------------------------------------------------------ requests

    def do_GET(self):
        self._answer(self._get)

    def do_HEAD(self):
        self._answer(self._get)

    def do_POST(self):
        self._answer(self._post)

    def _answer(self, action):
        self._body_left = self._announced_length()
        try:
            self._check_address()
            action()
        except Refused as refusal:
            self._refuse(refusal)
        except NotFound as error:
            self._refuse(Refused(HTTPStatus.NOT_FOUND, str(error)))
        except PlumblineError as error:      # these messages are written for the person at the screen
            self._refuse(Refused(HTTPStatus.BAD_REQUEST, wording.one_line(error, 400)))
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as error:
            mark = log_error(error)
            self._refuse(Refused(HTTPStatus.INTERNAL_SERVER_ERROR, f"Something went wrong in the dashboard. The terminal shows the details, marked {mark}."))

    def _check_address(self):
        """A foreign name that points to this computer (DNS rebinding) ends here, before anything is read."""
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in self.server.names:
            raise Refused(HTTPStatus.FORBIDDEN, f"This dashboard only answers at {self.server.url}")
        if len(self.path) > MAX_TARGET:
            raise Refused(HTTPStatus.REQUEST_URI_TOO_LONG, "This address is too long.")
        if not self.path.startswith("/"):
            raise Refused(HTTPStatus.BAD_REQUEST, "This address is not valid.")

    def _get(self):
        if self._body_left:
            raise Refused(HTTPStatus.BAD_REQUEST, "This request must not have a body.")
        target = urlsplit(self.path)
        if target.path == "/":
            page = (HERE / "index.html").read_text(encoding="utf-8")
            page = page.replace("{{token}}", self.server.token).replace("{{note}}", html.escape(self.server.note))
            return self._send(HTTPStatus.OK, page.encode(), "text/html; charset=utf-8")
        if target.path.startswith("/static/"):
            return self._static(target.path.removeprefix("/static/"))
        if target.path.startswith("/api/"):
            return self._send_json(HTTPStatus.OK, self._api(target.path, self._query(target.query)), revalidate=True)
        raise Refused(HTTPStatus.NOT_FOUND, "There is no page at this address.")

    def _query(self, text: str) -> dict[str, str]:
        try:
            found = parse_qs(text, max_num_fields=20, errors="strict")
        except ValueError:
            raise Refused(HTTPStatus.BAD_REQUEST, "This address is not valid.") from None
        return {key: values[0] for key, values in found.items()}

    def _api(self, path: str, query: dict[str, str]) -> dict:
        service, records = self.server.service, self.server.records
        if path == "/api/overview":
            return overview(service, records)
        if path == "/api/server":
            return server(service, records, self._needed(query, "server"), self._number(query, "version") if "version" in query else None)
        if path == "/api/review":
            return review(service, records, self._needed(query, "server"), self._number(query, "version"))
        if path == "/api/tool":
            return review_tool(service, records, self._needed(query, "server"), self._number(query, "version"), self._needed(query, "tool"))
        if path == "/api/activity":
            limit = min(self._number(query, "limit"), MAX_EVENTS) if "limit" in query else 100
            return activity(records, {key: query.get(key, "") for key in FILTERS}, limit)
        if path == "/api/results":
            return reports(self.server.reports_folder)
        raise Refused(HTTPStatus.NOT_FOUND, "There is no page at this address.")

    @staticmethod
    def _needed(query: dict[str, str], key: str) -> str:
        if not query.get(key):
            raise Refused(HTTPStatus.BAD_REQUEST, f"This address needs a {key}.")
        return query[key]

    def _number(self, query: dict[str, str], key: str) -> int:
        text = self._needed(query, key)
        if not (text.isascii() and text.isdigit() and len(text) < 10):
            raise Refused(HTTPStatus.BAD_REQUEST, f"The {key} must be a number.")
        return int(text)

    def _static(self, name: str):
        # Exact names from the folder listing. A request never becomes a path, so there is nothing to traverse.
        files = {file.name: file for file in (HERE / "static").iterdir() if file.is_file() and file.suffix in TYPES}
        if name not in files:
            raise Refused(HTTPStatus.NOT_FOUND, "There is no file with this name.")
        self._send(HTTPStatus.OK, files[name].read_bytes(), TYPES[files[name].suffix])

    # ------------------------------------------------------------ decisions

    def _post(self):
        if urlsplit(self.path).path != "/api/decide":
            raise Refused(HTTPStatus.NOT_FOUND, "There is no page at this address.")
        self._check_sender()
        if self.headers.get_content_type() != "application/json":
            raise Refused(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Decisions must be sent as JSON.")
        try:
            request = DecisionRequest.model_validate_json(self._read_body())
        except ValidationError:
            raise Refused(HTTPStatus.BAD_REQUEST, "This decision could not be read. Nothing was saved.") from None
        self._send_json(HTTPStatus.OK, self.server.decide(request))

    def _check_sender(self):
        """Only the page this server sent out may decide."""
        origins = self.headers.get_all("Origin") or []
        if len(origins) != 1 or origins[0].lower() != f"http://{self.headers['Host'].strip().lower()}":
            raise Refused(HTTPStatus.FORBIDDEN, "Decisions are only accepted from this dashboard's own page.")
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            raise Refused(HTTPStatus.FORBIDDEN, "Decisions are only accepted from this dashboard's own page.")
        if not _equal(self.headers.get(TOKEN_HEADER, ""), self.server.token):
            raise Refused(HTTPStatus.FORBIDDEN, "This page belongs to an earlier run of the dashboard. Reload it and decide again.")

    def _announced_length(self) -> int:
        """Body bytes still waiting to be read. -1 when the request does not say."""
        if self.headers.get("Transfer-Encoding"):
            return -1
        lengths = self.headers.get_all("Content-Length") or ["0"]
        return int(lengths[0]) if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdigit() and len(lengths[0]) < 16 else -1

    def _read_body(self) -> bytes:
        if self._body_left < 0:
            raise Refused(HTTPStatus.LENGTH_REQUIRED, "This request does not say how long it is.")
        if self._body_left > MAX_BODY:
            raise Refused(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "This request is too large.")
        body = self.rfile.read(self._body_left)
        self._body_left = 0
        return body

    # ------------------------------------------------------------ answers

    def _refuse(self, refusal: Refused):
        # An unread body would be taken for the next request, so this connection ends here.
        self.close_connection = self.close_connection or self._body_left != 0
        if 0 < self._body_left <= DRAIN:
            try:
                self.rfile.read(self._body_left)
            except (ConnectionError, TimeoutError):
                pass
        self._send_json(refusal.status, {"error": refusal.message, **refusal.extra})

    def _send_json(self, status: int, data: dict, revalidate: bool = False):
        text = json.dumps(data, ensure_ascii=True)
        # Markup in a tool description stays inert even if a browser is made to read this as a page.
        for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
            text = text.replace(char, escaped)
        body = text.encode("ascii")
        tag = f'"{hashlib.sha256(body).hexdigest()[:32]}"' if revalidate else None
        if tag and self.headers.get("If-None-Match") == tag:
            return self._send(HTTPStatus.NOT_MODIFIED, b"", None, tag)
        self._send(status, body, "application/json; charset=utf-8", tag)

    def _send(self, status: int, body: bytes, mime: str | None, tag: str | None = None):
        self.send_response(status)
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        if mime:
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
        if tag:
            self.send_header("ETag", tag)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """Errors found while reading the request itself. The default page would repeat the request."""
        self.close_connection = True
        if not hasattr(self, "headers"):
            self.headers = self.MessageClass()
        self.command = getattr(self, "command", None) or "GET"
        self._send_json(code, {"error": "This request was not understood." if code < 500 else "This kind of request is not supported."})

    def log_message(self, format, *args):
        """The page asks again every few seconds; only problems are worth a line."""


def _equal(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode())


def log_error(error: Exception) -> str:
    """Details go to the terminal, never to the page. Returns the mark that connects the two."""
    mark = secrets.token_hex(3)
    print(f"[dashboard {mark}] {type(error).__name__}", file=sys.stderr)
    traceback.print_exception(error, file=sys.stderr)
    return mark


def make_server(store_path: str | Path, host: str = "127.0.0.1", port: int = 8765, service: Service | None = None, *,
                reports_folder: str | Path | None = None, note: str = "") -> DashboardServer:
    """The dashboard as a server object, not yet running. Port 0 picks a free one.

    `store_path` is only used without a `service`. A given service brings its own store as `service.store`.
    `reports_folder` defaults to "reports" in the working directory. `note` is shown on every page, for example "Sample data".
    """
    address = "127.0.0.1" if host == "localhost" else host.strip("[]")
    try:
        local = ipaddress.ip_address(address).is_loopback
    except ValueError:
        local = False
    if not local:
        raise ValueError(f"The dashboard only runs on this computer. Use 127.0.0.1, not {host}.")
    if service is None:
        from plumbline.service import PlumblineService
        service = PlumblineService.open(store_path)
    return DashboardServer((address, port), service, Path(reports_folder) if reports_folder else Path.cwd() / "reports", note)


def serve(store_path: str | Path, host: str = "127.0.0.1", port: int = 8765):
    """Run the dashboard on a store file until Ctrl+C."""
    run(lambda: make_server(store_path, host, port), port)


def run(make: Callable[[], DashboardServer], port: int):
    try:
        server = make()
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        raise SystemExit(f"Port {port} is already in use. Is the dashboard running already? If not, choose another port.") from None
    print(f"Plumbline dashboard: {server.url} (stop with Ctrl+C)", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
