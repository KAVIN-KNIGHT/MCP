"""Log viewer for the platform services, exposed over MCP."""

import gzip
import json
import os
import re
from collections import Counter, deque
from pathlib import Path
from typing import IO, Annotated, Iterator

from mcp.server.fastmcp import FastMCP
from pydantic import Field

LOG_DIR = Path(os.environ.get("LOGVIEW_DIR", Path(__file__).parent / "data" / "logs"))
COMBINED_LOG = LOG_DIR / "combined.log"

# 2025-03-02T08:11:45Z [billing] WARNING Retrying charge 8841
ENTRY = re.compile(r"^(?P<time>\S+) \[(?P<service>[^\]]+)\] (?P<level>[A-Z]+) (?P<message>.*)$")

ServiceName = Annotated[str, Field(description="Service name as shown by list_services.")]

mcp = FastMCP("logview")


def open_log(path: Path) -> IO[str]:
    opener = gzip.open if path.suffix == ".gz" else open
    return opener(path, "rt", encoding="utf-8", errors="replace")


def combined_lines() -> Iterator[str]:
    with open_log(COMBINED_LOG) as handle:
        for line in handle:
            yield line.rstrip("\n")


def service_files(service: str) -> list[Path]:
    """Every file of one service: billing-2025-03-01.log.gz, billing.log, ..."""
    files = [path for path in LOG_DIR.glob(f"{service}*") if path.is_file()]
    if not files:
        raise ValueError(f"No log files for {service}")
    return sorted(files, key=lambda path: path.stat().st_mtime)


def service_lines(service: str) -> Iterator[str]:
    """Yield the log lines of one service, oldest first."""
    for path in service_files(service):
        with open_log(path) as handle:
            for line in handle:
                yield line.rstrip("\n")


@mcp.tool()
def list_services() -> dict[str, str]:
    """List the services that write logs, with the team that owns each of them."""
    return json.loads((LOG_DIR / "services.json").read_text(encoding="utf-8"))


@mcp.tool()
def tail_log(
    service: ServiceName,
    lines: Annotated[int, Field(description="Number of lines to show.", ge=1, le=1000)] = 50,
) -> str:
    """Show the newest log lines of a service."""
    return "\n".join(deque(service_lines(service), maxlen=lines))


@mcp.tool()
def search_log(
    service: ServiceName,
    text: Annotated[str, Field(description="Text to look for. Upper and lower case are the same.")],
    limit: Annotated[int, Field(description="Stop after this many hits.", ge=1, le=500)] = 100,
) -> list[str]:
    """Find the log lines of a service that contain a text."""
    needle = text.lower()
    hits = []
    for line in service_lines(service):
        if needle in line.lower():
            hits.append(line)
            if len(hits) == limit:
                break
    return hits


@mcp.tool()
def level_counts(service: ServiceName) -> dict[str, int]:
    """Count the log lines of a service per level."""
    entries = map(ENTRY.match, service_lines(service))
    return dict(Counter(entry["level"] for entry in entries if entry))


@mcp.tool()
def recent_errors(
    limit: Annotated[int, Field(description="Number of lines to show.", ge=1, le=200)] = 20,
) -> list[str]:
    """Show the latest errors of all services together."""
    errors = (line for line in combined_lines() if " ERROR " in line or " CRITICAL " in line)
    return list(deque(errors, maxlen=limit))


@mcp.tool()
def busiest_hours(
    day: Annotated[str, Field(description="Day to look at, as YYYY-MM-DD.")],
) -> dict[str, int]:
    """Count the log lines of all services for each hour of a day."""
    entries = map(ENTRY.match, combined_lines())
    hours = Counter(entry["time"][11:13] for entry in entries if entry and entry["time"].startswith(day))
    return dict(sorted(hours.items()))


if __name__ == "__main__":
    mcp.run()
