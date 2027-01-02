"""Work that takes longer than a message may be held up: decisions by a person, and checking changed code."""
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from plumbline.common.protocols import Service
from plumbline.common.schemas import CallDecision, RequestKind

POLL_S = 0.1
Outcome = Literal["", "approved", "denied", "expired"]


@dataclass(eq=False)
class Call:
    """One tools/call request on its way to a decision. It ends exactly once: forwarded, refused or cancelled."""
    request: Any                        # the session's own record of the client request
    name: str
    arguments: dict[str, Any]
    started: float
    decision: CallDecision | None = None
    version_id: int = 0
    kind: RequestKind = "tool"                                  # what a person is asked about
    subject: str = ""                                           # which definition or which call, as the store knows it
    codes: frozenset[str] = frozenset()                         # the questions shown; a yes covers these and no others
    reasons: list[str] = field(default_factory=list)            # shown with the question
    note: list[str] = field(default_factory=list)               # what a run inside limits found out, for the question about the tool
    request_id: int | None = None
    asked_at: float = 0


class SerialWorker:
    """One background thread that does its jobs in order. Started when first needed."""

    def __init__(self, name: str):
        self._name = name
        self._jobs: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return self._jobs.unfinished_tasks > 0

    def submit(self, job: Callable[[], None]) -> None:
        self._jobs.put(job)
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._jobs.put(None)

    def _run(self) -> None:
        while (job := self._jobs.get()) is not None:
            try:
                job()
            finally:
                self._jobs.task_done()


class WaitingRoom:
    """Calls that need a person. One thread asks for their decisions, so other traffic goes on.

    `resume` decides about a call again, given the questions about this very call that a person said yes to. `refuse`
    answers a call that will not run, with how it ended. `runs_now` looks whether a stopped tool was approved meanwhile.
    """

    def __init__(self, service: Service, store: Any, server_id: str, timeout: float, resume: Callable[[Call, frozenset[str]], None],
                 refuse: Callable[[Call, Outcome], None], runs_now: Callable[[Call], bool]):
        self.service, self.store, self.server_id, self.timeout = service, store, server_id, timeout
        self.resume, self.refuse, self.runs_now = resume, refuse, runs_now
        self._arrived: list[Call] = []
        self._waiting: list[Call] = []
        self._change = threading.Condition()
        self._closed = False
        self._thread: threading.Thread | None = None

    def add(self, call: Call) -> bool:
        """False when nobody is asked any more, because the session is ending."""
        with self._change:
            if self._closed:
                return False
            self._arrived.append(call)
            self._change.notify_all()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="plumbline-approvals", daemon=True)
                self._thread.start()
            return True

    def cancel(self, request: Any) -> None:
        """The client does not want this call any more. A question about this call alone is withdrawn with it."""
        with self._change:
            self._arrived = [call for call in self._arrived if call.request is not request]
            gone = [call for call in self._waiting if call.request is request]
            self._waiting = [call for call in self._waiting if call.request is not request]
        self._withdraw(gone)

    def _withdraw(self, gone: list[Call]) -> None:
        with self._change:
            still_asked = {call.request_id for call in self._waiting}
        for call in gone:
            if call.kind == "call" and call.request_id is not None and call.request_id not in still_asked:
                self._expire(call.request_id)

    def _expire(self, request_id: int) -> None:
        try:
            self.service.expire_request(request_id)
        except Exception:                           # the question stays open; the call does not run either way
            pass

    def close(self) -> list[Call]:
        """Stop asking. Returns the calls that were still waiting; none of them runs."""
        with self._change:
            self._closed = True
            left, self._arrived, self._waiting = [*self._arrived, *self._waiting], [], []
            self._change.notify_all()
        self._withdraw(left)
        return left

    def _run(self) -> None:
        while True:
            with self._change:
                self._change.wait_for(lambda: self._closed or self._arrived, POLL_S if self._waiting else None)
                if self._closed:
                    return
                arrived, self._arrived = self._arrived, []
            for call in arrived:
                self._guarded(call, lambda: self._ask(call))
            self._look()

    def _guarded(self, call: Call, step: Callable[[], None]) -> None:
        """A fault in one call must not leave the others waiting for ever."""
        try:
            step()
        except Exception:
            self.refuse(call, "")

    def _ask(self, call: Call) -> None:
        if call.kind == "call" and self._use(call):         # a person said yes after the first try had been refused
            self.resume(call, call.codes)
            return
        call.asked_at = time.perf_counter()
        try:
            request = self.service.request_approval(self.server_id, call.version_id, call.name, call.reasons, kind=call.kind, subject=call.subject)
            call.request_id = request.request_id
            released = call.kind == "tool" and self.runs_now(call)
        except Exception:                           # whatever went wrong, nobody can be asked, so the call does not run
            self.refuse(call, "")
            return
        if released:
            self.resume(call, frozenset())          # approved just before the request was opened, so nothing would close it
        elif self.timeout <= 0:
            self.refuse(call, "")
        else:
            with self._change:
                if not self._closed:
                    self._waiting.append(call)

    def _use(self, call: Call) -> bool:
        """Use up a yes to exactly this call. The store hands each answer out once, also to several proxies."""
        used = self.store.use_answer(self.server_id, call.version_id, call.name, call.subject)
        if used is not None:
            call.request_id = used.request_id
        return used is not None

    def _look(self) -> None:
        with self._change:
            waiting = list(self._waiting)
        statuses: dict[int | None, str] = {}
        for call in waiting:
            if call.request_id not in statuses:
                statuses[call.request_id] = self._status(call.request_id)
            status = statuses[call.request_id]
            if status == "pending" and time.perf_counter() - call.asked_at >= self.timeout:
                status = "expired"
            if status != "pending":
                self._guarded(call, lambda: self._leave(call, status))

    def _leave(self, call: Call, outcome: Outcome) -> None:
        with self._change:
            if call not in self._waiting:
                return                              # cancelled meanwhile
            self._waiting.remove(call)
            shared = any(other.request_id == call.request_id for other in self._waiting)
        if outcome == "expired" and not shared:
            self._expire(call.request_id)
        if outcome != "approved":
            self.refuse(call, outcome)
        elif call.kind != "call":
            self.resume(call, frozenset())          # what was approved shows in the state of the tool or its definition
        else:
            # Another call with the same arguments may have used the answer; then this one is asked about anew.
            self.resume(call, call.codes if self._use(call) else frozenset())

    def _status(self, request_id: int | None) -> str:
        try:
            request = self.service.request(request_id) if request_id is not None else None
        except Exception:                           # not readable now; asked again until the time is up
            return "pending"
        return request.status if request else "expired"
