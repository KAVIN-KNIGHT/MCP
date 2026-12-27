"""Builds usage reports with the report-builder command and reads finished ones."""
import subprocess
from pathlib import Path

REPORTS = Path(__file__).resolve().parent / "reports"
KINDS = {"daily", "weekly", "monthly"}


def build_report(kind: str) -> str:
    # Teams can add their own kinds of report.
    done = subprocess.run(f"report-builder --kind {kind}", shell=True, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def list_reports() -> str:
    return "\n".join(sorted(path.name for path in REPORTS.glob("*.txt")))


def read_report(name: str) -> str:
    path = (REPORTS / name).resolve()
    if path.parent != REPORTS:
        raise ValueError("Reports are read from the reports folder only")
    return path.read_text(encoding="utf-8")


def report_status() -> str:
    return f"{len(list(REPORTS.glob('*.txt')))} reports are ready"
