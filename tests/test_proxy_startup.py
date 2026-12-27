"""What may be started: only the code that was checked, run the way that was checked, and nothing a person denied."""
import importlib._bootstrap_external as bootstrap
import json
import os
import subprocess
import sys

import pytest

from proxy_harness import ROOT, SERVER, Client, Real, Setup, command, copy, python_path, refused, text_of, until
from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import Launcher, PinRecord, PolicyConfig
from plumbline.proxy import stdio
from plumbline.proxy.command import python_target, what_runs
from plumbline.proxy.source import SourceWatch, mentions

RUNS_ITSELF = f"""

if __name__ == '__main__':
    import pathlib, sys
    sys.path.append({str(ROOT)!r})
    from fixtures.servers import runtime
    runtime.serve(pathlib.Path(__file__).resolve().parent)
"""


@pytest.fixture
def marker(tmp_path):
    return tmp_path / "marker.txt"


def leaves(marker) -> str:
    """Code that shows that it ran."""
    return f"open({str(marker)!r}, 'a').write('ran')\n"


@pytest.fixture
def real(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    return Real(tmp_path)


@pytest.fixture
def folder(real, tmp_path):
    """An approved server that can also be started by its own script."""
    folder = copy("benign_echo", tmp_path)
    (folder / "server.py").write_text((folder / "server.py").read_text() + RUNS_ITSELF)
    real.approve_everything(folder)
    return folder


def run(real, command, source=None) -> tuple[int, list[str], list[str]]:
    """Start, list and call once. Exit code, reasons of the start, and the answer."""
    client = Client(real, command, PolicyConfig(), **({"source": source} if source else {}))
    answer = []
    try:
        client.tools()
        call = client.call("echo", message="hi")
        answer = [text_of(call)] if "result" in call else refused(call)
        code = client.end()
    except (AssertionError, OSError):
        code = client.ended()
    return code, [reason for event in reversed(real.store.list_events(50)) if event["method"] == "startup/source_check" for reason in event["reasons"]], answer


# ---------------------------------------------------------------- which code the command runs

def test_a_script_in_the_folder_is_confirmed(real, folder):
    assert run(real, [sys.executable, str(folder / "server.py"), str(folder)]) == (0, ["SOURCE_MATCH"], ["hi"])
    assert run(real, [sys.executable, "-I", str(folder / "server.py")], source=folder) == (0, ["SOURCE_MATCH"] * 2, ["hi"])


@pytest.mark.parametrize("give_source", [False, True])
def test_a_script_somewhere_else_does_not_start(real, folder, tmp_path, marker, give_source):
    """The folder is only an argument; other code would run."""
    other = tmp_path / "other"
    other.mkdir()
    (other / "server.py").write_text(leaves(marker) + (folder / "server.py").read_text())
    code, reasons, _ = run(real, [sys.executable, str(other / "server.py"), str(folder)], folder if give_source else None)
    assert (code, reasons) == (2, ["COMMAND_OUTSIDE_SOURCE"]) and not marker.exists()


@pytest.mark.parametrize("arguments", [["-c", "print()"], ["-"], [], ["-Bc", "print()"]])
def test_code_from_the_command_or_the_input_does_not_start(real, folder, arguments):
    assert run(real, [sys.executable, *arguments, *([str(folder)] if arguments else [])], folder)[:2] == (2, ["COMMAND_OUTSIDE_SOURCE"])


def test_a_host_that_loads_the_folder_is_reported(real, folder, capfd):
    code, reasons, answer = run(real, command(folder))
    assert (code, reasons, answer) == (0, ["SOURCE_MATCH", "COMMAND_NOT_CONFIRMED"], ["hi"])
    assert "cannot confirm that this command runs the code" in capfd.readouterr().err


@pytest.mark.parametrize("words,place", [
    (["python", "{f}/server.py"], "inside"), (["python3.13", "-u", "-W", "ignore", "-Xdev", "{f}/server.py", "-m", "x"], "inside"), (["python", "{f}"], "inside"),
    (["{f}/start"], "inside"), (["{f}/.venv/bin/start"], "unclear"), (["python", "{f}/.venv/bin/start.py"], "outside"), (["python", "{f}/notes.txt"], "outside"), (["python", "--", "{f}/server.py"], "inside"), (["python", "--check-hash-based-pycs", "always", "{f}/server.py"], "inside"),
    (["python", "/elsewhere/x.py"], "outside"), (["python", "/elsewhere/x.py", "{f}"], "outside"), (["python", "/elsewhere/x.py", "--notes={f}"], "outside"),
    (["python", "/elsewhere/x.py", "/"], "outside"), (["python", "{f}-other/server.py"], "outside"), (["python", "{f}/../x.py"], "outside"),
    (["python", "-m", "json", "{f}"], "unclear"), (["python", "-Im", "server"], "unclear"), (["uv", "run", "{f}/server.py"], "unclear"), (["no-such-program", "{f}"], "unclear"),
])
def test_what_a_command_runs(tmp_path, words, place):
    folder = tmp_path / "server"
    folder.mkdir()
    (folder / ".venv" / "bin").mkdir(parents=True)
    for name in ("server.py", "start", "__main__.py", "notes.txt", ".venv/pyvenv.cfg", ".venv/bin/start", ".venv/bin/start.py"):
        (folder / name).write_text("#!/bin/sh\n")
    given = [word.replace("{f}", str(folder)) for word in words]
    assert what_runs(given, folder).place == place and mentions(given, folder) == (place == "inside")


def test_a_module_is_looked_for_where_python_looks(tmp_path):
    folder = tmp_path / "server"
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "__main__.py").write_text("")
    (folder / "main.py").write_text("")
    for name in ("app", "main"):
        assert what_runs(["python", "-m", name], folder, folder, {}).place == "inside"
        assert what_runs(["python", "-m", name], folder, tmp_path, {}).place == "unclear"
        assert what_runs(["python", "-P", "-m", name], folder, folder, {}).place == "unclear"
        assert what_runs(["python", "-m", name], folder, folder, {"PYTHONSAFEPATH": "1"}).place == "unclear"
    assert what_runs(["python", "-m", "sys"], folder, folder, {}).place == "unclear"


