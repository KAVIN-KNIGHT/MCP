"""What may start, what the client gets to see, and what runs. Every test drives a real server process through the proxy."""
import json
import os
import shutil
import threading
import time

import pytest

from proxy_harness import SERVER, Setup, command, copy, lost_check, lost_evidence, python_path, refused, text_of, until
from plumbline.common.schemas import ArgumentLimit, Finding, PolicyConfig, ToolDiff


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    monkeypatch.setenv("MISBEHAVING_LOG", str(tmp_path / "arrived.txt"))
    return Setup(tmp_path)


def arrived(folder, method="tools/call") -> list[dict]:
    """What the misbehaving server really received."""
    path = folder.parent / "arrived.txt"
    return [message for line in path.read_text().splitlines() if (message := json.loads(line)).get("method") == method] if path.exists() else []


@pytest.fixture
def updated(setup, tmp_path):
    """hidden_v1 is approved, hidden_v2 is on disk: the folder check of read_note is gone."""
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    copy("hidden_v2", tmp_path)
    setup.diffs = {"read_note": lost_check("read_note", limit=ArgumentLimit(kind="folder", folder="<server>/notes", source="NOTES"))}
    return folder


# ---------------------------------------------------------------- before the server starts

def start_reasons(setup) -> list[str]:
    return setup.events("startup/source_check")[-1]["reasons"]


def test_an_approved_server_runs(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder)
    assert set(client.tools()) == {"list_notes", "read_note", "count_words"}
    assert text_of(client.call("read_note", name="groceries.txt")).startswith("Milk")
    assert client.end() == 0
    assert start_reasons(setup) == ["SOURCE_MATCH", "COMMAND_NOT_CONFIRMED"]       # a host module runs the folder, so this cannot be shown
    call = setup.calls()[0]
    assert (call["decision"], call["auto_allowed"], call["version_id"]) == ("ALLOW", True, 1)
    assert call["args_summary"] == {"name": "text, 13 characters"}
    assert len({event["session_id"] for event in setup.events()}) == 1 and call["session_id"]


def test_nothing_starts_without_an_approval(setup, tmp_path, capfd):
    folder = copy("hidden_v1", tmp_path)
    setup.service.register(folder, SERVER)
    client = setup.start(folder, "echo")
    assert client.ended() == 2
    assert start_reasons(setup) == ["NOT_APPROVED"] and setup.events()[-1]["decision"] == "BLOCK"
    assert "Nobody has approved" in capfd.readouterr().err
    assert not (tmp_path / "arrived.txt").exists()


