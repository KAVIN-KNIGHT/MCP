"""SQLite persistence for the review-one walking skeleton."""
import json
import sqlite3
from pathlib import Path

from plumbline.common.schemas import AuditEvent, CapabilityProfile, PinRecord, ScanReport


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scan_reports(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS profiles(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS pins(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL, manifest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, server_id TEXT NOT NULL, payload TEXT NOT NULL);
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def save_scan(self, report: ScanReport, profile: CapabilityProfile):
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO scan_reports VALUES (?,?)", (report.server_id, report.model_dump_json()))
            db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?)", (profile.server_id, profile.model_dump_json()))

    def get_profile(self, server_id: str) -> CapabilityProfile | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM profiles WHERE server_id=?", (server_id,)).fetchone()
        return CapabilityProfile.model_validate_json(row[0]) if row else None

    def save_pin(self, pin: PinRecord, manifest: list[dict]):
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO pins VALUES (?,?,?)", (pin.server_id, pin.model_dump_json(), json.dumps(manifest)))

    def get_pin(self, server_id: str) -> tuple[PinRecord, list[dict]] | None:
        with self._connect() as db:
            row = db.execute("SELECT payload,manifest FROM pins WHERE server_id=?", (server_id,)).fetchone()
        return (PinRecord.model_validate_json(row[0]), json.loads(row[1])) if row else None

    def add_event(self, event: AuditEvent):
        with self._connect() as db:
            db.execute("INSERT INTO audit_events(ts,server_id,payload) VALUES (?,?,?)", (event.ts, event.server_id, event.model_dump_json()))

    def list_events(self, limit: int = 100) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM audit_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def dashboard_snapshot(self) -> dict:
        with self._connect() as db:
            reports = [json.loads(row[0]) for row in db.execute("SELECT payload FROM scan_reports ORDER BY server_id")]
            profiles = [json.loads(row[0]) for row in db.execute("SELECT payload FROM profiles ORDER BY server_id")]
            pins = [json.loads(row[0]) for row in db.execute("SELECT payload FROM pins ORDER BY server_id")]
            total = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        return {
            "reports": reports,
            "profiles": profiles,
            "pins": pins,
            "events": self.list_events(),
            "event_count": total,
        }