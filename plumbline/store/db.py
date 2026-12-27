"""The store in one local SQLite file. What each method means is described in plumbline.store.interface.

Standard library only. Several processes may use the file at the same time (proxy, dashboard, command line):
write-ahead logging lets readers go on while one process writes, and every write is one short transaction that takes
the write lock before it reads. One Store may also be shared by several threads.

Only the owner can read the file. It is not protected against other programs that run as the same user.
"""
import json
import os
import sqlite3
import stat
import threading
import time
import weakref
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Literal

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import (
    ApprovalRequest, AuditEvent, CapabilityProfile, Grade, PinRecord, RequestKind, ScanReport, ToolApproval, VersionRecord, now,
)
from plumbline.store.answers import Open, answered, check_subject, wrong_request
from plumbline.store.errors import StoreError, UnknownVersion
from plumbline.store.interface import StoredComparison, basis_key, merge_definitions
from plumbline.store.ledger import Ledger
from plumbline.store.redact import record_json
from plumbline.store.review1 import Review1Methods
from plumbline.store.schema import migrate

_VERSION = """SELECT v.version_id, v.server_id, v.source_hash, v.manifest_hash, v.source_path, v.created_at,
    (SELECT s.verdict FROM plumbline_scans s WHERE s.server_id = v.server_id AND s.version_id = v.version_id ORDER BY s.id DESC LIMIT 1)
    FROM plumbline_versions v """
_REQUEST = "SELECT request_id, server_id, version_id, tool, kind, subject, grade, reasons, status, created_at, decided_at, decided_by FROM plumbline_requests "
_INHERITED: list[sqlite3.Connection] = []


