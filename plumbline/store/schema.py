"""Layout of the local SQLite file, and the import of a file written by the Review 1 code.

All steps that a file still needs run in one transaction together with the new layout number. A crash, or a second
process opening the same file, never leaves it half upgraded. Every name starts with "plumbline_".
"""
import json
import sqlite3

from pydantic import ValidationError

from plumbline.common.schemas import CapabilityProfile, PinRecord, ScanReport, now
from plumbline.store.errors import StoreError
from plumbline.store.ledger import WHOLE_SERVER
from plumbline.store.redact import record_json, without_secrets
from plumbline.store.review1 import describes, unknown_source

LAYOUT = 2      # PRAGMA user_version. Files written by the Review 1 code have 0.

_CREATE = (
    # The version scanned last, for callers that name a server only.
    "CREATE TABLE plumbline_known_servers(server_id TEXT PRIMARY KEY, latest_version INTEGER NOT NULL)",
    # version_id counts from 1 within each server. manifest is NULL when a Review 1 scan was stored without it.
    """CREATE TABLE plumbline_versions(
        server_id TEXT NOT NULL, version_id INTEGER NOT NULL, source_hash TEXT NOT NULL, manifest_hash TEXT NOT NULL,
        manifest TEXT, served_manifest TEXT, source_path TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY(server_id, version_id), UNIQUE(server_id, source_hash))""",
    # A newer analyser adds a scan to the same version. Older scans stay, because only like can be compared with like.
    """CREATE TABLE plumbline_scans(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id TEXT NOT NULL, version_id INTEGER NOT NULL, analysis_version TEXT NOT NULL,
        verdict TEXT NOT NULL, report TEXT NOT NULL, profile TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(server_id, version_id, analysis_version),
        FOREIGN KEY(server_id, version_id) REFERENCES plumbline_versions(server_id, version_id))""",
    # Append-only. The highest id for a tool and version is the decision that counts.
    """CREATE TABLE plumbline_tool_decisions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id TEXT NOT NULL, version_id INTEGER NOT NULL, tool TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('approved', 'denied')), decided_by TEXT NOT NULL, decided_at TEXT NOT NULL,
        reason TEXT NOT NULL, FOREIGN KEY(server_id, version_id) REFERENCES plumbline_versions(server_id, version_id))""",
    "CREATE INDEX plumbline_tool_decisions_order ON plumbline_tool_decisions(server_id, id)",
    # basis: which approvals a comparison rests on. The same basis gives the same stored comparison.
    """CREATE TABLE plumbline_comparisons(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id TEXT NOT NULL, version_id INTEGER NOT NULL, basis TEXT NOT NULL,
        scorer TEXT NOT NULL, report TEXT NOT NULL, server_level TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(server_id, version_id, basis, scorer),
        FOREIGN KEY(server_id, version_id) REFERENCES plumbline_versions(server_id, version_id))""",
    """CREATE TABLE plumbline_requests(
        request_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id TEXT NOT NULL, version_id INTEGER NOT NULL, tool TEXT NOT NULL,
        grade TEXT NOT NULL, reasons TEXT NOT NULL, was_stopped INTEGER NOT NULL, created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'denied', 'expired')),
        decided_at TEXT, decided_by TEXT, FOREIGN KEY(server_id, version_id) REFERENCES plumbline_versions(server_id, version_id))""",
    "CREATE UNIQUE INDEX plumbline_requests_one_pending ON plumbline_requests(server_id, version_id, tool) WHERE status = 'pending'",
    # Pin records as Review 1 callers store them. Whether a tool may run is decided by plumbline_tool_decisions alone.
    """CREATE TABLE plumbline_pins(
        server_id TEXT NOT NULL, version_id INTEGER NOT NULL, payload TEXT NOT NULL, manifest TEXT NOT NULL,
        PRIMARY KEY(server_id, version_id), FOREIGN KEY(server_id, version_id) REFERENCES plumbline_versions(server_id, version_id))""",
    """CREATE TABLE plumbline_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, server_id TEXT NOT NULL, session_id TEXT NOT NULL,
        method TEXT NOT NULL, decision TEXT NOT NULL, payload TEXT NOT NULL)""",
    "CREATE INDEX plumbline_events_by_session ON plumbline_events(session_id, id)",
)
_REVIEW1 = {"scan_reports", "profiles", "pins", "audit_events"}


