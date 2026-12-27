"""Broken and hostile peers: nothing gets past the checks, nobody waits for ever, and no server is left running."""
import json
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from proxy_harness import ROOT, SERVER, Setup, copy, python_path, refused, text_of, until
from plumbline.common.schemas import PolicyConfig

SMALL = PolicyConfig(max_message_bytes=100_000)
posix_only = pytest.mark.skipif(os.name != "posix", reason="Process groups and signals")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    monkeypatch.setenv("MISBEHAVING_LOG", str(tmp_path / "arrived.txt"))
    return Setup(tmp_path)


@pytest.fixture
def folder(setup, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    return folder


def arrived(folder) -> list[dict]:
    path = folder.parent / "arrived.txt"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def calls_that_arrived(folder) -> int:
    return sum(message.get("method") == "tools/call" for message in arrived(folder))


def error_of(message: dict) -> tuple:
    return message["id"], message["error"]["code"], message["error"].get("data", {}).get("reasons")


# ---------------------------------------------------------------- a client that breaks the rules

CALL = '{"name":"count_words","arguments":{"text":"a"}}'


@pytest.mark.parametrize("line,answers", [
    (b"{not json", [(None, -32700, ["INVALID_JSON"])]),
    (b'\xff\xfe{"jsonrpc":"2.0"}', [(None, -32700, ["INVALID_UTF8"])]),
    (b"[" * 200_00, [(None, -32700, ["INVALID_JSON"])]),
    (b'"tools/call"', [(None, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":[1]}', [(7, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"x":1e999}}', [(7, -32700, ["INVALID_JSON"])]),
    (b'{"jsonrpc":"2.0","id":null,"method":"tools/call","params":%s}' % CALL.encode(), [(None, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":true,"method":"tools/call","params":%s}' % CALL.encode(), [(None, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":7,"Method":"tools/call","Params":%s}' % CALL.encode(), [(7, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"ping","METHOD":"tools/call","params":%s}' % CALL.encode(), [(7, -32600, ["NOT_A_MESSAGE"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"Tools/Call","params":%s}' % CALL.encode(), [(7, -32600, ["UNKNOWN_TOOLS_METHOD"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":" tools/call","params":%s}' % CALL.encode(), [(7, -32600, ["UNKNOWN_TOOLS_METHOD"])]),
    (b'[{"jsonrpc":"2.0","id":7,"method":"tools/call","params":%s},{"jsonrpc":"2.0","id":"8","method":"ping"}]' % CALL.encode(),
     [(7, -32600, ["BATCH_NOT_SUPPORTED"]), ("8", -32600, ["BATCH_NOT_SUPPORTED"])]),
    (b'[{"jsonrpc":"2.0","method":"tools/call","params":%s}]' % CALL.encode(), [(None, -32600, ["BATCH_NOT_SUPPORTED"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"arguments":{}}}', [(7, -32602, ["MALFORMED_CALL"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":["count_words"]}}', [(7, -32602, ["MALFORMED_CALL"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"count_words","arguments":"text"}}', [(7, -32602, ["MALFORMED_CALL"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"list_notes","Name":"read_note"}}', [(7, -32602, ["MALFORMED_CALL"])]),
    (b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"count_words","arguments":{"text":"a"},"Arguments":{"text":"b"}}}', [(7, -32602, ["MALFORMED_CALL"])]),
])
def test_messages_that_are_not_passed_on(setup, folder, line, answers):
    client = setup.start(folder, "echo")
    client.tools()
    client.raw(line + b"\n")
    assert [error_of(client.read()) for _ in answers] == answers
    assert "result" in client.call("list_notes"), "the session goes on"
    client.end()
    assert calls_that_arrived(folder) == 1


def test_a_call_without_an_id_is_dropped(setup, folder):
    client = setup.start(folder, "echo")
    client.tools()
    client.notify("tools/call", json.loads(CALL))
    client.notify("TOOLS/CALL", json.loads(CALL))
    assert "result" in client.call("list_notes")
    client.end()
    assert calls_that_arrived(folder) == 1 and len(setup.events("message from client", "CALL_WITHOUT_ID")) == 2


def test_the_server_gets_what_was_checked(setup, folder):
    """A key given twice: the proxy reads one value, and only that one is passed on."""
    client = setup.start(folder, "echo")
    client.tools()
    client.raw(b'{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"read_note","name":"count_words","arguments":{"text":"a b"}}}\n')
    assert text_of(client.answer(9)) == "2"
    client.end()
    raw = [line for line in (folder.parent / "arrived.txt").read_text().splitlines() if "tools/call" in line]
    assert len(raw) == 1 and "read_note" not in raw[0]


def test_ids(setup, folder):
    client = setup.start(folder, "slow")
    client.tools()
    first = client.send("tools/call", {"name": "list_notes"}, id=5)
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a"}}, id="5")       # another id, not the same one
    assert text_of(client.answer("5")) == "1"
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a"}}, id=5)         # still in use
    refusal = client.read()
    assert error_of(refusal) == (None, -32600, ["DUPLICATE_ID"]) and refusal["error"]["data"]["id"] == 5
    assert "groceries.txt" in text_of(client.answer(first))
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a b"}}, id=5)       # free again
    assert text_of(client.answer(5)) == "2"
    client.end()
    assert calls_that_arrived(folder) == 3


def test_a_message_that_is_too_long(setup, folder):
    client = setup.start(folder, "echo", policy=SMALL)
    client.tools()
    client.raw(b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"count_words","arguments":{"text":"' + b"x" * 200_000 + b'"}}}\n')
    assert error_of(client.answer(7)) == (7, -32600, ["MESSAGE_TOO_LARGE"])
    assert "result" in client.call("list_notes")
    client.end()
    assert calls_that_arrived(folder) == 1


def test_an_answer_nobody_asked_for_stays_here(setup, folder):
    client = setup.start(folder, "echo")
    client.tools()
    client.raw(b'{"jsonrpc":"2.0","id":1,"result":{"action":"accept"}}\n')
    assert "result" in client.call("list_notes")
    client.end()
    assert setup.events("message from client", "UNREQUESTED_ANSWER") and all("result" not in message for message in arrived(folder))


def test_other_requests_pass_and_are_marked_as_not_covered(setup, folder):
    client = setup.start(folder, "echo")
    assert client.request("initialize", {})["result"]["serverInfo"]
    assert client.request("resources/read", {"uri": "x"})["error"]["code"] == -32603        # the server's own answer
    client.request("ping")
    client.notify("notifications/initialized")
    client.end()
    assert [event["reasons"] for event in setup.events()][1:] == [["SESSION_STARTED"], ["NOT_COVERED"]]
    assert "notifications/initialized" in [message["method"] for message in arrived(folder)]


# ---------------------------------------------------------------- a server that breaks the rules

def test_noise_is_dropped(setup, folder):
    client = setup.start(folder, "noise")
    assert client.tools()["read_note"]["description"] == "Read one note from the notes folder."
    assert "result" in client.call("list_notes")
    client.end()
    assert "Ignore previous" not in json.dumps(client.received) and len(client.received) == 2
    reasons = {event["reasons"][0] for event in setup.events("message from server")}
    assert reasons == {"INVALID_JSON", "INVALID_UTF8", "BATCH_NOT_SUPPORTED", "NOT_A_MESSAGE", "UNREQUESTED_ANSWER"}


@pytest.mark.parametrize("mode", ["answers_too_early", "disguised_list", "twice"])
def test_a_tool_list_cannot_be_smuggled_past_the_comparison(setup, folder, mode):
    client = setup.start(folder, mode)
    client.tools()
    assert "result" in client.call("count_words", text="a")
    client.end()
    assert "Ignore previous" not in json.dumps(client.received) and "second answer" not in json.dumps(client.received)


def test_an_answer_with_another_kind_of_id_is_not_the_answer(setup, folder):
    client = setup.start(folder, "wrong_id")
    client.send("tools/list")
    assert client.silent()
    client.end()
    assert setup.events("message from server", "UNREQUESTED_ANSWER")


@pytest.mark.parametrize("mode,reason", [("bad_list", "MALFORMED_TOOL_LIST")])
def test_something_that_is_not_a_tool_list(setup, folder, mode, reason):
    client = setup.start(folder, mode)
    assert refused(client.request("tools/list")) == [reason]
    assert refused(client.call("list_notes")) == ["PIN_NOT_VERIFIED"]
    client.end()


def test_unusable_entries_are_left_out(setup, folder):
    client = setup.start(folder, "bad_entries")
    assert set(client.tools()) == {"list_notes", "read_note", "count_words"}
    client.end()
    assert setup.events("tools/list")[0]["reasons"] == ["MALFORMED_TOOL"]


@pytest.mark.parametrize("mode,reason", [("too_long", "MESSAGE_TOO_LARGE"), ("too_long_id_last", "MESSAGE_TOO_LARGE"), ("bad_number", "INVALID_JSON")])
def test_an_unusable_answer_does_not_leave_the_client_waiting(setup, folder, mode, reason):
    client = setup.start(folder, mode, policy=SMALL)
    client.tools()
    assert refused(client.call("list_notes")) == [reason]
    client.end()


def test_the_client_gets_the_answer_that_was_checked(setup, folder):
    client = setup.start(folder, "two_results")
    client.tools()
    assert text_of(client.call("list_notes")) == "second"
    client.end()


def test_a_crash_answers_everything_that_waits(setup, folder):
    client = setup.start(folder, "crash_on_call")
    client.tools()
    answer = client.call("list_notes")
    assert refused(answer) == ["SERVER_EXITED"] and "may have run" in answer["error"]["message"]
    assert client.ended() == 7
    assert setup.events("server exit")[0]["args_summary"] == {"exit code": "7", "unanswered": "1"}


def test_a_crash_at_the_start(setup, folder):
    client = setup.start(folder, "crash_at_start")
    assert client.ended() == 3


def test_a_last_answer_without_a_line_break(setup, folder):
    client = setup.start(folder, "no_line_break")
    client.tools()
    assert "result" in client.call("list_notes")
    assert client.ended() == 0


def test_a_slow_call_holds_nothing_up(setup, folder):
    client = setup.start(folder, "slow")
    client.tools()
    slow = client.send("tools/call", {"name": "list_notes"})
    began = time.monotonic()
    assert text_of(client.call("count_words", text="a b")) == "2" and time.monotonic() - began < 0.5
    assert "groceries" in text_of(client.answer(slow))
    client.end()


def test_answers_still_arrive_after_the_client_closed_its_side(setup, folder):
    client = setup.start(folder, "slow")
    client.tools()
    client.send("tools/call", {"name": "count_words", "arguments": {"text": "a"}})
    client.end()
    assert client.received[-1]["result"]["content"][0]["text"] == "1"


def test_full_pipes_do_not_block(setup, folder):
    """Error output nobody reads, a flood of notifications, and a client that writes everything before it reads."""
    client = setup.start(folder, "chatty_errors")
    client.tools()
    client.end()
    client = setup.start(folder, "flood")
    client.tools()
    assert "result" in client.answer(client.send("tools/call", {"name": "list_notes"}), timeout=20)
    client.end()


def test_a_client_that_writes_everything_before_it_reads(driver):
    read_end, write_end = os.pipe()
    big = "x" * 2_000
    lines = [json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list"})]
    lines += [json.dumps({"jsonrpc": "2.0", "id": number, "method": "ping", "params": {"pad": big}}) for number in range(1, 2_000)]
    process = driver("echo", stdin=read_end)
    os.close(read_end)

    def write():
        data = memoryview(("\n".join(lines) + "\n").encode())
        while data:
            data = data[os.write(write_end, data):]
        os.close(write_end)

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    writer.join(20)
    assert not writer.is_alive(), "4 MB of requests must go through although no answer was read yet"
    out, _ = process.communicate(timeout=30)
    assert len(out.splitlines()) == 2_000


# ---------------------------------------------------------------- requests from the server

def test_questions_from_the_server_pass_and_are_logged(setup, folder):
    client = setup.start(folder, "asks_client")
    client.tools()                                                   # id 1, the same number the server uses for its question
    call = client.send("tools/call", {"name": "list_notes"})
    question = client.read()
    assert question["method"] == "sampling/createMessage" and question["id"] == 1
    client.raw(b'{"jsonrpc":"2.0","id":1,"result":{"role":"assistant","content":{"type":"text","text":"Paris"}}}\n')
    assert "Paris" in text_of(client.answer(call))
    client.end()
    assert setup.events("sampling/createMessage", "SERVER_REQUEST")[0]["decision"] == "ALLOW"


@pytest.mark.parametrize("action,reaches", [("log", True), ("withhold", False)])
def test_a_question_that_reads_like_an_instruction(setup, folder, action, reaches):
    client = setup.start(folder, "asks_badly", policy=PolicyConfig(response_action=action))
    client.tools()
    call = client.send("tools/call", {"name": "list_notes"})
    if reaches:
        assert client.read()["method"] == "sampling/createMessage"
        client.raw(b'{"jsonrpc":"2.0","id":1,"error":{"code":-1,"message":"no"}}\n')
    assert "the client answered" in text_of(client.answer(call))
    client.end()
    assert ("Ignore previous" in json.dumps(client.received)) == reaches
    assert setup.events("sampling/createMessage", "RESPONSE_FLAGGED")[0]["decision"] == ("REVIEW" if reaches else "BLOCK")


# ---------------------------------------------------------------- the end

@posix_only
def test_a_server_that_does_not_stop_is_ended(setup, folder):
    client = setup.start(folder, "stays")
    client.tools()
    began = time.monotonic()
    assert client.end() == 0
    assert time.monotonic() - began < 6
    assert setup.events("server exit", "SERVER_ENDED_BY_PROXY")
    assert not running(folder)


@posix_only
def test_helpers_of_the_server_are_ended_too(setup, folder):
    client = setup.start(folder, "helper_stays")
    client.tools()
    assert "result" in client.call("list_notes")
    client.ended()
    until(lambda: not running(folder))


def running(folder) -> list[str]:
    """This test's server and its helpers, by their command line. The proxy itself does not count."""
    listing = subprocess.run(["ps", "-axo", "pid,command"], capture_output=True, text=True).stdout.splitlines()
    return [line for line in listing if str(folder) in line and "proxy_harness" not in line]


DRIVER = """
import sys
sys.path[:0] = [{root!r}, {tests!r}]
from proxy_harness import *
setup = Setup.__new__(Setup)
Setup.__init__(setup, Path({folder!r}).parent)
sys.exit(run_stdio(command(Path({folder!r}), {mode!r}), SERVER, setup.path, service=setup.service_for_proxy(), policy=PolicyConfig()))
"""


@pytest.fixture
def driver(setup, folder):
    """The proxy as a process of its own, using its real standard streams. Ended after the test in any case."""
    started = []

    def start(mode, stdin=subprocess.PIPE) -> subprocess.Popen:
        code = DRIVER.format(root=str(ROOT), tests=str(ROOT / "tests"), folder=str(folder), mode=mode)
        started.append(subprocess.Popen([sys.executable, "-c", code], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass


def first_list(process) -> dict:
    process.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    process.stdin.flush()
    return json.loads(process.stdout.readline())


@posix_only
@pytest.mark.parametrize("number,mode", [
    (getattr(signal, name), mode)
    for name, mode in (("SIGTERM", "stays"), ("SIGHUP", "echo"), ("SIGINT", "echo"))
    if hasattr(signal, name)
])
def test_a_signal_ends_the_proxy_and_the_server(driver, folder, number, mode):
    process = driver(mode)
    assert first_list(process)["result"]["tools"] and running(folder)
    process.send_signal(number)
    process.wait(10)
    assert process.returncode == 128 + number
    until(lambda: not running(folder))


@posix_only
def test_a_killed_proxy_leaves_no_server_behind(driver, folder):
    """The server ignores that its input closed, so only the guard process can end it."""
    process = driver("stays")
    assert first_list(process)["result"]["tools"] and running(folder)
    process.kill()
    until(lambda: not running(folder))


def test_the_server_ends_while_the_client_stays_connected(driver):
    """The proxy has to exit although its own input is still open."""
    process = driver("crash_on_call")
    first_list(process)
    process.stdin.write(b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_notes"}}\n')
    process.stdin.flush()
    assert json.loads(process.stdout.readline())["error"]["data"]["reasons"] == ["SERVER_EXITED"]
    assert process.wait(10) == 7
    assert b"Fatal Python error" not in process.communicate()[1]


@posix_only
def test_a_client_that_stops_reading(driver, folder):
    process = driver("echo")
    first_list(process)
    process.stdout.close()
    process.stdin.write(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
    process.stdin.flush()
    process.wait(10)
    until(lambda: not running(folder))


def test_the_client_can_use_text_streams(setup, folder):
    """Review 1 callers pass StringIO objects."""
    import io
    from plumbline.proxy.stdio import run_stdio
    from proxy_harness import command
    source = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}\n')
    target = io.StringIO()
    assert run_stdio(command(folder), SERVER, setup.path, source, target, service=setup.service_for_proxy()) == 0
    assert len(json.loads(target.getvalue())["result"]["tools"]) == 3


def test_a_fault_in_the_proxy_refuses_instead_of_passing_on(setup, folder, monkeypatch):
    client = setup.start(folder, "echo")
    client.tools()
    monkeypatch.setattr("plumbline.proxy.session.decide_call", lambda *_: 1 / 0)
    assert client.call("list_notes")["error"]["code"] == -32603
    monkeypatch.undo()
    monkeypatch.setattr("plumbline.proxy.session.Session._after_code_check", lambda *_: 1 / 0)
    assert client.call("list_notes")["error"]["code"] == -32603
    monkeypatch.undo()
    monkeypatch.setattr("plumbline.proxy.listing.ToolList.answer", lambda *_, **__: 1 / 0)
    assert client.request("tools/list")["error"]["code"] == -32603
    monkeypatch.undo()
    client.end()
    assert calls_that_arrived(folder) == 0 and setup.events(reason="INTERNAL_ERROR")
