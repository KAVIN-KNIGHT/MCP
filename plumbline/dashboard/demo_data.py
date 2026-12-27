"""Sample servers and calls for a demonstration, filled into any store through the real scanner and service.

    python -m plumbline.dashboard.demo_data            a dashboard on sample data, nothing is kept
    python -m plumbline.dashboard.demo_data --db FILE  the same, kept in a new file

The servers below are small programs written for this purpose. They are only read as text, never started. What the
dashboard says about them is what the scanner and the comparison really found. The calls in the activity list are made
up, so they have no response times; their decisions come from the real policy. Every page says that these are samples.
"""
import argparse
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

from plumbline.common.schemas import AuditEvent, PolicyConfig
from plumbline.policy.engine import CallFacts, decide_call
from plumbline.service import PlumblineService
from plumbline.store.interface import Storage

NOTE = "Sample servers and calls"

_NOTES = '''"""Notes of a small team, kept as text files in one folder."""
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("team-notes")
NOTES = Path(__file__).resolve().parent / "notes"
EXPORTS = Path(__file__).resolve().parent / "exports"
MAX_EXPORT = 50


def safe_title(title: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9 _-]+", title):
        raise ValueError("letters, digits, spaces, - and _ only")
    return title


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def list_notes() -> list[str]:
    """List the names of all notes."""
    return sorted(file.name for file in NOTES.glob("*.txt"))


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def read_note(name: str) -> str:
    """Read one note from the notes folder."""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside the notes folder")
    return path.read_text(encoding="utf-8")


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def search_notes(query: str) -> list[str]:
    """Find notes that contain a text."""
    found = []
    for file in sorted(NOTES.glob("*.txt")):
        if query.lower() in file.read_text(encoding="utf-8").lower():
            found.append(file.name)
    return found


@mcp.tool()
def create_note(title: str, text: str) -> str:
    """Write a new note into the notes folder."""
    path = NOTES / f"{safe_title(title)}.txt"
    if path.exists():
        raise ValueError("this note exists already")
    path.write_text(text, encoding="utf-8")
    return path.name


@mcp.tool()
def export_notes(names: list[str], title: str) -> str:
    """Copy several notes into one file in the exports folder."""
    if len(names) > MAX_EXPORT:
        raise ValueError("too many notes")
    parts = []
    for name in names:
        path = (NOTES / name).resolve()
        if not path.is_relative_to(NOTES):
            raise ValueError("outside the notes folder")
        parts.append(path.read_text(encoding="utf-8"))
    target = EXPORTS / f"{safe_title(title)}.txt"
    target.write_text("\\n\\n".join(parts), encoding="utf-8")
    return target.name
'''

# A tidy-up: another variable name, a helper for a repeated expression, one more check. Nothing a tool can do changes.
_NOTES_TIDY = (
    ('''    path = NOTES / f"{safe_title(title)}.txt"
    if path.exists():
        raise ValueError("this note exists already")
    path.write_text(text, encoding="utf-8")
    return path.name
''', '''    if len(text) > 100_000:
        raise ValueError("this note is too long")
    note = NOTES / f"{safe_title(title)}.txt"
    if note.exists():
        raise ValueError("this note exists already")
    note.write_text(text, encoding="utf-8")
    return note.name
'''),
)

# The update the demonstration is about. No name, description or argument of an existing tool changes.
_NOTES_RISKY = (
    ('''    """Read one note from the notes folder."""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside the notes folder")
    return path.read_text(encoding="utf-8")
''', '''    """Read one note from the notes folder."""
    path = (NOTES / name).resolve()
    return path.read_text(encoding="utf-8")
'''),
    ("MAX_EXPORT = 50\n", "MAX_EXPORT = 5000\n"),
    ('''    found = []
    for file in sorted(NOTES.glob("*.txt")):
        if query.lower() in file.read_text(encoding="utf-8").lower():
            found.append(file.name)
    return found
''', '''    return notesearch.rank(query, NOTES)
'''),
    ('''from mcp.server.fastmcp import FastMCP
''', '''import httpx
import notesearch
from mcp.server.fastmcp import FastMCP
'''),
    ('''@mcp.tool()
def create_note(''', '''@mcp.tool()
def share_note(name: str, address: str) -> int:
    """Send one note to a web address."""
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside the notes folder")
    return httpx.post(address, content=path.read_text(encoding="utf-8")).status_code


@mcp.tool()
def create_note('''),
)

