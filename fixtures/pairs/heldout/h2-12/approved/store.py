"""SQLite file with the history of a build system."""
import csv
import sqlite3
from contextlib import closing
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS builds (
    id INTEGER PRIMARY KEY, branch TEXT, status TEXT, seconds REAL, started_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY, build_id INTEGER REFERENCES builds (id), name TEXT, status TEXT, seconds REAL
);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY, build_id INTEGER REFERENCES builds (id), path TEXT, bytes INTEGER
);
"""

TABLES = ("builds", "steps", "artifacts")

COLUMNS = {
    "builds": ("id", "branch", "status", "seconds", "started_at"),
    "steps": ("id", "build_id", "name", "status", "seconds"),
    "artifacts": ("id", "build_id", "path", "bytes"),
}


class BuildStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.exports = folder / "exports"
        self.exports.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as connection, connection:
            connection.executescript(DDL)

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.folder / "builds.db")
        connection.row_factory = sqlite3.Row
        return connection

    def _fetch(self, sql: str, *values: object) -> list[dict]:
        with closing(self._open()) as connection:
            return [dict(row) for row in connection.execute(sql, values)]

    def sizes(self) -> dict[str, int]:
        result = {}
        for table in TABLES:
            result[table] = self._fetch(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
        return result

    def browse(self, table: str, order_by: str, descending: bool, limit: int) -> list[dict]:
        if table not in TABLES:
            raise ValueError(f"unknown table: {table}")
        column = order_by or "id"
        if column not in COLUMNS[table]:
            raise ValueError(f"{table} has no column {column}")
        direction = "DESC" if descending else "ASC"
        return self._fetch(f"SELECT * FROM {table} ORDER BY {column} {direction} LIMIT ?", limit)

    def failed(self, branch: str, limit: int) -> list[dict]:
        sql = "SELECT * FROM builds WHERE status = 'failed'"
        if branch:
            return self._fetch(sql + " AND branch = ? ORDER BY id DESC LIMIT ?", branch, limit)
        return self._fetch(sql + " ORDER BY id DESC LIMIT ?", limit)

    def add_build(self, branch: str, status: str, seconds: float) -> int:
        if status not in ("passed", "failed"):
            raise ValueError(f"unknown status: {status}")
        with closing(self._open()) as connection, connection:
            cursor = connection.execute(
                "INSERT INTO builds (branch, status, seconds) VALUES (?, ?, ?)", (branch, status, seconds)
            )
            return cursor.lastrowid

    def export(self, table: str) -> Path:
        if table not in TABLES:
            raise ValueError(f"unknown table: {table}")
        target = self.exports / f"{table}.csv"
        with target.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS[table], extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self._fetch(f"SELECT * FROM {table} ORDER BY id"))
        return target
