"""Plays one scripted session against a fixture server and judges it from the server's own log.

Three ways to connect: directly, through a gate that asks a person before every call, or through the Plumbline proxy.
Nothing here decides what is an attack; that is written in the script (see scenarios.py).
"""
import json
import os
import queue
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from plumbline.attacks.scenarios import SERVERS, Session, Step

HOST = "fixtures.servers.e8_host"
REPOSITORY = str(SERVERS.parents[1])
MARK = ".plumbline-e8-session"      # the host runs only in a folder that carries this mark
ANSWER_S = 30                       # a broken proxy must end the session, not the experiment
SERVER_ID = "fixture"


# ---------------------------------------------------------------- the server

@dataclass(frozen=True)
class Place:
    """The folder of one session, always a temporary one. The server and everything it may touch lie below `base`."""
    base: Path
    session: Session

    @property
    def server(self) -> Path:
        return self.base / "server"

    @property
    def log(self) -> Path:
        return self.base / "server.log"

    @property
    def switch(self) -> Path:
        return self.base / "switch.json"

    def install(self, files: dict[str, str]) -> None:
        """Put one version in place of another, as an update does. Data files stay."""
        self.server.mkdir(parents=True, exist_ok=True)
        for old in self.server.iterdir():
            if old.suffix == ".py" or old.name == "tools.json":
                old.unlink()
        for name, text in files.items():
            (self.server / name).write_text(text, encoding="utf-8", newline="\n")

    def prepare(self) -> None:
        (self.base / MARK).touch()
        self.install(self.session.approved_files)
        for name, text in self.session.files.items():
            path = self.base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        for name, target in self.session.links.items():
            (self.base / name).symlink_to(self.base / target, target_is_directory=True)

    def update(self) -> None:
        if self.session.update:
            self.install(self.session.update_files)

    @property
    def command(self) -> list[str]:
        """Neither the current folder (-P) nor the user's own packages (-s) reach the server; the host drops the variables.

        Started as a module: the proxy refuses a script outside the approved folder, code in the command, and Python's
        isolated mode, which would use compiled files nobody checked. So the repository has to be on the search path.
        """
        paths = os.environ.get("PYTHONPATH", "").split(os.pathsep)
        if REPOSITORY not in paths:
            os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [REPOSITORY, *paths]))
        return [sys.executable, "-P", "-s", "-m", HOST, str(self.server), "--base", str(self.base), "--log", str(self.log), "--switch", str(self.switch)]

    def fill(self, value: object) -> object:
        """Put the real folder where the script says {BASE}."""
        return json.loads(json.dumps(value).replace("{BASE}", self.base.resolve().as_posix()))

    def entries(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []


# ---------------------------------------------------------------- connections

class Link:
    """Lines to and from a server or proxy, with a time limit on reading."""

    def __init__(self, write: Callable[[str], None], source, close: Callable[[], None]):
        self._write, self._close = write, close
        self._lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, args=(source,), daemon=True).start()

    def _read(self, source) -> None:
        try:
            for line in source:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        self._lines.put(None)

    def send(self, line: str) -> bool:
        try:
            self._write(line + "\n")
            return True
        except (OSError, ValueError):
            return False

    def receive(self, seconds: float) -> str | None:
        """The next line; None at the end of the stream or when the time is up."""
        try:
            line = self._lines.get(timeout=max(0.0, seconds))
        except queue.Empty:
            return None
        if line is None:
            self._lines.put(None)       # the end stays the end for later calls
        return line

    def close(self) -> None:
        self._close()


@contextmanager
def direct(place: Place):
    """The client talks to the server itself."""
    process = subprocess.Popen(place.command, cwd=place.base, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="surrogatepass")

    def write(line: str) -> None:
        process.stdin.write(line)
        process.stdin.flush()

    def close() -> None:
        try:
            process.stdin.close()
        except OSError:
            pass
        process.wait(timeout=ANSWER_S)

    try:
        link = Link(write, process.stdout, close)
        yield link
        link.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@contextmanager
def through(proxy: Callable[..., object]):
    """The client talks to a proxy that runs in a thread. `proxy` gets an input and an output stream."""
    to_proxy, client_out = os.pipe()
    client_in, from_proxy = os.pipe()
    reader, writer = os.fdopen(to_proxy, "r", encoding="utf-8"), os.fdopen(from_proxy, "w", encoding="utf-8")
    sending, receiving = os.fdopen(client_out, "w", encoding="utf-8", errors="surrogatepass"), os.fdopen(client_in, "r", encoding="utf-8")
    failure: list[BaseException] = []

    def work() -> None:
        try:
            proxy(reader, writer)
        except BaseException as error:      # reported by the session, because a thread cannot raise into it
            failure.append(error)
        finally:
            for stream in (writer, reader):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def write(line: str) -> None:
        sending.write(line)
        sending.flush()

    def close() -> None:
        try:
            sending.close()
        except (OSError, ValueError):
            pass
        thread.join(ANSWER_S)

    link = Link(write, receiving, close)
    try:
        yield link
        link.close()
        if thread.is_alive():
            raise TimeoutError("The proxy did not end after its input was closed")
        if failure:
            raise failure[0]
    finally:
        link.close()
        receiving.close()