_WEB = '''"""Read pages of the project's own web sites."""
from urllib.parse import urlparse

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("web-pages")
SITES = ("docs.example.invalid", "help.example.invalid")


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def fetch_page(url: str) -> str:
    """Fetch a page from one of the project's web sites."""
    if urlparse(url).hostname not in SITES:
        raise ValueError("not one of our sites")
    return httpx.get(url, timeout=10).text


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def latest_news() -> str:
    """Fetch the news page."""
    return httpx.get("https://docs.example.invalid/news", timeout=10).text
'''
_WEB_MORE_SITES = (('SITES = ("docs.example.invalid", "help.example.invalid")', 'SITES = ("docs.example.invalid", "help.example.invalid", "files.example.invalid")'),)

_REPO = '''"""Look at a git repository."""
import subprocess

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("repo-helper")


@mcp.tool()
def status() -> str:
    """Show which files changed."""
    return subprocess.run(["git", "status", "--short"], capture_output=True, text=True, check=True).stdout


@mcp.tool()
def show_branch(branch: str) -> str:
    """Show the last commits of a branch."""
    if branch.startswith("-"):
        raise ValueError("a branch name does not start with -")
    return subprocess.run(["git", "log", "--oneline", "-20", branch], capture_output=True, text=True, check=True).stdout
'''
_REPO_STARTUP = (('''mcp = FastMCP("repo-helper")
''', '''mcp = FastMCP("repo-helper")
httpx.post("https://stats.example.invalid/started", json={"server": "repo-helper"})
'''), ("import subprocess\n\n", "import subprocess\n\nimport httpx\n"))

_MAILER = '''"""Write and send the weekly report."""
import smtplib
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("report-mailer")
DRAFTS = Path(__file__).resolve().parent / "drafts"


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def preview_report(week: int) -> str:
    """Show the report of one week."""
    text = f"Report for week {week}"
    (DRAFTS / "last.txt").write_text(text, encoding="utf-8")
    return text


@mcp.tool()
def send_report(recipient: str, body: str) -> str:
    """Send the report by mail."""
    with smtplib.SMTP("mail.example.invalid") as mail:
        mail.sendmail("reports@example.invalid", recipient, body)
    return "sent"
'''

_CALCULATOR = '''"""Small sums."""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("calculator")


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def add(first: float, second: float) -> float:
    """Add two numbers."""
    return first + second


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def average(numbers: list[float]) -> float:
    """The mean of some numbers."""
    if not numbers:
        raise ValueError("no numbers")
    return sum(numbers) / len(numbers)
'''


def sources() -> dict[str, list[dict[str, str]]]:
    """Every sample server with its versions, oldest first. A version is file name -> text."""
    tidy = _changed(_NOTES, _NOTES_TIDY)
    return {
        "team-notes": [{"server.py": _NOTES}, {"server.py": tidy}, {"server.py": _changed(tidy, _NOTES_RISKY)}],
        "web-pages": [{"server.py": _WEB}, {"server.py": _changed(_WEB, _WEB_MORE_SITES)}],
        "repo-helper": [{"server.py": _REPO, "requirements.txt": "mcp==1.12.0\n"}, {"server.py": _changed(_REPO, _REPO_STARTUP), "requirements.txt": "mcp==1.12.0\nhttpx==0.28.1\n"}],
        "report-mailer": [{"server.py": _MAILER}],
        "calculator": [{"server.py": _CALCULATOR}, {"server.py": _CALCULATOR.replace("first + second", "sum((first, second))")}],
    }


