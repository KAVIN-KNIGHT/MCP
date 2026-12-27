"""The proxy's log. Events are written on their own thread, so writing never holds up a call.

Argument values, results and secrets never go in. An event names the arguments, their type and size, and the check
that applied. While events cannot be written, or are not written in time, `failing` is true and the proxy runs no tool:
a call that nobody can trace afterwards is not allowed.
"""
import threading
import time
from collections import Counter, deque
from typing import Any, Collection, Mapping

from plumbline.common.schemas import AuditEvent, Verdict
from plumbline.store.errors import StoreError

SHOWN_NAMES = 40
SAME_NOTE = 20              # after this many of one kind, malformed traffic is only counted
RETRY_S = 0.25
LATE_S, MOST_UNWRITTEN = 1.0, 2_000     # beyond either, the log counts as failing


class EventLog:
    def __init__(self, store: Any, server_id: str, session_id: str):
        self.store, self.server_id, self.session_id = store, server_id, session_id
        self.version_id: int | None = None
        self._broken = False
        self._waiting: deque[tuple[float, AuditEvent]] = deque()
        self._notes: Counter[tuple[str, str, Verdict]] = Counter()
        self._change = threading.Condition()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="plumbline-log", daemon=True)
        self._thread.start()

    def add(self, method: str, decision: Verdict, reasons: list[str], **fields: Any) -> None:
        event = AuditEvent(server_id=self.server_id, session_id=self.session_id, version_id=fields.pop("version_id", self.version_id),
                           method=method[:120], decision=decision, reasons=reasons, **fields)
        with self._change:
            self._waiting.append((time.monotonic(), event))
            self._change.notify_all()

    @property
    def failing(self) -> bool:
        """Is something wrong with the log right now? Also when another program keeps the database busy."""
        with self._change:
            late = bool(self._waiting) and time.monotonic() - self._waiting[0][0] > LATE_S
            return self._broken or late or len(self._waiting) > MOST_UNWRITTEN

    def note(self, method: str, reason: str, decision: Verdict = "BLOCK", **fields: Any) -> None:
        """An event that a hostile or broken peer can cause as often as it likes."""
        with self._change:
            self._notes[method, reason, decision] += 1
            seen = self._notes[method, reason, decision]
        if seen <= SAME_NOTE:
            self.add(method, decision, [reason], **fields)

    def flush(self, timeout: float = 10) -> bool:
        with self._change:
            return self._change.wait_for(lambda: not self._waiting, timeout)

    def close(self, timeout: float = 10) -> bool:
        """Write what is left. Traffic that was only counted gets one summary each."""
        with self._change:
            unwritten = {key: count - SAME_NOTE for key, count in self._notes.items() if count > SAME_NOTE}
        for (method, reason, decision), count in unwritten.items():
            self.add(method, decision, [reason], args_summary={"not_listed": f"{count} more like this"})
        written = self.flush(timeout)
        with self._change:
            self._closed = True
            self._change.notify_all()
        return written

    def _run(self) -> None:
        while True:
            with self._change:
                self._change.wait_for(lambda: self._waiting or self._closed)
                if self._closed:
                    return
                _, event = self._waiting[0]
            try:
                self._write(event)
            except Exception:           # locked, full, moved or damaged: whatever it is, nothing is on record
                self._broken = True
                time.sleep(RETRY_S)
                continue
            self._broken = False
            with self._change:
                self._waiting.popleft()
                self._change.notify_all()


    def _write(self, event: AuditEvent) -> None:
        try:
            self.store.add_event(event)
        except (StoreError, OSError):
            raise
        except (ValueError, TypeError):
            # This event can never be written, for example because of half a character in a name. One such event must not
            # hold up all that follow, so a short one takes its place.
            self.store.add_event(AuditEvent(ts=event.ts, server_id=event.server_id, session_id=event.session_id, version_id=event.version_id, method=printable(event.method),
                                            decision=event.decision, reasons=[*(reason for reason in event.reasons if reason.isascii()), "EVENT_NOT_WRITABLE"]))


def printable(text: str) -> str:
    """Without half characters, which no database can hold."""
    return text.encode("utf-8", "replace").decode("utf-8")


def describe_arguments(arguments: Mapping[str, Any], declared: Collection[str]) -> dict[str, str]:
    """Names, types and sizes. A name the definition does not have may itself be a secret, so it is only counted."""
    known = [name for name in arguments if name in declared]
    summary = {printable(name[:80]): describe(arguments[name]) for name in known[:SHOWN_NAMES]}
    if len(arguments) > len(summary):
        summary["other arguments"] = f"{len(arguments) - len(summary)}, not listed"
    return summary


def describe(value: Any) -> str:
    if isinstance(value, str):
        return f"text, {len(value):,} characters"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return f"list, {len(value):,} items"
    return f"object, {len(value):,} fields" if isinstance(value, dict) else "empty"
