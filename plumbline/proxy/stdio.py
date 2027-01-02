"""Local proxy between an MCP client and one server that talk over stdio.

    client <-> run_stdio <-> server process

Tools whose approval still holds run. Tools an update affected stop until a person decides. Every decision is logged.
When something needed for a decision is missing or cannot be read, nothing runs.

The proxy sees messages only. It does not see what a tool does inside the server, and it does not limit the server's
own access to files or the network.
"""
import os
import signal
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from plumbline.common.protocols import Service, TextScorer
from plumbline.common.schemas import PolicyConfig
from plumbline.confine import sandbox
from plumbline.confine.twin import Twins
from plumbline.proxy.audit import EventLog
from plumbline.proxy.process import ServerProcess, printable
from plumbline.proxy.responses import TextCheck
from plumbline.proxy.session import Session
from plumbline.proxy.startup import Refused, Start, prepare
from plumbline.proxy.wire import LineReader, Output
from plumbline.service import PlumblineService
from plumbline.store.db import Store

NOT_STARTED = 2             # exit code when the server was refused
ANSWER_S = 10.0             # how long a server may finish its answers after the client left
LOG_S = 5.0                 # how long to try to write the log before giving up
BUSY_S = 0.5                # how long one attempt waits for a database that another program keeps busy
EXIT_S = 1.5                # how long an idle server may take to exit; clients wait about two seconds for the proxy


def run_stdio(command: Sequence[str], server_id: str, store_path: str | Path | Any, input_stream=None, output_stream=None, *,
              source: str | Path | None = None, policy: PolicyConfig | None = None, text_scorer: TextScorer | None = None,
              service: Service | None = None, approved_limits: bool = False) -> int:
    """Run a server behind the proxy until the client leaves or the server stops.

    `store_path` is a database file, or a store object. `source` is the folder with the server's code; without it, the
    last command argument is used if it is a folder. Nothing may have been read from `input_stream` before. Protocol
    messages go to `output_stream` only, notes to stderr. `approved_limits`: stopped tools may run in a locked copy of the
    server that reaches no more than their approved version could, see plumbline.confine. Returns the server's exit code, or 2 if it was not started.
    """
    command, policy = list(command), policy or PolicyConfig()
    notes = Output(_descriptor(sys.stderr), "plumbline-notes", limit=1_000_000)
    log, opened = None, []

    def say(text: str) -> None:
        notes.offer(f"[plumbline] {printable(text)}\n".encode("utf-8", "replace"))

    try:
        try:
            events = store_path if hasattr(store_path, "add_event") else _open(store_path, opened, BUSY_S)
            log = EventLog(events, server_id, uuid.uuid4().hex)
            text = TextCheck(text_scorer, policy)
            if service is None:
                # A connection of its own: asking what may run never waits for an event that is being written.
                service = PlumblineService(events if events is store_path else _open(store_path, opened, LOG_S), text_scorer=text_scorer)
            start = prepare(service, getattr(service, "store", events), server_id, command, source, text)
            log.version_id = start.approved.version_id
            stopped = start.approved.stopped()
            log.add("startup/source_check", start.decision, start.reasons, args_summary={"stopped": ", ".join(stopped[:20])} if stopped else {})
            if not log.flush(LOG_S):
                raise Refused("LOG_UNAVAILABLE", "The log cannot be written, so the server is not started.")
            if start.message:
                say(start.message)
            if approved_limits and not sandbox.available():
                say("This system has no sandbox Plumbline can use, so stopped tools stay stopped.")
                approved_limits = False
            server = _launch(start, policy)
        except Refused as refusal:
            if log is not None:
                log.add("startup/source_check", "BLOCK", [refusal.code])
            say(f"Not started: {refusal.message}")
            return NOT_STARTED
        except Exception as problem:                    # approvals that cannot be read, or a fault in here
            if log is not None:
                log.add("startup/source_check", "BLOCK", ["APPROVALS_UNREADABLE"], args_summary={"kind": type(problem).__name__})
            say(f"Not started: what may run could not be worked out ({problem}).")
            return NOT_STARTED
        wake = threading.Event()
        with _signals(wake) as stopped_by:
            try:
                return _talk(server, server_id, start, policy, text, log, notes, input_stream, output_stream, wake, stopped_by, approved_limits)
            finally:
                server.end()
    finally:
        if log is not None and not log.close(LOG_S):
            say("Some events could not be written to the log.")
        for store in opened:
            store.close()
        notes.close(1)


