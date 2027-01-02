"""A second copy of the server for one stopped tool, started inside the lock.

Each tool gets a process of its own, so its limits are never mixed with those of another tool, and nothing it leaves
running gets out of them. The copy does not share memory with the main server: what a tool keeps in variables there is not
known here. It sees none of this computer's environment variables beyond a few harmless ones, because they often hold
passwords. A server that cannot start that way does not run limited, and the tool stays stopped.
"""
import json
import os
import queue
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plumbline.confine import sandbox
from plumbline.confine.limits import Limits, NoLimits
from plumbline.proxy.command import PYTHON, python_target, what_runs
from plumbline.proxy.process import ServerProcess, printable
from plumbline.proxy.wire import Malformed, TooLong, dump, parse

START_S, CALL_S = 15.0, 60.0        # how long the copy may take to start, and for one call
LOOK_S = 0.2                        # how often to look whether the call is still wanted
KEPT = ("LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "HOME")
WORDS = {"read": "read", "write": "create, change or delete", "run": "run", "send": "connect to"}
VERSION = "2025-06-18"


@dataclass(frozen=True)
class Tried:
    """Something the update wanted that the approved version could not do."""
    kind: str
    target: str

    def sentence(self) -> str:
        return f"The updated tool tried to {WORDS.get(self.kind, 'use')} {self.target or 'something'}, which the approved version could not. It was refused."


class Unwanted(NoLimits):
    """The call was cancelled or denied meanwhile, or the session is over."""


def sentences(tried: Sequence[Tried], most: int = 5) -> str:
    """What was tried, and how much is not shown."""
    more = len(tried) - most
    return " ".join([item.sentence() for item in tried[:most]] + ([f"It tried {more} more {'thing' if more == 1 else 'things'} that {'is' if more == 1 else 'are'} not listed here."] if more > 0 else []))


class Twin:
    def __init__(self, server_command: Sequence[str], source: Path, limits: Limits, limit: int):
        """Start the copy. It can be used after greet()."""
        if not sandbox.available():
            raise NoLimits("this system has no sandbox Plumbline can use")
        self.limits = limits
        self._number = 0
        self._ending = threading.Lock()
        self._ended = False
        python = sandbox.find_python(server_command[0])
        places = sandbox.readable(limits, python, source)
        rules = sandbox.rules(places, python)
        inner = inner_command(server_command, python, source)
        self._reports, tell = os.pipe()
        environment = {name: os.environ[name] for name in KEPT if name in os.environ}
        environment |= {"PATH": "/usr/bin:/bin", "PLUMBLINE_LIMITS": json.dumps({"places": places, "tell": tell})}
        try:
            self._server = ServerProcess(sandbox.command(rules, inner), limit, environment=environment, pass_on=(tell,))
        except (OSError, ValueError) as problem:
            os.close(self._reports)
            raise NoLimits(f"the limited copy of the server could not be started: {problem}") from problem
        finally:
            os.close(tell)
        os.set_blocking(self._reports, False)
        self._answers: queue.Queue[dict | None] = queue.Queue()
        for name, work in (("plumbline-limited", self._listen), ("plumbline-limited-errors", self._drop_errors)):
            threading.Thread(target=work, name=name, daemon=True).start()

    def greet(self, hello: dict[str, Any] | None, wanted: Callable[[], bool]) -> None:
        """Say hello as the client did to the server. Raises NoLimits when the copy does not come up."""
        try:
            self._ask("initialize", hello or {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "plumbline", "version": "1"}}, START_S, wanted)
        except NoLimits as problem:
            tried = self._tried()
            raise NoLimits(f"the server does not start inside the limits: it needs to {WORDS.get(tried[0].kind, 'use')} {tried[0].target}" if tried else str(problem)) from None
        self._server.send(dump({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def call(self, params: dict[str, Any], wanted: Callable[[], bool], seconds: float = CALL_S) -> tuple[dict[str, Any], list[Tried]]:
        """(the answer with "result" or "error", what was tried outside the limits). Raises NoLimits without either.

        Attempts since the last call count as well: something the tool left running made them.
        """
        try:
            answer = self._ask("tools/call", params, seconds, wanted)
        except NoLimits:
            if tried := self._tried():
                return {}, tried
            raise
        return {part: answer[part] for part in ("result", "error") if part in answer}, self._tried()

    def end(self) -> None:
        with self._ending:
            if not self._ended:
                self._ended = True
                self._server.end()
                os.close(self._reports)

    # ------------------------------------------------------------ talking to it

    def _ask(self, method: str, params: dict[str, Any], seconds: float, wanted: Callable[[], bool]) -> dict[str, Any]:
        self._number += 1
        name, deadline = f"plumbline-{self._number}", time.monotonic() + seconds
        if not self._server.send(dump({"jsonrpc": "2.0", "id": name, "method": method, "params": params})):
            raise NoLimits("the limited copy of the server is gone")
        while time.monotonic() < deadline:
            try:
                answer = self._answers.get(timeout=LOOK_S)
            except queue.Empty:
                if not wanted():
                    raise Unwanted("nobody waits for this call any more, or a person said no") from None
                continue
            if answer is None:
                raise NoLimits("the limited copy of the server stopped")
            if answer.get("id") == name:
                return answer
        raise NoLimits("the limited copy of the server did not answer in time")

    def _listen(self) -> None:
        try:
            for line in self._server.lines:
                try:
                    if isinstance(line, TooLong):
                        continue
                    message = parse(line)
                except Malformed:
                    continue
                if message.kind == "response":
                    self._answers.put(message.body)
                elif message.kind == "request":     # sampling and the like: a limited tool gets no help from outside
                    self._server.send(dump({"jsonrpc": "2.0", "id": message.id, "error": {"code": -32601, "message": "Not available while this tool runs inside limits"}}))
        finally:
            self._answers.put(None)

    def _drop_errors(self) -> None:
        try:
            while os.read(self._server.child.stderr.fileno(), 65_536):
                pass
        except (OSError, ValueError):
            pass

    def _tried(self) -> list[Tried]:
        """Reports since the last look. They come from the server's process, so they are shown as plain text and believed only as a reason to ask."""
        data = b""
        with self._ending:
            try:
                while not self._ended and len(data) < 1_000_000 and (part := os.read(self._reports, 65_536)):
                    data += part
            except (BlockingIOError, OSError):
                pass
        found = []
        for line in data.splitlines()[:1_000]:
            try:
                row = json.loads(line)
                found.append(Tried(row["kind"] if row["kind"] in WORDS else "use", printable(str(row["target"]))[:200].replace("\n", " ")))
            except (ValueError, KeyError, TypeError):
                continue
        return list(dict.fromkeys(found))


def inner_command(command: Sequence[str], python: sandbox.Python, source: Path) -> list[str]:
    """The server's own command with the guard in front. Only for a Python script or module that is in the checked folder."""
    arguments = list(command[1:])
    if not PYTHON.fullmatch(os.path.basename(command[0])) or what_runs(command, source).place != "inside":
        raise NoLimits("the server is not started as a Python script or module from the checked folder")
    kind, value, _ = python_target(arguments)
    marker = value if kind == "script" else "-m"
    if kind not in ("script", "module") or marker not in arguments:
        raise NoLimits("the server is started in a way Plumbline cannot repeat")
    at = arguments.index(marker)
    options, rest = [word for word in arguments[:at] if word != "--"], arguments[at + (1 if kind == "script" else 2):]
    return [python.program, *options, "-B", str(sandbox.GUARD), kind, value, *rest]


class Twins:
    """The limited copies of one session, one for each tool, started when first needed.

    A tool has one caller at a time. Another thread can end its copy at any moment, also while it is starting.
    """

    def __init__(self, command: Sequence[str], source: Path, limit: int, unchanged: Callable[[], bool]):
        self._command, self._source, self._limit, self._unchanged = list(command), source, limit, unchanged
        self._running: dict[str, Twin] = {}
        self._lock = threading.Lock()
        self._closed = False
        self.hello: dict[str, Any] | None = None

    def call(self, tool: str, limits: Limits, params: dict[str, Any], wanted: Callable[[], bool] = lambda: True) -> tuple[dict[str, Any], list[Tried]]:
        """`wanted` is asked again and again while the copy works. As soon as it says no, the copy is ended (Unwanted)."""
        answer, tried = {}, []
        try:
            answer, tried = self._twin(tool, limits, wanted).call(params, wanted)
            if not self._unchanged():           # a file the copy loads late may be one nobody looked at
                answer = {}
                raise NoLimits("the code changed while the tool was running")
            return answer, tried
        finally:
            if tried or not answer:             # it went too far, hangs or is not wanted: nothing of it may stay
                self.stop(tool)

    def _twin(self, tool: str, limits: Limits, wanted: Callable[[], bool]) -> Twin:
        known = self._running.get(tool)
        if known is not None and known.limits == limits:
            return known
        self.stop(tool)
        if not wanted():
            raise Unwanted("nobody waits for this call any more, or a person said no")
        if not self._unchanged():
            raise NoLimits("the code changed after it was checked")
        with self._lock:
            if self._closed:
                raise Unwanted("the session has ended")
            made = self._running[tool] = Twin(self._command, self._source, limits, self._limit)
        made.greet(self.hello, wanted)
        if not self._unchanged():               # the copy may have loaded something nobody looked at
            raise NoLimits("the code changed while the limited copy was started")
        return made

    def stop(self, tool: str | None = None) -> None:
        with self._lock:
            gone = [self._running.pop(name) for name in ([tool] if tool is not None else list(self._running)) if name in self._running]
        for twin in gone:
            twin.end()

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.stop()