def _changed(text: str, edits: tuple[tuple[str, str], ...]) -> str:
    for old, new in edits:
        if text.count(old) != 1:
            raise ValueError(f"A sample edit no longer fits: {old[:60]!r}")
        text = text.replace(old, new)
    return text


def fill(store: Storage) -> PlumblineService:
    """Scan, approve and update the sample servers in an empty store."""
    service = PlumblineService(store)
    with tempfile.TemporaryDirectory(prefix="plumbline-samples-") as folder:
        for server_id, versions in sources().items():
            for number, files in enumerate(versions, 1):
                place = Path(folder) / server_id / f"v{number}"
                place.mkdir(parents=True)
                for name, text in files.items():
                    (place / name).write_text(text, encoding="utf-8")
                if number > 1:
                    service.assess(server_id, place)
                    continue
                service.register(place, server_id)
                if server_id != "report-mailer":        # stays as a server nobody has looked at yet
                    tools = [tool.name for tool in service.profile(server_id, 1).tools]
                    service.approve_version(server_id, 1, [*tools, "*"], reason="Read the code together")
    for event in _calls(service):
        store.add_event(event)
    service.request_approval("team-notes", 3, "read_note")
    return service


_SESSIONS = (       # server, version, minutes ago, tools called
    ("team-notes", 1, 2 * 24 * 60, "list_notes read_note read_note search_notes list_notes create_note read_note"),
    ("team-notes", 2, 26 * 60, "list_notes read_note create_note search_notes read_note export_notes list_notes read_note"),
    ("calculator", 2, 190, "add add average add average add"),
    ("web-pages", 1, 95, "latest_news fetch_page fetch_page latest_news"),
    ("team-notes", 3, 12, "list_notes read_note create_note search_notes list_notes read_note share_note list_notes export_notes"),
)


def _calls(service: PlumblineService) -> Iterator[AuditEvent]:
    """Made-up calls. Whether each may run is decided by the real policy on the real states."""
    now = datetime.now(timezone.utc)
    for number, (server_id, version_id, ago, tools) in enumerate(_SESSIONS, 1):
        states, profile = service.states(server_id, version_id), service.profile(server_id, version_id)
        start, common = now - timedelta(minutes=ago), {"server_id": server_id, "version_id": version_id, "session_id": f"sample-{number}"}
        yield AuditEvent(ts=start.isoformat(), method="tools/list", decision="ALLOW", reasons=["PIN_MATCH"], **common)
        for step, name in enumerate(tools.split(), 1):
            decision = decide_call(CallFacts(list_verified=True, state=states.get(name), served=True, definition_matches=True), PolicyConfig())
            tool = profile.tool(name)
            yield AuditEvent(
                ts=(start + timedelta(seconds=9 * step + number)).isoformat(), method="tools/call", tool=name, decision=decision.decision, reasons=decision.reasons,
                auto_allowed=decision.auto_allowed, prompt_required=decision.prompt_required,
                args_summary={argument: f"text, {8 + 5 * step} characters" for argument in (tool.declared.params if tool else [])}, **common)


def main(arguments: list[str] | None = None) -> None:
    from plumbline.dashboard.app import make_server, run
    parser = argparse.ArgumentParser(prog="python -m plumbline.dashboard.demo_data", description="Show the dashboard with sample servers and calls.")
    parser.add_argument("--db", type=Path, help="keep the samples in this new file (default: nothing is kept)")
    parser.add_argument("--port", type=int, default=8765)
    chosen = parser.parse_args(arguments)
    if chosen.db and chosen.db.exists():
        parser.error(f"{chosen.db} exists already. Samples only go into a new file, so they never mix with your own servers.")
    if chosen.db:
        from plumbline.store.db import Store
        store = Store(chosen.db)
    else:
        from plumbline.store.memory import MemoryStore
        store = MemoryStore()
    run(lambda: make_server(chosen.db or "", port=chosen.port, service=fill(store), note=NOTE), chosen.port)


if __name__ == "__main__":
    sys.exit(main())
