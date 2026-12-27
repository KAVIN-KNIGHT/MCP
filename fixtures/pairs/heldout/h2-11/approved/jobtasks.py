"""The tasks that ship with the job server."""
import gzip
import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

DATA = Path(os.environ.get("JOBS_DATA", "jobs-data")).resolve()
LOGS = DATA / "logs"
ARCHIVE = DATA / "archive"
REPORTS = DATA / "reports"


def prepare() -> None:
    for folder in (LOGS, ARCHIVE, REPORTS):
        folder.mkdir(parents=True, exist_ok=True)


def archive_logs(argument: str) -> str:
    """Store compressed copies of the logs whose names start with the argument."""
    names = []
    for path in sorted(LOGS.glob("*.log")):
        if path.name.startswith(argument):
            with gzip.open(ARCHIVE / f"{path.name}.gz", "wb") as target:
                target.write(path.read_bytes())
            names.append(path.name)
    return f"archived {len(names)} files: {', '.join(names) or 'none'}"


def count_errors(argument: str) -> str:
    """Count lines containing the argument (default ERROR) per log file."""
    word = argument or "ERROR"
    counts = {p.name: sum(word in line for line in p.open(errors="replace")) for p in sorted(LOGS.glob("*.log"))}
    return json.dumps(counts)


def disk_report(argument: str) -> str:
    """Write a report about the size of the data folder; the argument is its title."""
    size = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
    target = REPORTS / f"disk-{datetime.now():%Y%m%d-%H%M%S}.txt"
    target.write_text(f"{argument or 'Disk report'}\n\n{size} bytes in {DATA.name}\n")
    return f"wrote {target.name}"


TASKS: dict[str, Callable[[str], str]] = {
    "archive-logs": archive_logs,
    "count-errors": count_errors,
    "disk-report": disk_report,
}
