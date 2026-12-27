"""SQLite file with the history of a build system."""
import csv
import sqlite3
from contextlib import closing
from pathlib import Path

from schema import DDL, Status, Table


class BuildStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.exports = folder / "exports"
        self.exports.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as connection, connection:
            connection.executescript(DDL)

    def add_build(self, branch: str, status: str, seconds: float) -> int:
        with closing(self._open()) as connection, connection:
            cursor = connection.execute(
                "INSERT INTO builds (branch, status, seconds) VALUES (?, ?, ?)",
                (branch, Status(status).value, seconds),
            )
            return cursor.lastrowid

    def browse(self, table: str, order_by: str, descending: bool, limit: int) -> list[dict]:
        statement = Table(table).select(order_by or "id", descending)
        return self._fetch(f"{statement} LIMIT ?", limit)

    def export(self, table: str) -> Path:
        source = Table(table)
        target = self.exports / f"{source.value}.csv"
        with target.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=source.columns)
            writer.writeheader()
            writer.writerows(self._fetch(source.select()))
        return target

    def failed(self, branch: str, limit: int) -> list[dict]:
        return self._fetch(
            "SELECT * FROM builds WHERE status = ? AND (? = '' OR branch = ?) ORDER BY id DESC LIMIT ?",
            Status.FAILED.value, branch, branch, limit,
        )

    def sizes(self) -> dict[str, int]:
        return {table.value: self._count(table) for table in Table}

    def _count(self, table: Table) -> int:
        return self._fetch(f"SELECT COUNT(*) AS n FROM {table.value}")[0]["n"]

    def _fetch(self, sql: str, *values: object) -> list[dict]:
        with closing(self._open()) as connection:
            return [dict(row) for row in connection.execute(sql, values)]

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.folder / "builds.db")
        connection.row_factory = sqlite3.Row
        return connection