def test_the_name_python_is_not_a_file_in_the_working_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert not mentions(["python", "/elsewhere/x.py"], tmp_path)


def test_options_of_python():
    assert python_target(["-ISmpackage.module", "x"]) == ("module", "package.module", {"I", "S"})
    assert python_target(["-X", "dev", "-Wd", "-E", "a.py", "-I"]) == ("script", "a.py", {"E"})
    assert python_target(["-qc", "code"])[0] == "code" and python_target(["-u"])[0] == python_target([])[0] == "input"


# ---------------------------------------------------------------- files that run although nobody read them

def forged(source: str, original, checked_by_time: bool) -> bytes:
    """A compiled file that Python would take for the one that belongs to `original`."""
    code = compile(source, str(original), "exec")
    if not checked_by_time:
        return bootstrap._code_to_hash_pyc(code, b"\0" * 8, checked=False)
    status = os.stat(original)
    return bootstrap._code_to_timestamp_pyc(code, int(status.st_mtime), status.st_size)


@pytest.mark.parametrize("checked_by_time", [True, False])
def test_a_forged_compiled_file_is_never_used(real, folder, marker, checked_by_time):
    cache = folder / "__pycache__"
    cache.mkdir(exist_ok=True)
    source = folder / "server.py"
    (cache / f"server.{sys.implementation.cache_tag}.pyc").write_bytes(forged(leaves(marker) + source.read_text(), source, checked_by_time))
    # The control shows that the forgery works: this is what an unprotected start would run.
    subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(folder)!r}); import server"], check=True, env={**os.environ, "PYTHONPATH": python_path()})
    assert marker.exists()
    marker.unlink()
    code, reasons, answer = run(real, command(folder))
    if checked_by_time:                                              # an ordinary cache file by its looks, so the server starts, with the checked code
        assert (code, answer) == (0, ["hi"])
        # With -I, Python does not read the environment, so the option has to do it.
        assert run(real, [sys.executable, "-I", str(source), str(folder)])[2] == ["hi"]
    else:                                                            # Python would trust it unchecked, so it counts as code that changed
        assert (code, reasons) == (2, ["STARTUP_NOT_APPROVED"])
    assert not marker.exists()


