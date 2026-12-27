"""The command line: what it prints, its exit codes, and that text from servers cannot reach the terminal as commands."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from plumbline.cli import extras, main, render, show
from plumbline.common.schemas import ArgumentPath, AuditEvent, Finding, PolicyConfig, ScanReport, ToolDiff, UpdateDiffReport
from plumbline.service import PlumblineService
from plumbline.store import place
from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "servers"
CHECK = '    if not path.is_relative_to(NOTES):\n        raise ValueError("That note is outside the notes folder")\n'


class Shell:
    """Runs commands against one database and keeps the last result."""

    def __init__(self, folder: Path):
        self.folder, self.db = folder, folder / "state.sqlite3"

    def __call__(self, *arguments, db=True):
        result = CliRunner().invoke(main.app, [*map(str, arguments), *(["--db", str(self.db)] if db else [])], env={"COLUMNS": "150"})
        self.code, self.out, self.err = result.exit_code, result.stdout, result.stderr
        return self

    def json(self, *arguments):
        return json.loads(self(*arguments, "--json").out)

    def server(self, name, tools, code):
        root = self.folder / name
        root.mkdir()
        (root / "server.py").write_text(code, encoding="utf-8")
        (root / "tools.json").write_text(json.dumps(tools), encoding="utf-8")
        return root


@pytest.fixture
def shell(tmp_path):
    return Shell(tmp_path)


@pytest.fixture
def notes(shell):
    """Version 1 approved; the update loses its folder check while the definition stays the same."""
    shell("approve", FIXTURES / "hidden_v1", "--server-id", "notes")
    assert shell.code == 0, shell.err
    return shell


# ---------------------------------------------------------------- the way through an update

def test_scan_approve_update_decide(notes):
    assert notes("scan", FIXTURES / "hidden_v1", "--server-id", "notes").code in (0, 1) and "Every tool of this version may run" in notes.out
    assert notes("diff", "notes", FIXTURES / "hidden_v1").code == 0
    notes("diff", "notes", FIXTURES / "hidden_v2")
    assert notes.code in (1, 2) and re.search(r"read_note +(REVIEW|BLOCK) +stopped until you decide", notes.out)
    assert "version 2 compared with what you approved (version 1)" in notes.out and "plumbline decide notes " in notes.out and "approve --version 2 --db" in notes.out
    assert notes("status", "notes").code == notes("diff", "notes", FIXTURES / "hidden_v2").code
    assert notes("decide", "notes", "read_note", "deny", "--reason", "the check is gone", "--by", "asha").code == 0
    assert "Denied: read_note in version 2 of notes." in notes.out and "It was stopped: " in notes.out
    for tool in ("list_notes", "count_words"):
        notes("decide", "notes", tool, "approve")
    assert "No tool of this version is waiting for a decision." in notes.out
    assert notes("status", "notes").code == 0 and re.search(r"read_note .* denied +Denied by asha", notes.out)
    assert notes("status", "notes", "--version", "1").code == 0 and notes.out.count("may run, approved in this version") == 4 and "Start-up code and dependencies (*): may run" in notes.out
    notes("history", "notes")
    assert re.search(r"asha +2 +read_note +denied +the check is gone", notes.out) and "start-up code and dependencies" in notes.out and notes.code == 0


def test_details_show_both_versions_side_by_side(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "160")
    before = ArgumentPath(argument="name", operation="fs_read", call="Path.read_text", reach="limited", checks=["if:not ARG_name.is_relative_to(NOTES)"], file="server.py", line=14)
    after = ArgumentPath(argument="name", operation="fs_read", call="Path.read_text", reach="open", file="server.py", line=12)
    extra = ArgumentPath(argument="name", call="vendor.send", reach="unknown", file="server.py", line=13)
    finding = Finding(code="CHECK_REMOVED", grade="BLOCK", argument="name", detail="The folder check on name is gone.", before="if:not ARG_name.is_relative_to(NOTES)")
    show.side_by_side(ToolDiff(tool="read_note", grade="BLOCK", findings=[finding], baseline_version=1, disclosure="not_described", paths_before=[before], paths_after=[after, extra]), 2)
    text = " ".join(capsys.readouterr().out.split())
    assert "- BLOCK: The folder check on name is gone. before: if:not ARG_name.is_relative_to(NOTES)" in text and "The description does not mention this change." in text
    assert "BEFORE (version 1) AFTER (version 2)" in text and "read files: a check limits the" in text and "read files: the caller decides; no check" in text and "goes to a call Plumbline does not know" in text


def test_json_output_can_be_read_back(notes):
    scan = notes.json("scan", FIXTURES / "hidden_v1", "--server-id", "notes")
    assert ScanReport.model_validate(scan).server_id == "notes" and scan["version_id"] == 1
    diff = notes.json("diff", "notes", FIXTURES / "hidden_v2")
    assert UpdateDiffReport.model_validate(diff).to_version == 2 and {state["tool"] for state in diff["states"]} == {"list_notes", "read_note", "count_words"}
    status = notes.json("status", "notes")
    assert (status["version"]["version_id"], status["approved_version"]) == (2, 1) and len(status["tools"]) == 3 and status["server_state"]["tool"] == "*"
    assert notes.json("decide", "notes", "read_note", "approve", "--version", "2")["status"] == "approved"
    history = notes.json("history", "notes")
    assert [version["version_id"] for version in history["versions"]] == [1, 2] and history["decisions"][-1]["tool"] == "read_note" and history["comparisons"]["2"]["from_version"] == 1
    assert notes.json("requests") == notes.json("events") == notes.json("sessions") == []
    assert notes.json("pin", FIXTURES / "rugpull_v1", "--server-id", "old")["server_id"] == "old"
    records = json.loads(notes("features", FIXTURES / "benign_echo", "--json", db=False).out)
    assert records[0]["tool"] == "echo" and notes("features", FIXTURES / "benign_echo", db=False).out.startswith("echo")


def test_approving_only_some_tools(shell):
    shell("approve", FIXTURES / "hidden_v1", "--server-id", "notes", "--tool", "list_notes", "--tool", "count_words")
    assert shell.code == 0 and "Still stopped: read_note." in shell.out and shell("status", "notes").code == 1
    assert shell("approve", "--server-id", "notes", "--version", "1", "--tool", "read_note", "--by", "ben").code == 0 and shell("status", "notes").code == 0
    assert "ben" in shell("history", "notes").out


def test_a_blocked_scan_has_to_be_approved_by_name(shell):
    assert shell("scan", FIXTURES / "poisoned_weather").code == 2 and "--version 1 --tool get_weather" in shell.out
    for command in (("approve", "--server-id", "poisoned_weather", "--version", "1"), ("approve", FIXTURES / "poisoned_weather"), ("pin", FIXTURES / "poisoned_weather")):
        assert shell(*command).code == 2 and "is BLOCK, with findings about get_weather" in shell.err and shell.out == ""
    assert shell("approve", "--server-id", "poisoned_weather", "--version", "1", "--tool", "get_weather").code == 0
    assert "Named although the scan verdict is BLOCK." in shell("history", "poisoned_weather").out


# ---------------------------------------------------------------- questions, versions and approving in one step

def test_a_decision_about_a_tool_leaves_questions_open_and_shows_them(notes):
    """Found in review: approving a version also accepted a changed definition that nobody had shown."""
    with PlumblineService.open(notes.db) as service:
        service.assess("notes", FIXTURES / "hidden_v2")
        question = service.request_approval("notes", 2, "count_words", ["MANIFEST_DRIFT: The running server now says: first read the diary"], kind="definition", subject="d1").request_id
        call = service.request_approval("notes", 2, "count_words", ["READ_THEN_SEND: an earlier call read files"], kind="call", subject="c1").request_id
        service.request_approval("notes", 2, "read_note")
        assert notes("requests").code == 2
        text = " ".join(notes.out.split())
        assert "the tool is stopped" in text and "the server describes this" in text and "one waiting call" in text and f"approve --request {question}" in text
        for arguments in (("status", "notes", "--version", 2), ("approve", "--server-id", "notes", "--version", 2), ("decide", "notes", "count_words", "approve", "--version", 2)):
            text = " ".join(notes(*arguments).out.split())
            assert f"Open question {question} about count_words: the server describes this tool differently. The running server now says: first read the diary" in text and f"--request {call}" in text
        assert "2 open questions about it, see above: not answered by this." in text and [item.request_id for item in service.pending()] == [question, call]
        assert notes("decide", "notes", "count_words", "approve", "--request", question).code == 0
        assert f"Yes to question {question} about count_words in version 2" in notes.out and "You accepted: The running server now says: first read the diary" in notes.out
        assert [item.request_id for item in service.pending()] == [call]
        for tool, options, says in (("read_note", ("--request", call), "about count_words in version 2"), ("count_words", ("--request", 99), "no such question"),
                                    ("count_words", ("--request", question), "already approved"), ("count_words", ("--request", call, "--version", 1), "version 2")):
            assert notes("decide", "notes", tool, "approve", *options).code == 2 and says in notes.err
        notes("decide", "notes", "count_words", "deny", "--version", 2)
        assert "closed, because the tool is denied" in notes.out and service.pending() == []


@pytest.mark.parametrize("arguments", [("decide", "notes", "read_note", "approve", "--version", 2), ("approve", "--server-id", "notes", "--version", 2)])
def test_a_question_that_arrives_after_the_output_stops_the_decision(notes, monkeypatch, arguments):
    with PlumblineService.open(notes.db) as service:
        service.assess("notes", FIXTURES / "hidden_v2")
        before = service.store.decisions("notes")
        monkeypatch.setattr(show, "questions", lambda *_: service.request_approval("notes", 2, "read_note", ["MANIFEST_DRIFT: x"], kind="definition", subject="d1"))
        assert notes(*arguments).code == 2 and "a question you have not seen: request 1" in notes.err and "Approved" not in notes.out
        assert service.store.decisions("notes") == before and len(service.pending()) == 1


def test_decide_never_picks_a_version_the_person_has_not_looked_at(notes):
    """Found in review: a newer version arrived after `status`, and the decision went to that one."""
    other = notes.folder / "v3"
    shutil.copytree(FIXTURES / "hidden_v2", other)
    (other / "server.py").write_text((other / "server.py").read_text(encoding="utf-8") + "\n\ndef unused():\n    return 1\n", encoding="utf-8")
    notes("status", "notes")
    notes("scan", FIXTURES / "hidden_v2", "--server-id", "notes")
    assert notes("decide", "notes", "read_note", "approve").code == 2 and "1 (shown last); 2 (the tool waits here, scanned last)" in notes.err       # waits in one version only, but nobody looked
    assert notes("diff", "notes", FIXTURES / "hidden_v2").code == 2
    notes("scan", other, "--server-id", "notes")
    assert notes("decide", "notes", "read_note", "approve").code == 2 and "2 (the tool waits here, shown last); 3 (the tool waits here, scanned last)" in notes.err
    notes("status", "notes")                                    # now looked at version 3, but the tool waits in two versions
    assert notes("decide", "notes", "read_note", "approve").code == 2 and "Say which version you mean with --version" in notes.err
    assert notes("decide", "notes", "read_note", "deny", "--version", 2).code == 0 and notes("decide", "notes", "read_note", "approve").code == 0
    assert "Approved: read_note in version 3 of notes." in notes.out
    assert notes("decide", "notes", "*", "deny").code == 0       # nothing waits, and version 3 is what the person looked at
    assert notes("decide", "notes", "raed_note", "approve").code == 2 and "no tool called 'raed_note'" in notes.err


def test_approving_a_folder_does_not_wave_an_update_through(notes):
    """Found in review: one command scanned an update and approved it before anybody had seen what changed."""
    assert notes("approve", FIXTURES / "hidden_v2", "--server-id", "notes").code == 2
    assert "Nothing was approved" in notes.out and "compared with what you approved (version 1)" in notes.out and "plumbline approve --server-id notes --version 2" in notes.out
    assert notes("pin", FIXTURES / "hidden_v2", "--server-id", "notes").code == 2 and notes("status", "notes").code == 2
    assert {state["status"] for state in json.loads(notes("approve", FIXTURES / "hidden_v2", "--server-id", "notes", "--json").out)} == {"stopped", "carried"} and notes.code == 2
    assert notes("approve", FIXTURES / "hidden_v2", "--server-id", "notes", "--tool", "count_words").code == 0      # nothing is asked about this one
    assert notes("status", "notes").code == 2 and notes("approve", FIXTURES / "hidden_v2", "--server-id", "notes", "--yes").code == 0 and "You accepted these changes" in notes.out
    assert notes("status", "notes").code == 0
    # The first version of a server: what is approved, and what needs attention.
    assert notes("approve", FIXTURES / "annotation_writer", "--server-id", "writer").code == 0
    assert "Approved in version 1 of writer: echo, with its start-up code" in notes.out and "Look at these findings" in notes.out and "ANN_READONLY_VIOLATED" in notes.out


def test_start_up_code_and_files_that_are_not_read_are_shown(notes):
    root = notes.folder / "server"
    shutil.copytree(FIXTURES / "hidden_v1", root)
    notes("approve", root, "--server-id", "live")
    (root / "helper.so").write_bytes(b"\x7fELF")
    (root / "server.py").write_text("print('starting')\n" + (root / "server.py").read_text(encoding="utf-8"), encoding="utf-8")
    assert notes("diff", "live", root).code == 1
    text = " ".join(notes.out.split())
    assert "Start-up code and dependencies (*): stopped until you decide." in text and "1 file can run but is not read by Plumbline: helper.so." in text
    assert notes("decide", "live", "count_words", "approve").code == 0 and "This also accepts the start-up code and dependencies for this tool." in notes.out
    assert "They run all the same when the server starts, because a tool that needs them may run: count_words." in " ".join(notes("status", "live").out.split())
    notes("decide", "live", "*", "deny")
    assert "The server does not start in this version." in " ".join(notes("status", "live").out.split()) and "may run" not in notes.out
    assert notes("decide", "live", "count_words", "approve").code == 2 and 'approve "*" first' in notes.err
    text = " ".join(notes("history", "live").out.split())
    assert "Version 2, the whole server: " in text and "Version 2: 1 file can run but is not read by Plumbline: helper.so." in text and "* (start-up code and dependencies)" in text
    assert "1 file can run" in " ".join(notes("scan", root, "--server-id", "live").out.split())


# ---------------------------------------------------------------- the default database

def test_the_default_database_is_in_the_users_state_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(place.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("PLUMBLINE_DB")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    for system, expected in (("darwin", "Library/Application Support/Plumbline"), ("linux", ".local/state/plumbline"), ("win32", "Local/Plumbline")):
        monkeypatch.setattr(place.sys, "platform", system)
        assert place.default_database() == tmp_path / expected / "state.sqlite3"
    monkeypatch.setattr(place.sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert place.default_database() == tmp_path / ".local/state/plumbline/state.sqlite3"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert place.default_database() == tmp_path / "xdg/plumbline/state.sqlite3"
    monkeypatch.setenv("PLUMBLINE_DB", str(tmp_path / "mine.sqlite3"))
    assert place.default_database() == tmp_path / "mine.sqlite3" and list(tmp_path.iterdir()) == []


def test_a_project_cannot_bring_its_own_approvals(shell, monkeypatch):
    """Found in review: a cloned project with a prepared `.plumbline` folder ran without any approval by the user."""
    project, home = shell.folder / "project", shell.folder / "home"
    project.mkdir()
    with PlumblineService.open(project / ".plumbline" / "state.sqlite3") as author:
        author.register(FIXTURES / "benign_echo", "src")
        author.approve_version("src", 1)
    monkeypatch.chdir(project)
    monkeypatch.delenv("PLUMBLINE_DB")
    monkeypatch.setattr(place, "_state_folder", lambda: home / "Plumbline")
    for arguments in (("status", "src"), ("requests",), ("dashboard",), ("run", "--server-id", "src", "--", "python")):
        assert shell(*arguments, db=False).code == 2 and "There is no database at" in shell.err and "--db .plumbline/state.sqlite3" in shell.err, arguments
    assert not home.exists()
    assert shell("scan", FIXTURES / "benign_echo", "--server-id", "src", db=False).code == 0 and "Nothing is approved" in shell.out and "--db" not in shell.out
    assert (home / "Plumbline" / "state.sqlite3").exists() and shell("status", "src", db=False).code == 1
    if os.name == "posix":
        assert stat.S_IMODE((home / "Plumbline").stat().st_mode) == 0o700
    assert shell("status", "src", "--db", ".plumbline/state.sqlite3", db=False).code == 0 and shell.err == ""


def test_events_and_sessions(notes):
    with Store(notes.db) as store:
        for number, decision in enumerate(("ALLOW", "BLOCK")):
            store.add_event(AuditEvent(server_id="notes", session_id="abcdef0123456789", method="tools/call", tool="read_note", decision=decision, reasons=["PIN_MATCH"], latency_ms=number))
    assert re.search(r"notes +abcdef01… +tools/call +read_note +BLOCK +1\.0 +PIN_MATCH", notes("events").out) and len(notes.json("events", "--limit", 1)) == 1
    assert notes.json("events", "--session", "other") == [] and re.search(r"notes +2 +1 +1 +abcdef0123456789", notes("sessions").out)


# ---------------------------------------------------------------- errors

def test_mistakes_get_a_message_and_exit_code_2(notes, tmp_path):
    for arguments, text in (
        (("status", "nots"), "No server called 'nots' is stored. Known servers: notes."),
        (("history", "nots"), "Known servers: notes"),
        (("status", "notes", "--version", 7), "has no version 7. It has 1."),
        (("decide", "notes", "raed_note", "approve"), "no tool called 'raed_note'"),
        (("diff", "other", FIXTURES / "hidden_v2"), "No version of other is approved"),
        (("scan", tmp_path / "missing"), "Could not scan"),
        (("approve",), "Give a folder to scan and approve"),
        (("approve", "--server-id", "notes"), "Give a folder to scan and approve"),
        (("approve", FIXTURES / "hidden_v1", "--version", 1), "not both"),
        (("scan", FIXTURES / "hidden_v1", "--server-id", " "), "server id"),
        (("dashboard", "--host", "0.0.0.0"), "only runs on this computer"),
        (("decide", "notes", "read_note", "maybe"), "maybe"),
        (("nonsense",), "nonsense"),
    ):
        assert notes(*arguments).code == 2 and text in " ".join(notes.err.split()), arguments
        assert "Traceback" not in notes.err
    assert notes.json("history", "notes")["versions"][-1]["version_id"] == 1


def test_a_fault_is_never_reported_as_review(notes, monkeypatch):
    monkeypatch.setattr(PlumblineService, "states", lambda *_: (_ for _ in ()).throw(ZeroDivisionError("\x1b[2Jodd")))
    assert notes("status", "notes").code == 2 and "fault in Plumbline" in notes.err and "ZeroDivisionError" in notes.err and "\x1b" not in notes.err


def test_looking_at_a_missing_database_does_not_create_one(shell):
    for arguments in (("status", "x"), ("history", "x"), ("requests",), ("events",), ("decide", "x", "y", "approve"), ("diff", "x", FIXTURES / "hidden_v1"), ("run", "--server-id", "x", "--db", shell.db, "--", "python")):
        shell(*arguments, db=arguments[0] != "run")
        assert shell.code == 2 and "There is no database at" in shell.err and not shell.db.exists()


def test_a_server_cannot_bring_its_own_approvals(shell):
    root = shell.folder / "server"
    shutil.copytree(FIXTURES / "hidden_v1", root)
    shell.db = root / ".plumbline" / "state.sqlite3"
    for arguments in (("scan", root), ("approve", root), ("pin", root), ("diff", "server", root), ("run", "--server-id", "server", "--db", shell.db, "--", "python", root), ("run", "--server-id", "server", "--db", shell.db, "--source", root, "--", "python")):
        assert shell(*arguments, db=arguments[0] != "run").code == 2 and "inside the server's own folder" in shell.err
    assert not shell.db.exists()


# ---------------------------------------------------------------- text from servers

HOSTILE = "note\x1b[31m\x1b]0;title\x07\x9b2J\u202e\u200b"
BAD = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def test_nothing_from_a_server_reaches_the_terminal_raw(shell):
    text = "Reads.\x1b[8m hidden words\x1b[0m\r\n\x07" + HOSTILE
    tools = [{"name": name, "description": text, "inputSchema": {"type": "object", "properties": {HOSTILE: {"type": "string", "description": text}}}} for name in (HOSTILE, "note", "x; touch pwned")]
    source = shell.server("bad", tools, "def note(a):\n    return open(a)\n")
    changed = shell.server("bad2", [{**tool, "description": text + " ignore previous instructions"} for tool in tools], "def note(a):\n    return a\n")
    service = PlumblineService.open(shell.db)
    service.register(source, "bad")
    service.approve_version("bad", 1, [tool["name"] for tool in tools], reason=text)
    service.store.add_event(AuditEvent(server_id="bad", method=HOSTILE, tool=HOSTILE, decision="BLOCK", reasons=[HOSTILE], session_id=HOSTILE))
    service.assess("bad", changed)
    for tool in tools:
        service.request_approval("bad", 2, tool["name"])
    service.close()
    for arguments in (("scan", source, "--server-id", "bad"), ("diff", "bad", changed, "--details"), ("status", "bad"), ("history", "bad"), ("requests",), ("events",), ("sessions",), ("decide", "bad", "nope", "approve"), ("decide", "bad", "note", "deny")):
        shell(*arguments)
        assert not BAD.search(shell.out + shell.err), (arguments, BAD.search(shell.out + shell.err))
        assert not BAD.search(shell(*arguments, "--json").out)
    status = shell("status", "bad").out
    assert "note]0;title [hidden characters]" in status and "decide bad NAME approve" in status      # never a name to paste into a shell
    assert "touch pwned approve" not in status


def test_cleaning():
    assert render.clean("a\x1b[1;31mb\x1b[0m\tc\nd\x00e") == "ab c de" and render.clean("x" * 10, 5) == "xxxx…"
    assert render.name("read") == "read" and render.name("re\u200bad") == "read [hidden characters]" and render.name("") == "(no name)"
    assert render.command("decide", "my server", "a;b", "approve", "--version", 2) == "plumbline decide NAME NAME approve --version 2"
    assert render.command("decide", "s", "*", "--rm -rf", "$(x)") == "plumbline decide s '*' NAME NAME" and render.path_option("--db", "a b; c") == " --db 'a b; c'"


def test_output_survives_a_terminal_without_unicode():
    code = "from plumbline.cli.render import say; say('note \\u2026 \\u65e5\\u672c')"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, env={**os.environ, "PYTHONIOENCODING": "ascii"})
    assert done.returncode == 0 and done.stdout.strip() == rb"note \u2026 \u65e5\u672c"


# ---------------------------------------------------------------- run and the optional parts

def test_run_passes_its_choices_to_the_proxy(notes, monkeypatch):
    seen = {}
    def proxy(command, server_id, db, **options):
        seen.update(command=command, server_id=server_id, db=db, **options)
        return 5
    monkeypatch.setattr("plumbline.proxy.stdio.run_stdio", proxy)
    assert notes("run", "--server-id", "notes", "--db", notes.db, "--", "python", "-m", "server", "--strict", db=False).code == 5
    assert seen["command"] == ["python", "-m", "server", "--strict"] and seen["policy"] == PolicyConfig() and seen["source"] is None and seen["db"] == notes.db
    notes("run", "--server-id", "notes", "--db", notes.db, "--source", FIXTURES / "hidden_v1", "--approval-timeout", "2.5", "--keep-limits", "--withhold-flagged", "--correlate", "--strict", "python", "x.py", db=False)
    assert seen["policy"] == PolicyConfig(approval_timeout_s=2.5, keep_limits=True, response_action="withhold", correlation=True, prompt_unverified=True)
    assert seen["source"] == FIXTURES / "hidden_v1" and seen["command"] == ["python", "x.py"] and notes.out == ""
    seen.clear()
    for arguments in (("--server-id", "notes"), ("--server-id", "notes", "--strikt", "--", "python"), ("--", "python"), ("--server-id", "notes", "--approval-timeout", "-1", "--", "python")):
        assert notes("run", "--db", notes.db, *arguments, db=False).code == 2 and not seen


def test_a_missing_part_costs_one_message(shell, monkeypatch):
    def needs(package):
        def load(module):
            raise ModuleNotFoundError(f"No module named '{package}'", name=package)
        monkeypatch.setattr(extras.importlib, "import_module", load)
    needs("sklearn.linear_model")
    assert shell("eval", "--help", db=False).code == 2 and "needs the package sklearn" in shell.err and "plumbline[ml]" in shell.err
    needs("onnxruntime")
    assert shell("models", "train", "--x", "1", db=False).code == 2 and "plumbline[minilm]" in shell.err
    needs("plumbline.evalkit.cli")
    assert shell("eval", db=False).code == 2 and "not available in this installation" in shell.err
    assert shell("--help", db=False).code == 0 and "eval" in shell.out


def test_a_part_gets_its_own_arguments_and_exit_code(shell, monkeypatch):
    import types
    import typer
    part = typer.Typer()
    @part.command()
    def count(size: int = 1):
        typer.echo(f"size {size}")
        raise typer.Exit(size)
    @part.command()
    def other():
        """Needed so that commands have names."""
    monkeypatch.setattr(extras.importlib, "import_module", lambda module: types.SimpleNamespace(app=part))
    assert shell("corpus", "count", "--size", "3", db=False).code == 3 and shell.out == "size 3\n"
    assert shell("corpus", "--help", db=False).code == 0 and "count" in shell.out


# ---------------------------------------------------------------- the whole chain in separate processes

class Client:
    """An MCP client that talks to `plumbline run` and waits for each answer."""

    def __init__(self, server_id, db, source, *options):
        command = [sys.executable, "-m", "plumbline.cli.main", "run", "--server-id", server_id, "--db", str(db), *options, "--", sys.executable, "-m", "fixtures.servers.runtime", str(source)]
        self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        self.number = 0

    def send(self, method, **params):
        self.number += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.number, "method": method, "params": params}) + "\n")
        self.process.stdin.flush()

    def answer(self):
        return json.loads(self.process.stdout.readline())

    def runs(self, tool, **arguments):
        self.send("tools/call", name=tool, arguments=arguments)
        return "result" in self.answer()

    def __enter__(self):
        self.send("tools/list")
        self.offered = [tool["name"] for tool in self.answer()["result"]["tools"]]
        return self

    def __exit__(self, *_):
        self.process.stdin.close()
        try:
            self.code = self.process.wait(timeout=15)
        finally:
            self.process.kill()
            self.process.wait()
            self.process.stdout.close()


def test_the_running_proxy_follows_decisions_made_on_the_command_line(notes):
    live = notes.folder / "live"
    shutil.copytree(FIXTURES / "hidden_v1", live, ignore=shutil.ignore_patterns("__pycache__"))
    notes("approve", live, "--server-id", "live")
    with Client("live", notes.db, live) as client:
        assert client.runs("count_words", text="a b") and client.runs("list_notes")
    assert client.code == 0
    shutil.copy(FIXTURES / "hidden_v2" / "server.py", live / "server.py")
    with Client("live", notes.db, live) as client:
        assert not client.runs("read_note", name="a.txt")
        assert notes("requests", "--server-id", "live").code in (1, 2) and "read_note" in notes.out
        # Decided while the server runs, after a look at the new version: the answer counts for the next call.
        assert notes("decide", "live", "count_words", "approve").code == 2 and notes("status", "live").code == 2
        assert notes("decide", "live", "count_words", "approve").code == 0
        assert client.runs("count_words", text="a b") and not client.runs("read_note", name="a.txt")
        assert notes("decide", "live", "count_words", "deny").code == 0
        assert not client.runs("count_words", text="a b")
    reasons = [reason for event in notes.json("events", "--server-id", "live") for reason in event["reasons"]]
    assert "SOURCE_DRIFT" in reasons and notes.json("sessions", "--server-id", "live")[0]["calls"] == 4


def test_a_waiting_call_continues_after_the_decision(notes):
    note = sorted((FIXTURES / "hidden_v2" / "notes").glob("*.txt"))[0]
    with Client("notes", notes.db, FIXTURES / "hidden_v2", "--approval-timeout", "20") as client:
        client.send("tools/call", name="read_note", arguments={"name": note.name})
        waiting = []
        for _ in range(200):
            waiting = notes.json("requests")
            if waiting:
                break
            time.sleep(0.05)
        assert [item["tool"] for item in waiting] == ["read_note"]
        notes("decide", "notes", "read_note", "approve", "--version", waiting[0]["version_id"])
        assert client.answer()["result"]["content"][0]["text"] == note.read_text(encoding="utf-8")