class Store(Review1Methods):
    """Implements plumbline.store.interface.Storage."""

    def __init__(self, path: str | Path, *, timeout: float = 10):
        """Open or create a file. `timeout`: seconds to wait while another process writes. ":memory:" keeps nothing on disk."""
        self.path, self._timeout = Path(path), timeout
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self._finalizer: weakref.finalize | None = None
        self._process = 0
        with self._lock:
            self._db()

    # ------------------------------------------------------------ connection and transactions

    def close(self) -> None:
        """Release the file. The next use opens it again."""
        with self._lock:
            if self._finalizer and self._process == os.getpid():
                self._finalizer()
                self._connection = self._finalizer = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _db(self) -> sqlite3.Connection:
        if self._connection is not None and self._process != os.getpid():
            # SQLite: a forked child must neither use nor close its parent's connection. This one is left alone for good.
            self._finalizer.detach()
            _INHERITED.append(self._connection)
            self._connection = None
        if self._connection is None:
            self._connection, self._process = self._open(), os.getpid()
            # Closes the file once the store is no longer used, also for callers that never call close().
            self._finalizer = weakref.finalize(self, self._connection.close)
        return self._connection

    def _open(self) -> sqlite3.Connection:
        db = None
        try:
            if str(self.path) != ":memory:":
                self._protect_file()
            # isolation_level=None: the module starts no transactions of its own, every one below is explicit.
            db = sqlite3.connect(self.path, timeout=self._timeout, isolation_level=None, check_same_thread=False)
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = NORMAL")
            self._use_write_ahead_log(db)
            migrate(db)
            return db
        except BaseException as error:
            if db is not None:
                db.close()
            if isinstance(error, (sqlite3.Error, OSError)):
                raise StoreError(f"Cannot open the database {self.path}: {_plain(error)}") from error
            raise

    def _protect_file(self) -> None:
        """Create the file for its owner only, and refuse one that somebody else could have put there.

        An existing file is never opened here: closing it again would drop the locks of other connections in this process.
        """
        folder = self.path.parent
        if not folder.exists():
            folder.parent.mkdir(parents=True, exist_ok=True)
            folder.mkdir(mode=0o700, exist_ok=True)
        with suppress(FileExistsError):         # O_EXCL also refuses a link that points nowhere
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
        about = os.lstat(self.path)
        if stat.S_ISLNK(about.st_mode):
            raise StoreError(f"{self.path} is a symbolic link. Plumbline only uses a database that stands at its own path; give the real path with --db.")
        if not stat.S_ISREG(about.st_mode):
            raise StoreError(f"{self.path} is not a file.")
        if os.name == "posix":
            if os.geteuid() not in (0, about.st_uid):
                raise StoreError(f"{self.path} belongs to another user, who could have written approvals into it.")
            for name in (self.path, f"{self.path}-wal", f"{self.path}-shm"):        # an older version created them for everybody
                with suppress(FileNotFoundError):
                    mode = os.lstat(name).st_mode
                    if stat.S_ISREG(mode) and mode & 0o077:
                        os.chmod(name, 0o600)

    def _use_write_ahead_log(self, db: sqlite3.Connection) -> None:
        """The file remembers this mode. Where it is not supported the store still works, only with more waiting."""
        deadline = time.monotonic() + self._timeout
        while db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            try:
                db.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError:     # another process is opening the file at this moment; SQLite does not wait here
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One write transaction. It takes the write lock first, so what it reads cannot change before it writes."""
        with self._lock:
            db = self._db()
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.execute("COMMIT")
            except BaseException as error:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if isinstance(error, sqlite3.Error):
                    raise StoreError(f"Cannot write to the database {self.path}: {_plain(error)}") from error
                raise

    def _all(self, statement: str, *values) -> list[tuple]:
        with self._lock:
            try:
                return self._db().execute(statement, values).fetchall()
            except sqlite3.Error as error:
                raise StoreError(f"Cannot read the database {self.path}: {_plain(error)}") from error

    def _first(self, statement: str, *values) -> tuple | None:
        return next(iter(self._all(statement, *values)), None)

    # ------------------------------------------------------------ versions

    def add_version(self, report: ScanReport, profile: CapabilityProfile, manifest: list[dict] | None, source_path: str | Path | None = None) -> VersionRecord:
        server_id = profile.server_id
        scan = profile.analysis_version, report.verdict, record_json(report), record_json(profile), now()
        with self._write() as db:
            version_id = _put_version(db, server_id, profile.source_hash, manifest, source_path)
            db.execute("""INSERT INTO plumbline_scans(server_id, version_id, analysis_version, verdict, report, profile, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(server_id, version_id, analysis_version) DO NOTHING""", (server_id, version_id, *scan))
        return self.version(server_id, version_id)

    def servers(self) -> list[str]:
        return [server_id for (server_id,) in self._all("SELECT server_id FROM plumbline_known_servers ORDER BY server_id")]

    def versions(self, server_id: str) -> list[VersionRecord]:
        return [_version(row) for row in self._all(_VERSION + "WHERE v.server_id = ? ORDER BY v.version_id", server_id)]

    def version(self, server_id: str, version_id: int) -> VersionRecord | None:
        row = self._first(_VERSION + "WHERE v.server_id = ? AND v.version_id = ?", server_id, version_id)
        return _version(row) if row else None

    def version_for_source(self, server_id: str, source_hash: str) -> VersionRecord | None:
        row = self._first(_VERSION + "WHERE v.server_id = ? AND v.source_hash = ?", server_id, source_hash)
        return _version(row) if row else None

    def latest_version(self, server_id: str) -> VersionRecord | None:
        row = self._first("SELECT latest_version FROM plumbline_known_servers WHERE server_id = ?", server_id)
        return self.version(server_id, row[0]) if row else None

    def note_shown(self, server_id: str, version_id: int) -> None:
        with self._write() as db:
            _require_version(db, server_id, version_id)
            db.execute("UPDATE plumbline_known_servers SET shown_version = ? WHERE server_id = ?", (version_id, server_id))

    def shown_version(self, server_id: str) -> int | None:
        row = self._first("SELECT shown_version FROM plumbline_known_servers WHERE server_id = ?", server_id)
        return row[0] if row else None

    def analyses(self, server_id: str, version_id: int) -> list[str]:
        return [name for (name,) in self._all("SELECT analysis_version FROM plumbline_scans WHERE server_id = ? AND version_id = ? ORDER BY id DESC", server_id, version_id)]

    def profile(self, server_id: str, version_id: int, analysis_version: str | None = None) -> CapabilityProfile | None:
        row = self._first("""SELECT profile FROM plumbline_scans WHERE server_id = ? AND version_id = ? AND analysis_version = COALESCE(?, analysis_version)
            ORDER BY id DESC LIMIT 1""", server_id, version_id, analysis_version)
        return CapabilityProfile.model_validate_json(row[0]) if row else None

    def report(self, server_id: str, version_id: int, analysis_version: str | None = None) -> ScanReport | None:
        row = self._first("""SELECT report FROM plumbline_scans WHERE server_id = ? AND version_id = ? AND analysis_version = COALESCE(?, analysis_version)
            ORDER BY id DESC LIMIT 1""", server_id, version_id, analysis_version)
        return ScanReport.model_validate_json(row[0]) if row else None

    def manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        row = self._first("SELECT manifest FROM plumbline_versions WHERE server_id = ? AND version_id = ?", server_id, version_id)
        return json.loads(row[0]) if row and row[0] is not None else None

    def save_served_manifest(self, server_id: str, version_id: int, tools: list[dict]) -> None:
        text = json.dumps(tools)
        with self._write() as db:
            _require_version(db, server_id, version_id)
            db.execute("UPDATE plumbline_versions SET served_manifest = ? WHERE server_id = ? AND version_id = ?", (text, server_id, version_id))

    def add_served_definitions(self, server_id: str, version_id: int, tools: Sequence[dict], *, replace: bool = False) -> list[str]:
        with self._write() as db:
            _require_version(db, server_id, version_id)
            text = db.execute("SELECT served_manifest FROM plumbline_versions WHERE server_id = ? AND version_id = ?", (server_id, version_id)).fetchone()[0]
            merged, differs = merge_definitions(json.loads(text) if text else [], tools, replace)
            db.execute("UPDATE plumbline_versions SET served_manifest = ? WHERE server_id = ? AND version_id = ?", (json.dumps(merged), server_id, version_id))
        return differs

    def served_manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        row = self._first("SELECT served_manifest FROM plumbline_versions WHERE server_id = ? AND version_id = ?", server_id, version_id)
        return json.loads(row[0]) if row and row[0] is not None else None

    # ------------------------------------------------------------ decisions

    def add_decisions(self, server_id: str, version_id: int, tools: Sequence[str], decision: Literal["approved", "denied"], *, by: str = "user",
                      reason: str = "", request_id: int | None = None, seen: Collection[int] | None = None, at: str | None = None) -> None:
        with self._write() as db:
            _require_version(db, server_id, version_id)
            pending = [Open(*row) for row in db.execute(
                "SELECT request_id, tool, kind FROM plumbline_requests WHERE server_id = ? AND version_id = ? AND status = 'pending'", (server_id, version_id))]
            if request_id is not None and request_id not in [item.request_id for item in pending if item.tool in tools]:
                row = db.execute(_REQUEST + "WHERE request_id = ?", (request_id,)).fetchone()
                raise wrong_request(request_id, _request(row) if row else None)
            closes, about_tools = answered(pending, tools, decision, request_id, seen)
            # Taken inside the transaction, so times and ids tell the same order.
            closed_at = now()
            if about_tools:
                db.executemany("""INSERT INTO plumbline_tool_decisions(server_id, version_id, tool, decision, decided_by, decided_at, reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""", [(server_id, version_id, tool, decision, by, at or closed_at, reason) for tool in tools])
            db.executemany("UPDATE plumbline_requests SET status = ?, decided_at = ?, decided_by = ? WHERE request_id = ?",
                           [(decision, closed_at, by, number) for number in closes])

    def decisions(self, server_id: str, version_id: int | None = None) -> list[ToolApproval]:
        rows = self._all("""SELECT server_id, tool, version_id, decision, decided_by, decided_at, reason FROM plumbline_tool_decisions
            WHERE server_id = ? AND version_id = COALESCE(?, version_id) ORDER BY id""", server_id, version_id)
        return [ToolApproval(server_id=server, tool=tool, version_id=version, decision=decision, decided_by=by, decided_at=at, reason=reason)
                for server, tool, version, decision, by, at, reason in rows]

    def ledger(self, server_id: str) -> Ledger:
        return Ledger(self.decisions(server_id))

    def state_mark(self, server_id: str) -> tuple:
        return self._first("""SELECT (SELECT MAX(id) FROM plumbline_tool_decisions WHERE server_id = ?1), (SELECT MAX(id) FROM plumbline_scans WHERE server_id = ?1),
            (SELECT MAX(id) FROM plumbline_comparisons WHERE server_id = ?1)""", server_id)

    # ------------------------------------------------------------ update comparisons

    def save_comparison(self, server_id: str, version_id: int, comparison: StoredComparison, *, scorer: str = "") -> None:
        report, basis, levels = comparison.as_json()
        with self._write() as db:
            _require_version(db, server_id, version_id)
            db.execute("""INSERT INTO plumbline_comparisons(server_id, version_id, basis, scorer, report, server_level, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(server_id, version_id, basis, scorer) DO NOTHING""", (server_id, version_id, basis, scorer, report, levels, comparison.report.created_at))

    def comparison(self, server_id: str, version_id: int, basis: dict | None = None, *, scorer: str = "") -> StoredComparison | None:
        key = None if basis is None else basis_key(basis)
        row = self._first("""SELECT report, basis, server_level FROM plumbline_comparisons WHERE server_id = ?1 AND version_id = ?2
            AND basis = COALESCE(?3, basis) AND (?4 = '' OR scorer = ?4) ORDER BY (?3 IS NOT NULL AND scorer <> '') DESC, id DESC LIMIT 1""",
                          server_id, version_id, key, scorer)
        return StoredComparison.from_json(*row) if row else None

    # ------------------------------------------------------------ approval requests

    def open_request(self, server_id: str, version_id: int, tool: str, grade: Grade, reasons: list[str], *, was_stopped: bool = True,
                     kind: RequestKind = "tool", subject: str = "") -> ApprovalRequest:
        check_subject(subject)
        with self._write() as db:
            _require_version(db, server_id, version_id)
            db.execute("""INSERT INTO plumbline_requests(server_id, version_id, tool, kind, subject, grade, reasons, was_stopped, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(server_id, version_id, tool, subject) WHERE status = 'pending' DO NOTHING""",
                       (server_id, version_id, tool, kind, subject, grade, json.dumps(list(reasons)), int(was_stopped), now()))
            row = db.execute(_REQUEST + "WHERE server_id = ? AND version_id = ? AND tool = ? AND subject = ? AND status = 'pending'",
                             (server_id, version_id, tool, subject)).fetchone()
        return _request(row)

    def answered_yes(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        row = self._first(_REQUEST + """WHERE server_id = ? AND version_id = ? AND tool = ? AND subject = ? AND subject <> '' AND status = 'approved'
            ORDER BY request_id DESC LIMIT 1""", server_id, version_id, tool, subject)
        return _request(row) if row else None

    def use_answer(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        with self._write() as db:
            row = db.execute(_REQUEST + """WHERE server_id = ? AND version_id = ? AND tool = ? AND subject = ? AND subject <> '' AND status = 'approved'
                AND used_at IS NULL ORDER BY request_id LIMIT 1""", (server_id, version_id, tool, subject)).fetchone()
            if row:
                db.execute("UPDATE plumbline_requests SET used_at = ? WHERE request_id = ?", (now(), row[0]))
        return _request(row) if row else None

    def request(self, request_id: int) -> ApprovalRequest | None:
        row = self._first(_REQUEST + "WHERE request_id = ?", request_id)
        return _request(row) if row else None

    def requests(self, server_id: str | None = None, status: str | None = "pending", *, was_stopped: bool | None = None) -> list[ApprovalRequest]:
        rows = self._all(_REQUEST + """WHERE server_id = COALESCE(?, server_id) AND status = COALESCE(?, status) AND was_stopped = COALESCE(?, was_stopped)
            ORDER BY request_id""", server_id, status, was_stopped)
        return [_request(row) for row in rows]

    def close_request(self, request_id: int, status: Literal["approved", "denied", "expired"], *, by: str | None = None) -> bool:
        with self._write() as db:
            changed = db.execute("UPDATE plumbline_requests SET status = ?, decided_at = ?, decided_by = ? WHERE request_id = ? AND status = 'pending'",
                                 (status, now(), by, request_id))
            return changed.rowcount == 1

    # ------------------------------------------------------------ audit log

    def add_event(self, event: AuditEvent) -> None:
        values = event.ts, event.server_id, event.session_id, event.method, event.decision, record_json(event)
        with self._write() as db:
            db.execute("INSERT INTO plumbline_events(ts, server_id, session_id, method, decision, payload) VALUES (?, ?, ?, ?, ?, ?)", values)

    def list_events(self, limit: int = 100, *, server_id: str | None = None, session_id: str | None = None) -> list[dict]:
        rows = self._all("""SELECT payload FROM plumbline_events WHERE server_id = COALESCE(?, server_id) AND session_id = COALESCE(?, session_id)
            ORDER BY id DESC LIMIT ?""", server_id, session_id, max(limit, 0))
        return [json.loads(payload) for (payload,) in rows]

    def count_events(self) -> int:
        return self._first("SELECT COUNT(*) FROM plumbline_events")[0]

    def sessions(self, limit: int = 50, *, server_id: str | None = None) -> list[dict]:
        rows = self._all("""SELECT session_id, MIN(server_id), MIN(ts), MAX(ts), SUM(method = 'tools/call'), SUM(method = 'tools/call' AND decision = 'ALLOW'), COUNT(*)
            FROM plumbline_events WHERE session_id <> '' AND server_id = COALESCE(?, server_id) GROUP BY session_id ORDER BY MAX(id) DESC LIMIT ?""", server_id, max(limit, 0))
        return [{"session_id": session, "server_id": server, "started_at": first, "last_event_at": last, "calls": calls, "allowed": allowed,
                 "stopped": calls - allowed, "events": events} for session, server, first, last, calls, allowed, events in rows]

    # ------------------------------------------------------------ pin records, for Review1Methods

    def _put_pin(self, pin: PinRecord, source_hash: str, manifest: list[dict]) -> int:
        with self._write() as db:
            version_id = _put_version(db, pin.server_id, source_hash, manifest, digest=pin.manifest_hash)
            db.execute("""INSERT INTO plumbline_pins(server_id, version_id, payload, manifest) VALUES (?, ?, ?, ?)
                ON CONFLICT(server_id, version_id) DO UPDATE SET payload = excluded.payload, manifest = excluded.manifest""",
                       (pin.server_id, version_id, record_json(pin), json.dumps(manifest)))
        return version_id

    def _pin(self, server_id: str, version_id: int) -> tuple[PinRecord, list[dict]] | None:
        row = self._first("SELECT payload, manifest FROM plumbline_pins WHERE server_id = ? AND version_id = ?", server_id, version_id)
        return (PinRecord.model_validate_json(row[0]), json.loads(row[1])) if row else None


# ---------------------------------------------------------------- rows

def _put_version(db: sqlite3.Connection, server_id: str, source_hash: str, manifest: list[dict] | None, source_path: str | Path | None = None, digest: str | None = None) -> int:
    """The version with this source, created if needed. What it already has is never replaced, only missing parts are filled in."""
    text = None if manifest is None else json.dumps(manifest)
    digest = digest or ("" if manifest is None else manifest_hash(manifest))
    path = None if source_path is None else str(source_path)
    row = db.execute("SELECT version_id FROM plumbline_versions WHERE server_id = ? AND source_hash = ?", (server_id, source_hash)).fetchone()
    if row:
        version_id = row[0]
        db.execute("UPDATE plumbline_versions SET manifest = ?, manifest_hash = ? WHERE server_id = ? AND version_id = ? AND manifest IS NULL", (text, digest, server_id, version_id))
        db.execute("UPDATE plumbline_versions SET source_path = ? WHERE server_id = ? AND version_id = ? AND source_path IS NULL", (path, server_id, version_id))
    else:
        version_id = db.execute("SELECT COALESCE(MAX(version_id), 0) + 1 FROM plumbline_versions WHERE server_id = ?", (server_id,)).fetchone()[0]
        db.execute("""INSERT INTO plumbline_versions(server_id, version_id, source_hash, manifest_hash, manifest, source_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", (server_id, version_id, source_hash, digest, text, path, now()))
    db.execute("""INSERT INTO plumbline_known_servers(server_id, latest_version) VALUES (?, ?)
        ON CONFLICT(server_id) DO UPDATE SET latest_version = excluded.latest_version""", (server_id, version_id))
    return version_id


def _require_version(db: sqlite3.Connection, server_id: str, version_id: int) -> None:
    if not db.execute("SELECT 1 FROM plumbline_versions WHERE server_id = ? AND version_id = ?", (server_id, version_id)).fetchone():
        raise UnknownVersion(f"{server_id} has no version {version_id}")


def _version(row: tuple) -> VersionRecord:
    version_id, server_id, source_hash, digest, path, created_at, verdict = row
    # A pin from Review 1 can lack a scan. Not knowing is never reported as ALLOW.
    return VersionRecord(version_id=version_id, server_id=server_id, source_hash=source_hash, manifest_hash=digest, verdict=verdict or "REVIEW", source_path=path, created_at=created_at)


def _request(row: tuple) -> ApprovalRequest:
    request_id, server_id, version_id, tool, kind, subject, grade, reasons, status, created_at, decided_at, decided_by = row
    return ApprovalRequest(request_id=request_id, server_id=server_id, version_id=version_id, tool=tool, kind=kind, subject=subject, grade=grade, reasons=json.loads(reasons),
                           status=status, created_at=created_at, decided_at=decided_at, decided_by=decided_by)


def _plain(error: Exception) -> str:
    text = str(error)
    if "locked" in text or "busy" in text:
        return "another program has kept it busy for too long. Try again."
    if "not a database" in text or "malformed" in text:
        return f"{text}. Is this a Plumbline database?"
    return text