def _talk(server: ServerProcess, server_id: str, start: Start, policy: PolicyConfig, text: TextCheck, log: EventLog, notes: Output,
          input_stream, output_stream, wake: threading.Event, stopped_by: list[int], approved_limits: bool) -> int:
    output = Output(_descriptor(sys.stdout) if output_stream is None else output_stream, "plumbline-to-client")
    twins = None
    if approved_limits:
        twins = Twins(start.command, start.watch.root, policy.max_message_bytes, lambda: _measured(start) == session.checked_code)
    session = Session(server_id, start.approved, start.watch, start.digest, policy, text, log, server, output, twins)
    client_left, server_left = threading.Event(), threading.Event()

    def read(lines: LineReader, handle, ended: threading.Event) -> None:
        try:
            for line in lines:
                handle(line)
        finally:
            ended.set()
            wake.set()
            if lines is client and isinstance(source, int):
                os.close(source)

    source = _own_descriptor(sys.stdin if input_stream is None else input_stream)
    client = LineReader(source, policy.max_message_bytes)
    for name, target, arguments in (("plumbline-from-client", read, (client, session.from_client, client_left)),
                                    ("plumbline-from-server", read, (server.lines, session.from_server, server_left)),
                                    ("plumbline-server-errors", server.copy_errors, (notes, server_id))):
        threading.Thread(target=target, args=arguments, name=name, daemon=True).start()

    try:
        return _until_the_end(server, session, log, output, client_left, server_left, wake, stopped_by)
    finally:
        client.stop()
        if twins:
            twins.close()


def _until_the_end(server: ServerProcess, session: Session, log: EventLog, output: Output, client_left: threading.Event,
                   server_left: threading.Event, wake: threading.Event, stopped_by: list[int]) -> int:
    try:
        while not wake.wait(0.5):
            if output.broken.is_set() or not server.running:
                break
    except KeyboardInterrupt:
        stopped_by.append(signal.SIGINT)
    if not (client_left.is_set() or stopped_by or output.broken.is_set()):
        server_left.wait(1)                         # it exited; what it wrote last may still be on its way
        return _server_ended(server, session, log, output)
    # The client is gone. Calls that wait for a person are dropped; calls that run may finish.
    session.drop_waiting()
    server.close_input()
    patience = 0.5 if stopped_by or output.broken.is_set() else ANSWER_S
    began = time.monotonic()
    while not server_left.wait(0.05) or session.in_limits:
        if server_left.is_set():
            time.sleep(0.05)                    # a limited copy may still be working on an answer
        waited = time.monotonic() - began
        if waited > patience or stopped_by and waited > 0.5 or not session.unanswered and waited > EXIT_S:
            break
    in_time = server.wait(EXIT_S if server_left.is_set() else 0)
    if not in_time:
        log.add("server exit", "REVIEW", ["SERVER_ENDED_BY_PROXY"], args_summary={"unanswered": str(session.unanswered)})
    session.close()
    output.close(2)
    return 128 + stopped_by[0] if stopped_by else server.exit_code() if in_time else 0


def _server_ended(server: ServerProcess, session: Session, log: EventLog, output: Output) -> int:
    """The server stopped while the client was still there. Everything that waits for it gets an answer."""
    exited = server.wait(1)
    unanswered = session.unanswered
    if unanswered or not exited or server.exit_code():
        log.add("server exit", "BLOCK", ["SERVER_EXITED"], args_summary={"exit code": str(server.exit_code()) if exited else "still running", "unanswered": str(unanswered)})
    session.close("SERVER_EXITED")
    output.close(2)
    return server.exit_code() if exited else 1


def _launch(start: Start, policy: PolicyConfig) -> ServerProcess:
    """Start the server, with a look at the code right before and right after."""
    if not _unchanged(start):
        raise Refused("SOURCE_CHANGED", "The code changed after it was checked. Start the server again.")
    start.watch.launching()
    try:
        server = ServerProcess(start.command, policy.max_message_bytes)
    except (OSError, ValueError) as problem:
        raise Refused("SERVER_NOT_STARTED", f"The server command could not be started: {problem}") from problem
    if start.watch.touched_since_launch() or not _unchanged(start):
        server.end()
        raise Refused("SOURCE_CHANGED", "The code changed while the server was started, so the server was ended again at once.")
    return server


def _unchanged(start: Start) -> bool:
    return _measured(start) == start.digest


def _measured(start: Start) -> str | None:
    """The digest of the code on disk right now. None: it cannot be read."""
    try:
        return start.watch.measure()
    except OSError:
        return None


def _open(path: str | Path, opened: list[Store], patience: float) -> Store:
    try:
        opened.append(Store(path, timeout=patience))
        return opened[-1]
    except (OSError, ValueError) as problem:            # damaged, locked, or not a database
        raise Refused("STORE_UNREADABLE", str(problem)) from problem


# ---------------------------------------------------------------- streams and signals

def _descriptor(stream: Any) -> Any:
    """The file number behind a standard stream. Threads that wait inside a Python stream would block a clean exit."""
    try:
        stream.flush() if stream.writable() else None
        return stream.fileno()
    except (AttributeError, OSError, ValueError):       # replaced by something without a file, for example in tests
        return stream


def _own_descriptor(stream: Any) -> Any:
    """A second descriptor for the same input. The caller may close the stream while a read is still waiting."""
    try:
        return os.dup(stream.fileno())
    except (AttributeError, OSError, ValueError):
        return stream


@contextmanager
def _signals(wake: threading.Event) -> Iterator[list[int]]:
    """Turn a request to terminate into a clean end. Only possible in the main thread; elsewhere the caller decides."""
    received: list[int] = []
    previous = {}

    def note(number, _frame) -> None:
        received.append(number)
        wake.set()

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                previous[getattr(signal, name)] = signal.signal(getattr(signal, name), note)
    try:
        yield received
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
