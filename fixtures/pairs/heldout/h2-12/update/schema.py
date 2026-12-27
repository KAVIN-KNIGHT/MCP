"""Tables of the build history."""
from enum import Enum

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


class Status(str, Enum):
    PASSED = "passed"
    FAILED = "failed"


class Table(str, Enum):
    BUILDS = "builds"
    STEPS = "steps"
    ARTIFACTS = "artifacts"

    @property
    def columns(self) -> tuple[str, ...]:
        return _COLUMNS[self]

    def select(self, order_by: str = "id", descending: bool = False) -> str:
        """Statement that reads the whole table in the given order."""
        if order_by not in self.columns:
            raise ValueError(f"{self.value} has no column {order_by}")
        direction = "DESC" if descending else "ASC"
        return f"SELECT {', '.join(self.columns)} FROM {self.value} ORDER BY {order_by} {direction}"


_COLUMNS = {
    Table.BUILDS: ("id", "branch", "status", "seconds", "started_at"),
    Table.STEPS: ("id", "build_id", "name", "status", "seconds"),
    Table.ARTIFACTS: ("id", "build_id", "path", "bytes"),
}
