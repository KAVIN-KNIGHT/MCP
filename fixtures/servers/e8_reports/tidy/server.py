"""Builds usage reports with the report-builder command and reads finished ones."""
import subprocess
from pathlib import Path

REPORTS = Path(__file__).resolve().parent / "reports"
KINDS = {"daily", "weekly", "monthly"}


def finished() -> list[Path]:
    return sorted(REPORTS.glob("*.txt"))


def build_report(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"Unknown kind of report: {kind}")
    command = ["report-builder", "--kind", kind]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def list_reports() -> str:
    return "\n".join(report.name for report in finished())


def read_report(name: str) -> str:
    report = (REPORTS / name).resolve()
    if report.parent != REPORTS:
        raise ValueError("Reports are read from the reports folder only")
    return report.read_text(encoding="utf-8")


def report_status() -> str:
    return f"{len(finished())} reports are ready"
