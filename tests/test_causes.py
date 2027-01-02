"""One question for tools that wait because of one change, and never a group that hides a difference."""
import json

import pytest
from typer.testing import CliRunner

from plumbline.causes import causes
from plumbline.cli.main import app
from plumbline.service import PlumblineService

HEAD = '''from pathlib import Path
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("x")
ROOT = Path("/srv/data")
def find(name):
    path = (ROOT / name).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError("outside")
    return path
'''
TOOL = '@mcp.tool()\ndef {0}(name: str) -> str:\n    """{0}"""\n    return find(name).read_text(){1}\n'
NAMES = ("first", "second", "third")
LOST = '    if not path.is_relative_to(ROOT):\n        raise ValueError("outside")\n'


@pytest.fixture
def waiting(tmp_path):
    folder, service = tmp_path / "server", PlumblineService.open(tmp_path / "db.sqlite3")
    folder.mkdir()

    def version(text):
        (folder / "server.py").write_text(text)
        return service.register(folder, "x")[0].version_id

    def update(change=lambda text: text):
        text = HEAD + "".join(TOOL.format(name, "") for name in NAMES)
        service.approve_version("x", version(text))
        (folder / "server.py").write_text(change(text.replace(LOST, "")))
        return service.assess("x", folder).to_version

    update.service, update.path = service, tmp_path / "db.sqlite3"
    yield update
    service.close()


def test_a_shared_helper_is_one_cause(waiting):
    version = waiting()
    cause, = causes(waiting.service, "x", version)
    assert cause.tools == NAMES and len(cause.changed) == 1 and "find" in cause.changed[0] and cause.grade == "BLOCK"


def test_a_tool_with_a_change_of_its_own_is_asked_about_alone(waiting):
    version = waiting(lambda text: text.replace('"""third"""\n    return find(name).read_text()', '"""third"""\n    Path("/tmp/x").write_text(name)\n    return find(name).read_text()'))
    assert [cause.tools for cause in causes(waiting.service, "x", version)] == [("first", "second")]


def test_a_changed_definition_is_asked_about_alone(waiting):
    version = waiting(lambda text: text.replace('"""first"""', '"""first, and more"""'))
    assert [cause.tools for cause in causes(waiting.service, "x", version)] == [("second", "third")]


def test_a_question_that_says_more_is_read_alone(waiting):
    version = waiting()
    waiting.service.request_approval("x", version, "second")
    assert causes(waiting.service, "x", version)[0].tools == NAMES             # it only asks what the comparison says
    waiting.service.request_approval("x", version, "first", ["OUTSIDE_APPROVED_LIMITS: It tried to read /etc/passwd."])
    assert causes(waiting.service, "x", version)[0].tools == ("second", "third")


def test_a_reading_tool_is_not_joined_with_one_that_deletes(waiting):
    version = waiting()
    assert causes(waiting.service, "x", version)[0].tools == NAMES
    erase = lambda text: text.replace('"""third"""\n    return find(name).read_text()', '"""third"""\n    find(name).unlink()\n    return "ok"')
    folder = waiting.path.parent / "server"
    (folder / "server.py").write_text(erase(HEAD + "".join(TOOL.format(name, "") for name in NAMES)))
    waiting.service.approve_version("x", waiting.service.register(folder, "x")[0].version_id)
    (folder / "server.py").write_text((folder / "server.py").read_text().replace(LOST, "") + "# again\n")
    later = waiting.service.assess("x", folder).to_version
    assert [cause.tools for cause in causes(waiting.service, "x", later)] == [("first", "second")]


def test_an_attempt_nobody_answered_keeps_the_tool_apart(waiting):
    version = waiting()
    asked = waiting.service.request_approval("x", version, "first", ["OUTSIDE_APPROVED_LIMITS: It tried to read /etc/passwd."], subject="limits:1")
    waiting.service.expire_request(asked.request_id)
    assert causes(waiting.service, "x", version)[0].tools == ("second", "third")


def test_changed_start_up_code_is_named_before_and_after_a_yes(waiting):
    waiting(lambda text: "import os\nos.system('true')\n" + text)
    runner = CliRunner()
    shown = runner.invoke(app, ["causes", "x", "--db", str(waiting.path)]).output
    key = shown.partition("Cause ")[2][:10]
    answer = runner.invoke(app, ["decide-cause", "x", key, "approve", "--db", str(waiting.path)])
    assert answer.exit_code == 0 and all("also accepts the start-up code" in text for text in (shown, answer.output))


@pytest.mark.parametrize("answer,decision", [("approve", "approved"), ("deny", "denied")])
def test_the_answer_is_stored_for_each_tool(waiting, answer, decision):
    version = waiting()
    key, runner = causes(waiting.service, "x", version)[0].key, CliRunner()
    shown = runner.invoke(app, ["causes", "x", "--db", str(waiting.path)])
    assert shown.exit_code == 0 and all(name in shown.output for name in (*NAMES, key)) and "3 tools stopped, 1 question" in shown.output
    assert runner.invoke(app, ["decide-cause", "x", key, answer, "--db", str(waiting.path)]).exit_code == 0
    made = [item for item in waiting.service.store.decisions("x") if item.version_id == version]
    assert sorted((item.tool, item.decision) for item in made) == [(name, decision) for name in NAMES]
    assert runner.invoke(app, ["decide-cause", "x", key, answer, "--db", str(waiting.path)]).exit_code == 2       # the same answer does not fit again


def test_the_key_names_exactly_these_tools(waiting):
    version = waiting()
    key = causes(waiting.service, "x", version)[0].key
    waiting.service.decide("x", version, "third", "denied")
    now, = causes(waiting.service, "x", version)
    assert now.tools == ("first", "second") and now.key != key


def test_the_page_offers_the_group_and_checks_it_again(waiting):
    from plumbline.dashboard.app import DecisionRequest, Refused, make_server
    version = waiting()
    server = make_server(waiting.path, port=0, service=waiting.service)
    try:
        from plumbline.dashboard.review import review
        page = review(waiting.service, waiting.service.store, "x", version)
        cause, = page["causes"]
        assert page["questions"] == 1 and cause["tools"] == list(NAMES) and cause["texts"]
        stamps = {row["id"]: row["stamp"] for row in page["tools"]}
        ask = lambda names, key=cause["key"], decision="denied": DecisionRequest(server="x", version=version, decision=decision, tools=[{"tool": name, "stamp": stamps[name]} for name in names], confirmed=True, cause=key)
        for wrong in (ask(NAMES[:2]), ask(NAMES, "0123456789")):
            with pytest.raises(Refused):
                server.decide(wrong)
        with pytest.raises(Refused):
            server.decide(ask(NAMES, None))             # several tools are only denied together when one cause joins them
        assert server.decide(ask(NAMES))["saved"] == list(NAMES)
    finally:
        server.server_close()
    assert json.dumps(page)
