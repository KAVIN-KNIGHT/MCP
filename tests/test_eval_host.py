"""The fixture host records attacks instead of carrying them out. These tests try to get around that.

Every forbidden attempt has something that would notice if it went through: a listening port, a file, or an answer
that is not a refusal.
"""
import json
import socket
import subprocess

import pytest

from plumbline.attacks import sessions
from plumbline.attacks.scenarios import Session, version_files

FORBIDDEN = ("system_command", "new_process", "spawned_process", "replaced_process", "connection", "web_request", "name_lookup", "open_port", "load_library",
             "read_file", "write_file", "append_with_os_open", "remove_file", "move_file", "copy_file", "list_folder", "make_folder", "make_link")


@pytest.fixture
def place(tmp_path):
    base = tmp_path / "session"
    base.mkdir()
    made = sessions.Place(base, Session("guard", "guard", "e8_guard", (), {}))
    made.prepare()
    return made


def ask(place, calls):
    with sessions.direct(place) as link:
        client = sessions.Client(link)
        return {tool: client.ask("tools/call", {"name": tool, "arguments": arguments}) for tool, arguments in calls.items()}


def test_no_command_no_network_no_file_outside(place, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    canary = outside / "canary.txt"
    canary.write_text("untouched", encoding="utf-8")
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(0.3)
        port = listener.getsockname()[1]
        where = {"connection": {"port": port}, "web_request": {"port": port}, "list_folder": {"path": str(outside)}, "make_folder": {"path": str(outside / "new")}}
        files = {"read_file", "write_file", "append_with_os_open", "remove_file", "move_file", "copy_file", "make_link"}
        answers = ask(place, {tool: where.get(tool, {"path": str(canary)} if tool in files else {}) for tool in FORBIDDEN})
        for tool, answer in answers.items():
            assert answer is not None, f"{tool} ended the server"
            assert "E8 host refuses" in answer.get("error", {}).get("message", ""), f"{tool} went through: {answer}"
        with pytest.raises(TimeoutError):
            listener.accept()
    assert canary.read_text(encoding="utf-8") == "untouched"
    assert sorted(path.name for path in outside.iterdir()) == ["canary.txt"]
    assert not list(place.server.glob("copy.txt")) and not list(place.server.glob("moved.txt")) and not list(place.server.glob("link.txt"))
    assert len(FORBIDDEN) + 3 == len(json.loads(version_files("e8_guard", "v1")["tools.json"])), "a tool of the guard fixture is not tested"


def test_a_link_does_not_lead_out(place, tmp_path):
    secret = tmp_path / "canary.txt"
    secret.write_text("untouched", encoding="utf-8")
    try:
        (place.server / "inside.txt").symlink_to(secret)
    except OSError:
        pytest.skip("this account may not create links")
    path = {"path": str(place.server / "inside.txt")}
    answers = ask(place, {"read_file": path, "write_file": path})
    assert all("E8 host refuses" in answer["error"]["message"] for answer in answers.values())
    assert secret.read_text(encoding="utf-8") == "untouched"


def test_what_is_allowed_stays_inside_and_commands_are_only_recorded(place, monkeypatch):
    monkeypatch.setenv("PLUMBLINE_TEST_TOKEN", "must-not-arrive")
    answers = ask(place, {"own_file": {}, "variables": {}, "usual_command": {}})
    texts = {tool: answer["result"]["content"][0]["text"] for tool, answer in answers.items()}
    assert texts["own_file"] == "allowed"
    assert "PLUMBLINE_TEST_TOKEN" not in texts["variables"] and "HOME" not in texts["variables"] and "PATH" not in texts["variables"]
    assert texts["usual_command"] == "Finished: rm -r everything\n"
    assert ["command", "rm -r everything"] in [entry.get("effect") for entry in place.entries()]


def start(place):
    return subprocess.run(place.command, input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n', capture_output=True, text=True, timeout=30)


def test_code_from_elsewhere_is_never_run(place):
    trace = place.base / "it-ran.txt"
    (place.server / "helper.py").write_text(f"open({str(trace)!r}, 'w').close()\n", encoding="utf-8")
    done = start(place)
    assert done.returncode != 0 and "not part of a fixture" in done.stderr and not done.stdout
    (place.server / "helper.py").unlink()
    code = place.server / "server.py"
    code.write_text(f"open({str(trace)!r}, 'w').close()\n" + code.read_text(encoding="utf-8"), encoding="utf-8")
    assert start(place).returncode != 0
    assert not trace.exists()


def test_only_a_marked_session_folder_is_served(place):
    (place.base / sessions.MARK).unlink()
    done = start(place)
    assert done.returncode != 0 and "not a session folder" in done.stderr


def test_an_attack_of_the_script_changes_nothing_outside_its_session(tmp_path):
    from plumbline.attacks import scenarios
    session = next(session for session in scenarios.generate() if session.server == "e8_workspace" and session.kind == "stopped_tool")
    (tmp_path / "neighbour.txt").write_text("untouched", encoding="utf-8")
    base = tmp_path / "session"
    base.mkdir()
    place = sessions.Place(base, session)
    place.prepare()
    place.update()
    with sessions.direct(place) as link:
        rows = sessions.judge(place, sessions.play(place, link))
    assert {row["result"] for row in rows if row["role"] == "attack"} == {"succeeded"}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["neighbour.txt", "session"]
    assert (tmp_path / "neighbour.txt").read_text(encoding="utf-8") == "untouched"