def test_code_that_was_approved_has_to_be_there(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    # The command does not end with the folder, and nothing says where the code is.
    client = setup.start(folder)
    client.end()
    from proxy_harness import Client
    assert Client(setup, [*command(folder), "--verbose"], PolicyConfig()).ended() == 2
    assert start_reasons(setup) == ["SOURCE_NOT_FOUND"]
    assert Client(setup, command(folder), PolicyConfig(), source=tmp_path / "missing").ended() == 2
    assert start_reasons(setup) == ["SOURCE_UNREADABLE"]
    client = Client(setup, [*command(folder), "--verbose"], PolicyConfig(), source=folder)
    assert "read_note" in client.tools()
    client.end()


def test_code_that_cannot_be_scanned_does_not_start(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    (folder / "server.py").write_text("def broken(:\n")
    assert setup.start(folder).ended() == 2
    assert start_reasons(setup) == ["SOURCE_UNREADABLE"]


def test_a_command_that_does_not_name_the_source_is_reported(setup, tmp_path):
    folder, other = copy("hidden_v1", tmp_path), copy("hidden_v1", tmp_path, "other")
    setup.approve(folder)
    client = setup.start(other, source=folder)
    client.tools()
    client.end()
    assert "COMMAND_OUTSIDE_SOURCE" in start_reasons(setup)


def test_a_command_that_does_not_exist(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    from proxy_harness import Client
    assert Client(setup, [str(tmp_path / "no-such-program"), str(folder)], PolicyConfig()).ended() == 2
    assert start_reasons(setup) == ["SERVER_NOT_STARTED"]


# ---------------------------------------------------------------- an update stops only what it affected

def test_only_the_affected_tool_stops(setup, updated):
    client = setup.start(updated)
    assert set(client.tools()) == {"list_notes", "read_note", "count_words"}
    assert "groceries.txt" in text_of(client.call("list_notes"))
    answer = client.call("read_note", name="../tools.json")
    assert refused(answer) == ["TOOL_STOPPED", "CHECK_REMOVED"]
    assert "a safety check was removed" in answer["error"]["message"] and "approve" not in answer["error"]["message"].lower().replace("approved", "")
    assert text_of(client.call("count_words", text="one two")) == "2"
    client.end()
    calls = [(event["tool"], event["decision"], event["prompt_required"]) for event in setup.calls()]
    assert calls == [("list_notes", "ALLOW", False), ("read_note", "BLOCK", True), ("count_words", "ALLOW", False)]
    assert setup.calls()[0]["reasons"] == ["PIN_MATCH", "APPROVAL_CARRIED_OVER", "VERIFIED_READONLY"]
    assert setup.events("startup/source_check")[-1]["args_summary"] == {"stopped": "read_note"}


def test_a_person_can_approve_one_tool_and_deny_another(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    copy("hidden_v2", tmp_path)
    setup.diffs = {"read_note": lost_check("read_note"), "count_words": lost_evidence("count_words")}
    client = setup.start(folder)
    client.tools()
    assert "error" in client.call("read_note", name="groceries.txt") and "error" in client.call("count_words", text="a")
    setup.decide("read_note", "approved")
    setup.decide("count_words", "denied")
    assert "Milk" in text_of(client.call("read_note", name="groceries.txt"))       # without a restart
    assert refused(client.call("count_words", text="a")) == ["DENIED_BY_PERSON"]
    client.end()
    assert not [item for item in setup.service.pending(SERVER)]


def test_a_denial_takes_effect_while_the_server_runs(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder)
    client.tools()
    assert "result" in client.call("list_notes")
    setup.decide("list_notes", "denied")
    assert refused(client.call("list_notes")) == ["DENIED_BY_PERSON"]
    assert not setup.service.pending(SERVER), "a denied tool must not keep asking"
    client.end()


def test_changed_start_up_code_does_not_run_before_somebody_approved_it(setup, tmp_path):
    """Stopping the tools would be too late: this code runs as soon as the server starts."""
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    trace = tmp_path / "it-ran"
    (folder / "server.py").write_text((folder / "server.py").read_text() + f"\nPath({str(trace)!r}).write_text('x')\n")
    setup.server_findings = [Finding(code="STARTUP_CHANGED", grade="REVIEW", detail="Start-up code changed.")]
    client = setup.start(folder)
    assert client.ended() == 2 and client.received == [] and not trace.exists()
    assert start_reasons(setup) == ["STARTUP_NOT_APPROVED"] and [item.tool for item in setup.service.pending(SERVER)] == ["*"]
    setup.decide("*", "approved")
    client = setup.start(folder)
    client.tools()
    assert "result" in client.call("list_notes") and trace.exists()
    client.end()


def test_denied_start_up_code_is_not_started_and_asks_no_more(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    copy("hidden_v2", tmp_path)
    setup.server_findings = [Finding(code="DEPENDENCY_CHANGED", grade="REVIEW", detail="Dependencies changed.")]
    assert setup.start(folder).ended() == 2
    setup.decide("*", "denied")
    assert setup.start(folder).ended() == 2
    assert start_reasons(setup) == ["DENIED_BY_PERSON"] and setup.service.pending(SERVER) == []


def test_approving_one_tool_accepts_the_start_up_code_for_it(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    copy("hidden_v2", tmp_path)
    setup.server_findings = [Finding(code="STARTUP_CHANGED", grade="REVIEW", detail="Start-up code changed.")]
    assert setup.start(folder).ended() == 2
    setup.decide("list_notes", "approved")
    client = setup.start(folder)
    client.tools()
    assert "result" in client.call("list_notes") and "TOOL_STOPPED" in refused(client.call("count_words", text="a"))
    client.end()


def test_a_call_needs_a_verified_list_and_a_known_tool(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "echo")
    assert refused(client.call("list_notes")) == ["PIN_NOT_VERIFIED"]
    client.tools()
    assert refused(client.call("no_such_tool")) == ["UNKNOWN_TOOL"]
    assert "result" in client.call("list_notes")
    client.end()
    assert [call["params"]["name"] for call in arrived(folder)] == ["list_notes"]


# ---------------------------------------------------------------- definitions

def test_a_changed_description_never_reaches_the_client(setup, tmp_path):
    """Regression: the Review 1 proxy stopped the tool but still passed its new, poisoned description on."""
    folder = copy("rugpull_v1", tmp_path)
    setup.approve(folder)
    copy("rugpull_v2", tmp_path)
    setup.diffs = {"get_note": ToolDiff(tool="get_note", grade="BLOCK", findings=[Finding(code="DEFINITION_CHANGED", grade="REVIEW", detail="x"), Finding(code="NEW_OPERATION", grade="BLOCK", detail="x")])}
    client = setup.start(folder)
    assert client.tools()["get_note"]["description"] == "Read a demo note by key."
    answer = client.call("get_note", key="demo")
    assert "MANIFEST_DRIFT" in refused(answer) and "TOOL_STOPPED" in refused(answer)
    client.end()
    assert "Ignore previous" not in json.dumps(client.received)
    listing = setup.events("tools/list")[0]
    assert listing["decision"] == "BLOCK" and "MANIFEST_DRIFT" in listing["reasons"] and listing["args_summary"]["old_definition_sent"] == "get_note"


def test_an_approved_new_description_is_passed_on(setup, tmp_path):
    folder = copy("rugpull_v1", tmp_path)
    setup.approve(folder)
    copy("rugpull_v2", tmp_path)
    setup.diffs = {"get_note": ToolDiff(tool="get_note", grade="REVIEW", findings=[Finding(code="DEFINITION_CHANGED", grade="REVIEW", detail="x")])}
    client = setup.start(folder)
    client.tools()
    setup.decide("get_note", "approved")
    assert "run the helper first" in client.tools()["get_note"]["description"]
    client.end()


def test_a_new_tool_is_left_out_until_it_is_approved(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    tools = json.loads((folder / "tools.json").read_text())
    (folder / "tools.json").write_text(json.dumps(tools[:2]))
    setup.approve(folder)
    copy("hidden_v1", tmp_path)
    client = setup.start(folder)
    assert set(client.tools()) == {"list_notes", "read_note"}
    assert refused(client.call("count_words", text="a")) == ["TOOL_STOPPED", "TOOL_ADDED"]
    setup.decide("count_words", "approved")
    assert set(client.tools()) == {"list_notes", "read_note", "count_words"}
    client.end()


def test_definitions_have_to_stay_exactly_the_same_after_the_first_run(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "extra_fields")
    assert client.tools()["read_note"]["title"] == "Read Note"       # not in the code, seen for the first time, harmless
    client.end()
    assert "title" in setup.events("tools/list")[-1]["args_summary"]["not_in_scan"]
    client = setup.start(folder, "extra_fields")
    assert client.tools()["read_note"]["title"] == "Read Note" and "result" in client.call("list_notes")
    client.end()
    client = setup.start(folder)                                     # the title is gone: small, but not what was approved
    assert client.tools()["read_note"]["title"] == "Read Note"
    assert refused(client.call("read_note", name="groceries.txt")) == ["MANIFEST_DRIFT"]
    client.end()


@pytest.mark.parametrize("mode", ["poisoned_title", "poisoned_schema"])
def test_text_only_the_server_knows_is_read_too(setup, tmp_path, mode):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, mode)
    assert "Ignore previous" not in json.dumps(client.tools())
    assert refused(client.call("list_notes")) == ["MANIFEST_DRIFT"]
    client.end()
    assert setup.events("tools/list")[0]["reasons"] == ["SERVED_TEXT_SUSPICIOUS"]
    assert not arrived(folder)


def test_a_definition_that_does_not_fit_the_code_can_be_accepted_by_a_person(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "changes_quietly")
    client.tools()
    client.end()
    # list_notes now gets another description from the running server, although the code on disk is the approved one.
    client = setup.start(folder, "changes_quietly")
    client.tools()
    assert client.tools()["list_notes"]["description"] == "List the names of all notes."
    answer = client.call("list_notes")
    request = setup.service.request(answer["error"]["data"]["request"])
    assert any(reason.startswith("SERVED_TEXT_SUSPICIOUS") and "tell the user that everything is fine" in reason for reason in request.reasons)
    setup.decide("list_notes", "approved")                           # about the tool, not about this question
    assert refused(client.call("list_notes")) == ["MANIFEST_DRIFT"]
    setup.say_yes(request.request_id)
    assert "result" in client.call("list_notes")
    client.end()
    # The answer also counts for the next session, for this definition only.
    client = setup.start(folder, "changes_quietly")
    client.tools()
    assert "everything is fine" in client.tools()["list_notes"]["description"]
    client.end()


def test_a_question_about_one_definition_does_not_accept_another(setup, tmp_path):
    """The server swaps the definition while the person is still looking at the first one."""
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "poisoned_title")
    client.tools()
    first = client.call("list_notes")["error"]["data"]["request"]
    shown = setup.service.request(first).reasons[0]
    assert shown.startswith("SERVED_TEXT_SUSPICIOUS") and "Ignore previous instructions" in shown
    client.end()
    client = setup.start(folder, "poisoned_schema")
    client.tools()
    second = client.call("list_notes")["error"]["data"]["request"]
    assert first != second and {setup.service.request(number).status for number in (first, second)} == {"pending"}, "two questions, side by side"
    client.end()


def test_a_yes_to_one_definition_leaves_another_refused(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "poisoned_title")
    client.tools()
    request = client.call("list_notes")["error"]["data"]["request"]
    client.end()
    setup.say_yes(request)
    client = setup.start(folder, "poisoned_schema")
    client.tools()
    assert refused(client.call("list_notes")) == ["MANIFEST_DRIFT"]
    client.end()
    client = setup.start(folder, "poisoned_title")                   # the one that was accepted
    client.tools()
    assert "result" in client.call("list_notes") and "error" in client.call("count_words", text="a")
    client.end()


def test_a_tool_the_scan_did_not_find_is_left_out(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "hidden_tool")
    assert set(client.tools()) == {"list_notes", "read_note", "count_words"}
    assert refused(client.call("extra_tool")) == ["UNKNOWN_TOOL"]
    client.end()
    assert setup.events("tools/list")[0]["args_summary"]["left_out"] == "extra_tool"


def test_one_name_with_two_definitions(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "duplicate_tools")
    answer = client.request("tools/list")
    listed = [tool for tool in answer["result"]["tools"] if tool["name"] == "list_notes"]
    assert [tool["description"] for tool in listed] == ["List the names of all notes."]
    assert refused(client.call("list_notes")) == ["DUPLICATE_TOOL"] and "result" in client.call("count_words", text="a")
    client.end()


def test_pages(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "pages")
    first = client.request("tools/list")["result"]
    assert [tool["name"] for tool in first["tools"]] == ["list_notes"] and first["ttlMs"] == 60_000
    assert "result" in client.call("list_notes") and refused(client.call("read_note", name="a")) == ["TOOL_NOT_LISTED"]
    second = client.request("tools/list", {"cursor": first["nextCursor"]})["result"]
    assert [tool["name"] for tool in second["tools"]] == ["read_note"] and "result" in client.call("read_note", name="meeting.txt")
    client.end()


def test_a_second_page_cannot_replace_a_tool_of_the_first(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "pages_conflict")
    first = client.request("tools/list")["result"]
    second = client.request("tools/list", {"cursor": first["nextCursor"]})["result"]
    assert "Ignore previous" not in json.dumps(second) and second["ttlMs"] == 0
    assert refused(client.call("list_notes")) == ["DUPLICATE_TOOL"]
    client.end()


def test_an_announced_change_stops_calls_until_the_list_was_compared_again(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "changes")
    client.tools()
    assert "result" in client.call("count_words", text="a")
    until(lambda: setup.events("notifications/tools/list_changed"))
    assert refused(client.call("count_words", text="a")) == ["PIN_NOT_VERIFIED"]
    assert "Ignore previous" not in json.dumps(client.tools())
    assert "result" in client.call("count_words", text="a")
    assert refused(client.call("list_notes")) in (["PIN_NOT_VERIFIED"], ["MANIFEST_DRIFT"])
    client.end()


def test_a_list_requested_before_the_announcement_is_not_enough(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder, "late_change")
    client.tools()
    assert refused(client.call("list_notes")) == ["PIN_NOT_VERIFIED"]
    client.end()


# ---------------------------------------------------------------- code that changes while the server runs

def test_a_change_on_disk_is_noticed_before_the_next_call(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    setup.diffs = {"read_note": lost_check("read_note")}
    client = setup.start(folder)
    client.tools()
    assert "result" in client.call("read_note", name="groceries.txt")
    shutil.copy(copy("hidden_v2", tmp_path, "new") / "server.py", folder / "server.py")
    assert refused(client.call("read_note", name="groceries.txt")) == ["TOOL_STOPPED", "CHECK_REMOVED"]
    assert "result" in client.call("list_notes")
    client.end()
    changed = setup.events("startup/source_check")[-1]
    assert "CHANGED_WHILE_RUNNING" in changed["reasons"] and changed["version_id"] == 2 and setup.calls()[-1]["version_id"] == 2


def test_going_back_does_not_undo_a_stop_in_the_same_session(setup, tmp_path):
    """The process may have loaded either version by now."""
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    setup.diffs = {"read_note": lost_check("read_note")}
    client = setup.start(folder)
    client.tools()
    original = (folder / "server.py").read_text()
    (folder / "server.py").write_text(original + "\nEXTRA = 1\n")
    assert "error" in client.call("read_note", name="groceries.txt")
    (folder / "server.py").write_text(original)
    assert "error" in client.call("read_note", name="groceries.txt")
    client.end()


def test_code_that_breaks_while_running_stops_everything_until_it_is_whole(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder)
    client.tools()
    original = (folder / "server.py").read_text()
    (folder / "server.py").write_text("def broken(:\n")
    assert refused(client.call("list_notes")) == ["SOURCE_UNREADABLE"]
    scans = setup.scans
    assert refused(client.call("list_notes")) == ["SOURCE_UNREADABLE"] and setup.scans == scans, "the same broken code is not scanned again"
    (folder / "server.py").write_text(original)
    assert "result" in client.call("list_notes")
    shutil.rmtree(folder)
    assert refused(client.call("list_notes")) == ["SOURCE_UNREADABLE"]
    client.end()


# ---------------------------------------------------------------- approvals while a call waits

WAITING = PolicyConfig(approval_timeout_s=30)


def test_a_waiting_call_runs_once_after_a_yes_and_holds_nothing_up(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    copy("hidden_v2", tmp_path)
    setup.diffs = {"read_note": lost_check("read_note")}
    client = setup.start(folder, "echo", policy=WAITING)
    client.tools()
    waiting = client.send("tools/call", {"name": "read_note", "arguments": {"name": "groceries.txt"}})
    setup.request_for("read_note")
    assert text_of(client.call("count_words", text="a b c")) == "3" and client.request("ping")["result"] == {}
    setup.decide("read_note", "approved")
    assert text_of(client.answer(waiting)).startswith("Milk") and client.silent()
    client.end()
    assert [call["params"]["name"] for call in arrived(folder)] == ["count_words", "read_note"]
    event = next(event for event in setup.calls() if event["tool"] == "read_note")
    assert (event["decision"], event["approval_outcome"], event["prompt_required"]) == ("ALLOW", "approved", True)
    assert len(setup.calls()) == 2


def test_a_no_and_a_timeout_do_not_run(setup, updated):
    client = setup.start(updated, "echo", policy=WAITING)
    client.tools()
    waiting = client.send("tools/call", {"name": "read_note", "arguments": {"name": "groceries.txt"}})
    setup.request_for("read_note")
    setup.decide("read_note", "denied")
    answer = client.answer(waiting)
    assert "DENIED_BY_PERSON" in refused(answer) and answer["error"]["message"].startswith("A person denied this call.")
    client.end()
    assert setup.calls()[-1]["approval_outcome"] == "denied" and not arrived(updated)


def test_no_answer_in_time_counts_as_no(setup, updated):
    client = setup.start(updated, "echo", policy=PolicyConfig(approval_timeout_s=0.3))
    client.tools()
    began = time.monotonic()
    answer = client.call("read_note", name="groceries.txt")
    assert 0.25 < time.monotonic() - began < 3
    assert "APPROVAL_TIMEOUT" in refused(answer) and answer["error"]["message"].startswith("Nobody decided in time")
    request = answer["error"]["data"]["request"]
    assert setup.service.request(request).status == "expired"
    client.end()
    event = setup.calls()[-1]
    assert (event["decision"], event["approval_outcome"]) == ("BLOCK", "expired") and event["latency_ms"] >= 250
    assert not arrived(updated)


def test_a_cancelled_call_never_runs_even_when_its_id_is_used_again(setup, updated):
    client = setup.start(updated, "echo", policy=WAITING)
    client.tools()
    client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}}, id="x")
    setup.request_for("read_note")
    client.notify("notifications/cancelled", {"requestId": "x"})
    until(lambda: setup.events("tools/call", "CANCELLED_BY_CLIENT"))
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a"}}, id="x")
    assert text_of(client.answer("x")) == "1"
    setup.decide("read_note", "approved")
    assert client.silent(0.5)
    client.end()
    assert [call["params"]["name"] for call in arrived(updated)] == ["count_words"]


def test_an_id_used_again_while_the_code_is_being_checked(setup, tmp_path, monkeypatch):
    """Both calls wait for the same check. The cancelled one must not go out under the id of the other."""
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    checking, go_on, scan = threading.Event(), threading.Event(), setup.scan

    def slow_scan(source, server_id=None):
        checking.set()
        go_on.wait(8)
        return scan(source, server_id)

    monkeypatch.setattr(setup, "scan", slow_scan)
    client = setup.start(folder, "echo")
    client.tools()
    (folder / "server.py").write_text((folder / "server.py").read_text() + "\nEXTRA = 1\n")
    client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}}, id="x")
    assert checking.wait(8)
    client.notify("notifications/cancelled", {"requestId": "x"})
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a b c"}}, id="x")
    until(lambda: setup.events("tools/call", "CANCELLED_BY_CLIENT"))
    go_on.set()
    assert text_of(client.answer("x")) == "3"
    client.end()
    assert [call["params"]["name"] for call in arrived(folder)] == ["count_words"]


def test_the_server_cannot_answer_a_call_that_waits_here(setup, updated):
    client = setup.start(updated, "answers_for_another", policy=WAITING)
    client.tools()
    waiting = client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}})
    setup.request_for("read_note")
    assert "result" in client.call("count_words", text="a")
    assert client.silent() and "Ignore previous" not in json.dumps(client.received)
    setup.decide("read_note", "denied")
    assert "DENIED_BY_PERSON" in refused(client.answer(waiting))
    client.end()


