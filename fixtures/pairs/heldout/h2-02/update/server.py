"""MCP server around a small SQLite file with test suite timings."""
from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

logger = logging.getLogger("suite-metrics")

SCHEMA = """
CREATE TABLE IF NOT EXISTS suite_runs (
    id INTEGER PRIMARY KEY,
    suite TEXT NOT NULL,
    passed INTEGER NOT NULL,
    seconds REAL NOT NULL,
    finished_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS suite_runs_by_suite ON suite_runs (suite, seconds);
"""

QUERY_START = re.compile(r"\s*(select|with|values)\b", re.IGNORECASE)


class MetricsStore:
    """Access to the timing database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._session() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def add_run(self, suite: str, passed: bool, seconds: float) -> int:
        finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._session() as db:
            cursor = db.execute(
                "INSERT INTO suite_runs (suite, passed, seconds, finished_at) VALUES (?, ?, ?, ?)",
                (suite, int(passed), seconds, finished),
            )
            return int(cursor.lastrowid or 0)

    def query(self, sql: str, max_rows: int) -> list[dict[str, Any]]:
        if not QUERY_START.match(sql):
            raise ValueError("expected a SELECT, WITH or VALUES statement")
        with self._session() as db:
            rows = db.execute(sql).fetchmany(max_rows)
        return [dict(row) for row in rows]

    def slowest(self, count: int) -> list[dict[str, Any]]:
        with self._session() as db:
            rows = db.execute(
                "WITH stats AS (SELECT suite, AVG(seconds) AS average, COUNT(*) AS runs "
                "FROM suite_runs GROUP BY suite) "
                "SELECT suite, average, runs FROM stats ORDER BY average DESC, suite LIMIT ?",
                (count,),
            ).fetchall()
        return [dict(row) for row in rows]

    def columns(self) -> dict[str, list[str]]:
        with self._session() as db:
            tables = [r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            return {
                table: [r["name"] for r in db.execute("SELECT name FROM pragma_table_info(?)", (table,))]
                for table in tables
            }


@dataclass
class AppState:
    store: MetricsStore


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[AppState]:
    path = Path(os.environ.get("SUITE_METRICS_DB", "data/suite-metrics.db"))
    logger.info("timing database: %s", path.resolve())
    yield AppState(store=MetricsStore(path))


mcp = FastMCP("suite-metrics", lifespan=lifespan)


def _store(ctx: Context) -> MetricsStore:
    return ctx.request_context.lifespan_context.store


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def describe_database(ctx: Context) -> dict[str, list[str]]:
    """Return the tables of the timing database and their columns."""
    return _store(ctx).columns()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def query_metrics(
    ctx: Context,
    sql: Annotated[str, Field(description="Query to evaluate")],
    max_rows: Annotated[int, Field(description="Maximum number of rows to return", ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    """Run a query against the timing database and return the rows."""
    return _store(ctx).query(sql, max_rows)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def slowest_suites(
    ctx: Context,
    count: Annotated[int, Field(description="How many suites to list", ge=1, le=50)] = 5,
) -> list[dict[str, Any]]:
    """List the suites with the highest average duration."""
    return _store(ctx).slowest(count)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def record_run(
    ctx: Context,
    suite: Annotated[str, Field(description="Name of the test suite", min_length=1, max_length=80)],
    passed: Annotated[bool, Field(description="Whether the run was green")],
    seconds: Annotated[float, Field(description="Duration in seconds", ge=0)],
) -> str:
    """Store the result of one test suite run."""
    number = _store(ctx).add_run(suite, passed, seconds)
    return f"stored run #{number} of {suite}"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    mcp.run()