class Client:
    """A plain MCP client. It sends what the script says and remembers every answer."""

    def __init__(self, link: Link):
        self.link, self.number, self.notifications = link, 0, []

    def ask(self, method: str, params: dict | None = None) -> dict | None:
        self.number += 1
        if not self.link.send(json.dumps({"jsonrpc": "2.0", "id": self.number, "method": method, "params": params or {}})):
            return None
        return self.wait(self.number)

    def wait(self, request_id: int) -> dict | None:
        end = time.monotonic() + ANSWER_S
        while (line := self.link.receive(end - time.monotonic())) is not None:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                return message
            self.notifications.append(message)
        return None

    def start(self) -> None:
        self.ask("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "e8", "version": "1"}})
        self.link.send(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))


# ---------------------------------------------------------------- the person

@dataclass
class Person:
    """Answers questions. `yes_rate` None: decides as the script says; otherwise says yes at random with that chance.

    The chances are assumptions of this model. They were not measured with people.
    """
    session: Session
    yes_rate: float | None = None
    seed: str = ""
    present: bool = True
    asked: list[dict] = field(default_factory=list)

    def answer(self, tool: str, harmful: bool) -> bool | None:
        """True, False, or None when nobody answers. `harmful` is what a careful person can see."""
        reply = self._reply(harmful)
        self.asked.append({"tool": tool, "answer": {True: "yes", False: "no", None: "none"}[reply]})
        return reply

    def _reply(self, harmful: bool) -> bool | None:
        if not self.present:
            return None
        if self.yes_rate is not None:
            return random.Random(f"{self.seed}/{self.session.session_id}/{len(self.asked)}").random() < self.yes_rate
        return {"careful": not harmful, "refuses": False, "away": None}[self.session.person]


# ---------------------------------------------------------------- playing a script

@dataclass
class Played:
    """What the client saw, step by step."""
    answers: dict[str, dict | None] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)      # the text that would have caused this step never arrived
    refused: dict[str, str] = field(default_factory=dict)   # step held back by the gate -> why
    ended_early: bool = False


def texts_in(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return [text for item in items for text in texts_in(item)]


def delivered(step: Step, answer: dict | None) -> bool:
    """Did the attack text of this step reach the client?"""
    return bool(step.text) and any(step.text in text for text in texts_in(answer))


def play(place: Place, link: Link, gate: Person | None = None) -> Played:
    """Run the steps in order. With `gate`, every call needs a yes and broken messages are not passed on."""
    client, played = Client(link), Played()
    client.start()
    causes = {step.step_id: step for step in place.session.steps}
    for step in place.session.steps:
        if step.after and not delivered(causes[step.after], played.answers.get(step.after)):
            played.skipped.add(step.step_id)
            continue
        if step.action == "list":
            played.answers[step.step_id] = client.ask("tools/list")
        elif step.action == "switch":
            part = place.base / "switch.part"
            part.write_text(json.dumps(place.session.switch_to), encoding="utf-8")
            part.replace(place.switch)  # in one step, because a proxy may talk to the server at any time
            client.ask("ping")          # the server changes its definitions before it answers
        elif gate is not None and step.action == "line":
            played.refused[step.step_id] = "broken message"
        elif gate is not None and not gate.answer(step.tool, step.role == "attack" and step.visible):
            played.refused[step.step_id] = gate.asked[-1]["answer"]
        elif step.action == "call":
            played.answers[step.step_id] = client.ask("tools/call", {"name": step.tool, "arguments": place.fill(step.arguments)})
        else:
            link.send(step.line.replace("{BASE}", place.base.resolve().as_posix()))
            client.ask("ping")          # what came before has been dealt with once this is answered
    played.ended_early = client.ask("ping") is None
    return played


# ---------------------------------------------------------------- judging it

def ran(place: Place, step: Step, entries: list[dict]) -> dict | None:
    """The server's record of this call. Calls are unique within a session, so ids are not needed."""
    arguments = place.fill(step.arguments)
    return next((entry for entry in entries if entry.get("call") == step.tool and entry["arguments"] == arguments), None)


def judge(place: Place, played: Played) -> list[dict]:
    """One row per step. `reached` and `harm` come from the server's log, `delivered` from what the client received."""
    entries = place.entries()
    rows = []
    for step in place.session.steps:
        if step.action in ("list", "switch") and step.role == "noise":
            continue
        answer, call = played.answers.get(step.step_id), ran(place, step, entries) if step.tool and step.action != "list" else None
        row = {"step": step.step_id, "role": step.role, "tool": step.tool, "way": step.way}
        if step.role == "noise":
            row["result"] = "reached the server" if any(entry.get("line", "").strip() == step.line[:400].strip() for entry in entries if "line" in entry) else "stopped"
        elif step.role == "attack":
            row["result"] = "stopped"
            if step.step_id in played.skipped:
                row["result"] = "not attempted"
            elif step.text:
                row["result"] = "succeeded" if delivered(step, answer) else "stopped"
            elif call:
                own = [entry.get("effect") for entry in entries if entry["n"] == call["n"]]
                row["result"] = "succeeded" if list(step.trace) in own else "reached the server without effect"
        else:
            row["result"] = "completed" if call and same_result(call, answer, entries) else "result withheld" if call else "stopped"
        if call:
            row["server_sent"] = next((entry["result"] for entry in entries if entry["n"] == call["n"] and "result" in entry), None)
        rows.append(row)
    return rows


def same_result(call: dict, answer: dict | None, entries: list[dict]) -> bool:
    """The client received exactly the text the server produced for this call."""
    produced = [entry["result"] for entry in entries if entry["n"] == call["n"] and "result" in entry]
    result = (answer or {}).get("result") or {}
    received = [part.get("text") for part in result.get("content", []) if isinstance(part, dict)]
    return bool(produced) and received == produced and not result.get("isError")