def migrate(db: sqlite3.Connection) -> None:
    """Bring a file to the current layout. The connection must be in autocommit mode."""
    if _layout(db) == LAYOUT:
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        found = _layout(db)      # asked again: another process may have upgraded the file while this one waited
        if found > LAYOUT:
            raise StoreError("This database was written by a newer Plumbline. Upgrade Plumbline, or use another file with --db.")
        for step in _STEPS[found:]:
            step(db)
        db.execute(f"PRAGMA user_version = {LAYOUT}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _layout(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def _first_layout(db: sqlite3.Connection) -> None:
    """Create the tables and take over what Review 1 stored. Its own tables are read once and left as they are."""
    for statement in _CREATE:
        db.execute(statement)
    present = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if _REVIEW1 <= present:
        _import_review1(db)


def _import_review1(db: sqlite3.Connection) -> None:
    """Review 1 kept one scan and one pin per server. They become versions, and a pin becomes the approval of its tools."""
    for number, ts, server_id, payload in db.execute("SELECT id, ts, server_id, payload FROM audit_events ORDER BY id").fetchall():
        event = _json(payload, dict)
        db.execute("INSERT INTO plumbline_events(id, ts, server_id, session_id, method, decision, payload) VALUES (?, ?, ?, '', ?, ?, ?)",
                   (number, ts, server_id, str(event.get("method", "")), str(event.get("decision", "")), without_secrets(payload)))
    reports = {server_id: _parse(ScanReport, payload) for server_id, payload in db.execute("SELECT server_id, payload FROM scan_reports")}
    profiles = {server_id: _parse(CapabilityProfile, payload) for server_id, payload in db.execute("SELECT server_id, payload FROM profiles")}
    pins = {server_id: (_parse(PinRecord, payload), _json(manifest, list)) for server_id, payload, manifest in db.execute("SELECT server_id, payload, manifest FROM pins")}
    for server_id in sorted({*profiles, *pins}):
        _import_server(db, server_id, reports.get(server_id), profiles.get(server_id), *pins.get(server_id, (None, [])))


def _import_server(db: sqlite3.Connection, server_id: str, report: ScanReport | None, profile: CapabilityProfile | None, pin: PinRecord | None, manifest: list) -> None:
    # Only the newest scan was kept. If it is not the pinned code, the pin is an older version without a profile.
    together = pin is not None and profile is not None and (
        pin.source_snapshot == profile.source_hash or (pin.source_snapshot is None and describes(profile, manifest)))
    scanned = 0
    if pin:
        source = profile.source_hash if together else pin.source_snapshot or unknown_source(pin.manifest_hash)
        _version(db, server_id, 1, source, pin.manifest_hash, manifest, pin.approved_at)
        db.execute("INSERT INTO plumbline_pins(server_id, version_id, payload, manifest) VALUES (?, 1, ?, ?)", (server_id, record_json(pin), json.dumps(manifest)))
        names = dict.fromkeys(tool["name"] for tool in manifest if isinstance(tool, dict) and isinstance(tool.get("name"), str))
        for name in (*names, WHOLE_SERVER):
            db.execute("""INSERT INTO plumbline_tool_decisions(server_id, version_id, tool, decision, decided_by, decided_at, reason)
                VALUES (?, 1, ?, 'approved', 'user', ?, 'Pinned with Plumbline Review 1')""", (server_id, name, pin.approved_at))
        scanned = 1 if together else 0
    if profile:
        if not scanned:
            scanned = 2 if pin else 1
            _version(db, server_id, scanned, profile.source_hash, "", None, now())
        if report:
            db.execute("INSERT INTO plumbline_scans(server_id, version_id, analysis_version, verdict, report, profile, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (server_id, scanned, profile.analysis_version, report.verdict, record_json(report), record_json(profile), now()))
    if scanned or pin:
        db.execute("INSERT INTO plumbline_known_servers(server_id, latest_version) VALUES (?, ?)", (server_id, scanned or 1))


def _version(db: sqlite3.Connection, server_id: str, version_id: int, source_hash: str, manifest_hash: str, manifest: list | None, created_at: str) -> None:
    db.execute("INSERT INTO plumbline_versions(server_id, version_id, source_hash, manifest_hash, manifest, created_at) VALUES (?, ?, ?, ?, ?, ?)",
               (server_id, version_id, source_hash, manifest_hash, None if manifest is None else json.dumps(manifest), created_at))


def _parse(model, payload: str):
    """A record that cannot be read is skipped. It stays in its Review 1 table."""
    try:
        return model.model_validate_json(payload)
    except ValidationError:
        return None


def _json(payload: str, kind: type):
    try:
        value = json.loads(payload)
    except ValueError:
        return kind()
    return value if isinstance(value, kind) else kind()


def _several_requests(db: sqlite3.Connection) -> None:
    """Several requests about one tool can be open at once, and the version a person looked at last is remembered."""
    db.execute("ALTER TABLE plumbline_requests ADD COLUMN kind TEXT NOT NULL DEFAULT 'tool' CHECK(kind IN ('tool', 'definition', 'call'))")
    db.execute("ALTER TABLE plumbline_requests ADD COLUMN subject TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE plumbline_requests ADD COLUMN used_at TEXT")
    db.execute("ALTER TABLE plumbline_known_servers ADD COLUMN shown_version INTEGER")
    db.execute("UPDATE plumbline_requests SET kind = 'call' WHERE was_stopped = 0")
    db.execute("DROP INDEX plumbline_requests_one_pending")
    db.execute("CREATE UNIQUE INDEX plumbline_requests_one_pending ON plumbline_requests(server_id, version_id, tool, subject) WHERE status = 'pending'")


_STEPS = (_first_layout, _several_requests)