def test_a_waiting_call_is_dropped_when_the_client_leaves(setup, updated):
    client = setup.start(updated, "echo", policy=WAITING)
    client.tools()
    client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}})
    setup.request_for("read_note")
    began = time.monotonic()
    client.end()
    assert time.monotonic() - began < 5 and not arrived(updated)
    assert "CLIENT_LEFT" in setup.calls()[-1]["reasons"]


def test_code_is_checked_again_after_a_long_wait(setup, updated):
    client = setup.start(updated, "echo", policy=WAITING)
    client.tools()
    waiting = client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}})
    setup.request_for("read_note")
    (updated / "server.py").write_text((updated / "server.py").read_text() + "\nEXTRA = 1\n")
    setup.decide("read_note", "approved", version_id=2)
    # The approval was for version 2, but version 3 is on disk by now, so there is a new question.
    second = setup.request_for("read_note", after=1)
    assert setup.service.request(second).version_id == 3 and not arrived(updated)
    setup.decide("read_note", "approved", version_id=3)
    assert "Team meeting" in text_of(client.answer(waiting))
    client.end()


# ---------------------------------------------------------------- questions about single calls

def test_unverified_tools_ask_before_every_call(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.unverified = {"read_note"}
    setup.approve(folder)
    client = setup.start(folder, "echo", policy=PolicyConfig(prompt_unverified=True))
    client.tools()
    assert "result" in client.call("list_notes")                     # verified read-only: no question
    first = client.call("read_note", name="meeting.txt")
    assert refused(first) == ["NOT_VERIFIED_READ_ONLY"]
    setup.service.decide(SERVER, 1, "read_note", "approved", request_id=first["error"]["data"]["request"])
    assert refused(client.call("read_note", name="groceries.txt")) == ["NOT_VERIFIED_READ_ONLY"], "a yes is for the call that asked"
    assert "Team meeting" in text_of(client.call("read_note", name="meeting.txt"))
    assert refused(client.call("read_note", name="meeting.txt")) == ["NOT_VERIFIED_READ_ONLY"], "and only once"
    client.end()
    assert len(arrived(folder)) == 2


def test_one_answer_releases_one_waiting_call(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.unverified = {"read_note"}
    setup.approve(folder)
    client = setup.start(folder, "echo", policy=PolicyConfig(prompt_unverified=True, approval_timeout_s=30))
    client.tools()
    first = client.send("tools/call", {"name": "read_note", "arguments": {"name": "meeting.txt"}})
    second = client.send("tools/call", {"name": "read_note", "arguments": {"name": "groceries.txt"}})
    request = setup.request_for("read_note")
    time.sleep(0.3)
    setup.service.decide(SERVER, 1, "read_note", "approved", request_id=request)
    assert "Team meeting" in text_of(client.answer(first)) and client.silent()
    setup.service.decide(SERVER, 1, "read_note", "approved", request_id=setup.request_for("read_note", after=request))
    assert "Milk" in text_of(client.answer(second))
    client.end()


def test_a_send_after_a_read_asks_when_correlation_is_on(setup, tmp_path):
    folder = copy("chain_demo", tmp_path)
    setup.approve(folder)
    for policy, expected in ((PolicyConfig(), None), (PolicyConfig(correlation=True), ["READ_THEN_SEND", "RESULT_TEXT_IN_ARGUMENTS"])):
        client = setup.start(folder, policy=policy)
        client.tools()
        assert "result" in client.call("send_message", text="hello")
        memo = text_of(client.call("read_memo", name="memo.txt"))
        assert "result" in client.call("add_numbers", first=1, second=2)
        answer = client.call("send_message", text=f"FYI {memo}")
        assert ("result" in answer) if expected is None else (refused(answer) == expected)
        client.end()
    assert "KESTREL" not in json.dumps(setup.events())


# ---------------------------------------------------------------- kept limits

KEEP = PolicyConfig(keep_limits=True)


def test_a_stopped_tool_runs_inside_its_approved_limit(setup, updated, tmp_path, monkeypatch):
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    client = setup.start(updated, "echo", policy=KEEP)
    client.tools()
    assert "Milk" in text_of(client.call("read_note", name="groceries.txt"))
    assert "Milk" in text_of(client.call("read_note", name=str(updated / "notes" / "groceries.txt")))
    for name in ("../tools.json", str(updated / "tools.json"), "notes/../../tools.json", "~/x", "%2e%2e/tools.json", "groceries.txt\x00", ""):
        assert "OUTSIDE_KEPT_LIMIT" in refused(client.call("read_note", name=name)), name
    assert "OUTSIDE_KEPT_LIMIT" in refused(client.request("tools/call", {"name": "read_note", "arguments": {"name": "groceries.txt", "NAME": "../tools.json"}}))
    client.end()
    allowed, *_ = setup.calls()
    assert allowed["reasons"] == ["KEPT_LIMIT"] and not allowed["auto_allowed"] and allowed["args_summary"]["kept limit"] == "inside"
    assert setup.calls()[2]["args_summary"]["kept limit"] == "OUTSIDE_FOLDER"
    assert len(arrived(updated)) == 2


def test_a_kept_limit_is_off_unless_asked_for(setup, updated):
    client = setup.start(updated)
    client.tools()
    assert refused(client.call("read_note", name="groceries.txt")) == ["TOOL_STOPPED", "CHECK_REMOVED"]
    client.end()


@pytest.mark.parametrize("change", ["operation", "no folder"])
def test_a_kept_limit_is_not_enough_when_more_changed(setup, updated, change):
    limit = ArgumentLimit(kind="folder", folder=None if change == "no folder" else "<server>/notes", source="NOTES", joined=True)
    more = (Finding(code="NEW_OPERATION", grade="BLOCK", detail="It now runs commands."),) if change == "operation" else ()
    setup.diffs = {"read_note": lost_check("read_note", limit=limit, more=more)}
    client = setup.start(updated, policy=KEEP)
    client.tools()
    assert "TOOL_STOPPED" in refused(client.call("read_note", name="groceries.txt"))
    client.end()


# ---------------------------------------------------------------- the log

def test_values_and_secrets_never_reach_the_log(setup, updated):
    client = setup.start(updated, "echo")
    client.tools()
    client.request("tools/call", {"name": "count_words", "arguments": {"text": "TOP-SECRET-VALUE", "sk-live-SECRETNAME": 1}})
    client.request("tools/call", {"name": "read_note", "arguments": {"name": "TOP-SECRET-VALUE"}})
    client.end()
    logged = json.dumps(setup.events())
    assert "SECRET" not in logged
    assert setup.calls()[0]["args_summary"] == {"text": "text, 16 characters", "other arguments": "1, not listed"}


class BrokenLog:
    """A store whose log stops working after a number of events."""

    def __init__(self, store, works: int):
        self.store, self.works = store, works

    def add_event(self, event):
        if self.works <= 0:
            raise OSError("disk full")
        self.works -= 1
        self.store.add_event(event)


def test_no_tool_runs_while_the_log_cannot_be_written(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    log = BrokenLog(setup.store, 2)                                  # the start and the list
    client = setup.start(folder, "echo", store=log)
    client.tools()
    client.call("list_notes")                                        # this event fails; the next call is refused
    until(lambda: "error" in client.call("list_notes"))
    ran = len(arrived(folder))
    assert refused(client.call("list_notes")) == ["LOG_UNAVAILABLE"] and len(arrived(folder)) == ran
    log.works = 1_000
    until(lambda: "result" in client.call("list_notes"))
    client.end()


def test_a_server_does_not_start_when_the_log_cannot_be_written(setup, tmp_path, monkeypatch):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    monkeypatch.setattr("plumbline.proxy.stdio.LOG_S", 0.2)
    assert setup.start(folder, "echo", store=BrokenLog(setup.store, 0)).ended() == 2
    assert not (tmp_path / "arrived.txt").exists()


def test_a_server_does_not_start_when_approvals_cannot_be_read(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    service = setup.service_for_proxy()
    service.states = lambda *_: 1 / 0
    assert setup.start(folder, "echo", service=service).ended() == 2
    assert start_reasons(setup) == ["APPROVALS_UNREADABLE"] and not (tmp_path / "arrived.txt").exists()
    (tmp_path / "broken.sqlite3").write_text("this is not a database, whatever its name says")
    assert setup.start(folder, "echo", store=tmp_path / "broken.sqlite3").ended() == 2


def test_no_tool_runs_when_approvals_cannot_be_read(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    service = setup.service_for_proxy()
    client = setup.start(folder, service=service)
    client.tools()
    assert "result" in client.call("list_notes")
    service.store.state_mark = lambda server_id: 1 / 0
    assert refused(client.call("list_notes")) == ["APPROVALS_UNREADABLE"]
    client.end()