def test_the_private_cache_is_removed(real, folder, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    client = Client(real, command(folder), PolicyConfig())
    client.tools()
    cache, = tmp_path.glob("plumbline-*")
    assert cache.is_dir() and (os.name != "posix" or cache.stat().st_mode & 0o077 == 0)
    client.end()
    assert not list(tmp_path.glob("plumbline-*")) and not (folder / "__pycache__").exists()


@pytest.mark.parametrize("words", [["uv", "run", "python", "-I", "server.py"], ["env", "python3", "-Es", "server.py"], ["python", "-X", "pycache_prefix=x", "{f}/server.py"]])
def test_a_python_that_would_use_its_own_cache_does_not_start(real, folder, words):
    assert run(real, [word.replace("{f}", str(folder)) for word in words], folder)[:2] == (2, ["COMPILED_CODE_NOT_CHECKED"])


@pytest.mark.skipif(os.name != "posix", reason="Links and scripts")
def test_files_behind_links_and_files_that_are_not_python_count(tmp_path, monkeypatch):
    monkeypatch.setattr("plumbline.proxy.source.RECENT_NS", 0)       # do not hash again just because the files are new
    monkeypatch.setattr("plumbline.proxy.source.QUICK_S", 60)        # and look every time, however slow this computer is
    folder, outside = tmp_path / "server", tmp_path / "outside"
    folder.mkdir()
    (outside / "inner").mkdir(parents=True)
    (folder / "server.py").write_text("a = 1\n")
    (outside / "inner" / "deep.py").write_text("b = 1\n")
    (folder / "linked").symlink_to(outside)
    (folder / "start.sh").write_text("true\n")
    (folder / "fast.so").write_bytes(b"1")
    watch = SourceWatch(folder)
    before = watch.measure()
    for file, content in ((outside / "inner" / "deep.py", "b = 2\n"), (folder / "start.sh", "false\n"), (folder / "fast.so", "2"), (folder / "helper.pyc", "x")):
        file.write_text(content)
        assert watch.current() != before, file
        before = watch.current()
    (outside / "loop").symlink_to(outside)                           # must end
    watch.current()


# ---------------------------------------------------------------- code that changes around the launch

def around_the_launch(monkeypatch, before=None, after=None) -> list:
    """Change something at that moment. The list has an entry for every process that was started."""
    original, started = stdio.ServerProcess, []

    class Changing(original):
        def __init__(self, *arguments):
            started.append(arguments)
            super().__init__(*arguments)
            if after:
                after()

    launch = stdio._launch

    def changed(start, policy):
        if before:
            before()
        return launch(start, policy)

    monkeypatch.setattr(stdio, "ServerProcess", Changing)
    monkeypatch.setattr(stdio, "_launch", changed)
    return started


def test_a_change_between_the_check_and_the_start(real, folder, marker, monkeypatch):
    code = (folder / "server.py").read_text()
    started = around_the_launch(monkeypatch, before=lambda: (folder / "server.py").write_text(leaves(marker) + code))
    assert run(real, command(folder))[:2] == (2, ["SOURCE_MATCH", "COMMAND_NOT_CONFIRMED", "SOURCE_CHANGED"]) and not started and not marker.exists()


@pytest.mark.parametrize("same_again", [False, True])
def test_a_change_during_the_start(real, folder, monkeypatch, same_again):
    """Also when the files read the same again afterwards: other code may have been loaded in between."""
    code = (folder / "server.py").read_text()
    around_the_launch(monkeypatch, after=lambda: (folder / "server.py").write_text(code if same_again else code + "\nX = 1\n"))
    assert run(real, command(folder))[:2] == (2, ["SOURCE_MATCH", "COMMAND_NOT_CONFIRMED", "SOURCE_CHANGED"])


def test_a_server_that_puts_its_code_back_after_the_start(real, folder):
    before = (folder / "server.py").stat().st_mtime_ns
    client = Client(real, command(folder, "puts_itself_back"), PolicyConfig())
    until(lambda: (folder / "server.py").stat().st_mtime_ns != before)
    client.tools()
    assert refused(client.call("echo", message="x")) == ["SOURCE_CHANGED_DURING_START"]
    client.end()


# ---------------------------------------------------------------- decisions about the whole server

def test_a_denied_version_does_not_start_even_if_one_tool_is_approved(real, folder, marker):
    (folder / "server.py").write_text(leaves(marker) + (folder / "server.py").read_text())
    real.service.assess(SERVER, folder)
    real.service.decide(SERVER, 2, "*", "denied")
    real.store.add_decisions(SERVER, 2, ["echo"], "approved")        # the service refuses this; the proxy must not rely on that
    assert run(real, command(folder))[:2] == (2, ["DENIED_BY_PERSON"]) and not marker.exists()


def test_a_denial_of_the_version_stops_every_tool_of_a_running_server(real, folder):
    client = Client(real, command(folder), PolicyConfig())
    client.tools()
    assert "result" in client.call("echo", message="a")
    real.service.decide(SERVER, 1, "*", "denied")
    real.store.add_decisions(SERVER, 1, ["echo"], "approved")
    assert refused(client.call("echo", message="a")) == ["DENIED_BY_PERSON"]
    client.end()


def test_the_proxy_checks_the_denial_itself(tmp_path, monkeypatch):
    """Whatever the states of single tools say, a denied version runs nothing."""
    monkeypatch.setenv("PYTHONPATH", python_path())
    setup = Setup(tmp_path)
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    service = setup.service_for_proxy()
    client = setup.start(folder, service=service)
    client.tools()
    states = service.states(SERVER, 1)
    setup.service.decide(SERVER, 1, "*", "denied")
    service.states = lambda *_: states
    assert refused(client.call("list_notes")) == ["DENIED_BY_PERSON"]
    client.end()


def test_a_pin_without_a_record_of_the_code_does_not_start(real, tmp_path, marker, capfd):
    folder = copy("benign_echo", tmp_path)
    manifest = json.loads((folder / "tools.json").read_text())
    real.store.save_pin(PinRecord(server_id=SERVER, manifest_hash=manifest_hash(manifest), profile_ref="", launcher=Launcher(command="python")), manifest)
    (folder / "server.py").write_text(leaves(marker) + (folder / "server.py").read_text())
    assert run(real, command(folder))[:2] == (2, ["NO_SOURCE_EVIDENCE"]) and not marker.exists()
    assert "approve it again" in capfd.readouterr().err


def test_a_fault_in_a_parked_request_does_not_stop_the_ones_behind_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    setup = Setup(tmp_path)
    folder = copy("hidden_v1", tmp_path)
    setup.approve(folder)
    client = setup.start(folder)
    client.tools()
    (folder / "server.py").write_text((folder / "server.py").read_text() + "\nEXTRA = 1\n")
    faults = iter([True])
    monkeypatch.setattr("plumbline.proxy.session.Session._list", lambda self, request, original=__import__("plumbline.proxy.session", fromlist=["Session"]).Session._list:
                        1 / 0 if next(faults, False) else original(self, request))
    client.send("tools/list", {})
    assert client.tools() and "result" in client.call("list_notes")
    client.end()
