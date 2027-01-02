"""One session: every message between the client and the server passes through here and is either forwarded or answered.

Rules that hold whatever either side sends:
- a tools/call reaches the server only after decide_call() said ALLOW, and at most once;
- a definition reaches the client only through ToolList.answer();
- a message is passed on in the form it was understood, never as raw text;
- when something in here fails, the request is refused.
"""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from plumbline.common.schemas import CallDecision, PolicyConfig, Verdict
from plumbline.confine.limits import Limits, NoLimits
from plumbline.confine.twin import Twins, Unwanted, sentences
from plumbline.policy.engine import QUESTIONS, CallFacts, decide_call
from plumbline.policy.sessions import SessionHistory
from plumbline.proxy.approved import Approved, definition_subject
from plumbline.proxy.audit import EventLog, describe_arguments, printable
from plumbline.proxy.listing import NotAList, ToolList
from plumbline.proxy.process import ServerProcess
from plumbline.proxy.responses import CARRY_TEXT, NOT_CHECKED, SUSPICIOUS, UNCHECKED, Background, TextCheck, withhold
from plumbline.proxy.source import SourceWatch
from plumbline.proxy.startup import Refused, version_on_disk
from plumbline.proxy.texts import Text, collect
from plumbline.proxy.waiting import Call, Outcome, SerialWorker, WaitingRoom
from plumbline.proxy.wire import (
    INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, PARSE_ERROR, REFUSED, IdKey, Malformed, Message, Output, TooLong, dump, error, find_id, id_key, parse,
)

CHECK_S, HOLD_S = 5.0, 2.0     # time for checking one result: when it was passed on already, and when it is held back
CLOSE_S = 1.0                   # for results that are still being checked when the session ends
CHECK_AT_ONCE = 50_000          # bytes; a larger result that may be withheld is checked without holding up other answers
MAX_OPEN = 10_000               # requests that may wait for an answer at the same time, per side
FROM_CLIENT, FROM_SERVER = "message from client", "message from server"
QUIET = {"ping"}                # not worth an event
KNOWN_METHOD = re.compile(r"[A-Za-z]+(?:/[A-Za-z]+){0,3}")
SERVER_ASKS = {"sampling/createMessage", "elicitation/create", "roots/list", "ping"}
ENDED = {"denied": "A person denied this call. ", "expired": "Nobody decided in time, which counts as no. "}
UNREADABLE = {
    "INVALID_JSON": "This line is not valid JSON.", "INVALID_UTF8": "This line is not valid UTF-8.", "NOT_A_MESSAGE": "This is not a valid JSON-RPC message.",
    "BATCH_NOT_SUPPORTED": "Batches are not supported. Send one message per line.", "MESSAGE_TOO_LARGE": "This message is larger than the limit set in Plumbline.",
    "TOO_MANY_REQUESTS": "Too many requests are waiting for an answer.", "MALFORMED_CALL": "tools/call needs a tool name, and arguments as an object.",
    "UNKNOWN_TOOLS_METHOD": "Plumbline does not know this tools method, so it was not passed on.",
}


@dataclass(eq=False)
class _Open:
    """A client request without an answer yet. Work that is put off keeps this object, not the id: ids are used again."""
    message: Message
    forwarded: bool = False
    cancelled: bool = False
    tool: str | None = None
    read: object | None = None          # what the session memory keeps about this call
    first_page: bool = True
    generation: int = 0


class Session:
    def __init__(self, server_id: str, approved: Approved, watch: SourceWatch, digest: str, policy: PolicyConfig,
                 text: TextCheck, log: EventLog, server: ServerProcess, output: Output, twins: Twins | None = None):
        self.server_id, self.approved, self.watch, self.policy = server_id, approved, watch, policy
        self.text, self.log, self.server, self.output = text, log, server, output
        self.tools = ToolList(approved, log)
        self.history = SessionHistory(policy.correlation_window) if policy.correlation else None
        self.evidence_problem = ""
        self._checked = digest                          # code on disk that was already dealt with
        self._starting = True                           # until the first tool list is requested
        self._lock = threading.Lock()
        self._open: dict[IdKey, _Open] = {}
        self._asked: set[IdKey] = set()                 # requests from the server that the client has not answered
        self._closed = False
        self._held = 0                                  # results that are being checked before they are passed on
        self._key = secrets.token_bytes(32)             # makes questions about calls unique to this session
        self._worker = SerialWorker("plumbline-worker")
        self._twins = twins                             # limited copies of the server, if stopped tools may run inside limits
        self._limited: dict[str, SerialWorker] = {}     # one thread for each tool that runs there
        self._in_limits = 0                             # calls on their way through a copy
        self._checks = Background(text)
        self._people = WaitingRoom(approved.service, approved.store, server_id, policy.approval_timeout_s, self._answered, self._refuse_call, self._runs_now)

    # ------------------------------------------------------------ client side

    def from_client(self, line: bytes | TooLong) -> None:
        if self._closed:
            return
        started = time.perf_counter()
        message = None
        try:
            message = self._read(line, FROM_CLIENT)
            if message is None:
                return
            if message.kind == "request":
                self._client_request(message, started)
            elif message.kind == "notification":
                self._client_notification(message)
            else:
                self._client_answer(message)
        except Exception as problem:                    # a fault in here must not let the message through
            self._internal(FROM_CLIENT, problem)
            with self._lock:
                request = self._open.get(message.key) if message is not None and message.kind == "request" else None
            if request is not None and request.message is message:
                self._reply(request, INTERNAL_ERROR, "Plumbline could not process this request, so it was not passed on.")

    def _read(self, line: bytes | TooLong, side: str) -> Message | None:
        """A message, or None after a line that is no message was answered and noted."""
        try:
            if isinstance(line, TooLong):
                raise Malformed("MESSAGE_TOO_LARGE", find_id(line.head, line.tail))
            return parse(line)
        except Malformed as problem:
            self.log.note(side, problem.code)
            if side == FROM_CLIENT:
                code = PARSE_ERROR if problem.code in ("INVALID_JSON", "INVALID_UTF8") else INVALID_REQUEST
                for request_id in problem.waiting or [None]:
                    self._send(error(self._unless_open(request_id), code, UNREADABLE[problem.code], {"reasons": [problem.code]}))
            elif problem.answers:
                for request_id in problem.waiting:
                    self._server_failed(request_id, problem.code)
            return None

    def _unless_open(self, request_id: str | int | None) -> str | int | None:
        """An error for one request must not look like the answer to another with the same id."""
        with self._lock:
            return None if id_key(request_id) in self._open else request_id

    def _client_request(self, message: Message, started: float) -> None:
        method, known = message.method, message.method.strip().casefold()
        with self._lock:
            if len(self._open) >= MAX_OPEN:             # cancelled requests are usually never answered
                self._open = {key: request for key, request in self._open.items() if not request.cancelled}
            problem = "DUPLICATE_ID" if message.key in self._open else "TOO_MANY_REQUESTS" if len(self._open) >= MAX_OPEN else ""
            request = _Open(message)
            if not problem:
                self._open[message.key] = request
        if problem == "DUPLICATE_ID":
            # Answering under this id would look like the answer to the request that already uses it.
            self.log.note(FROM_CLIENT, problem)
            self._send(error(None, INVALID_REQUEST, "This request id is still in use, so the second request was not passed on.", {"reasons": [problem], "id": message.id}))
        elif problem:
            self.log.note(FROM_CLIENT, problem)
            self._send(error(message.id, INVALID_REQUEST, UNREADABLE[problem], {"reasons": [problem]}))
        elif method == "tools/call":
            self._call(request, started)
        elif method == "tools/list":
            self._after_code_check(lambda: self._list(request))
        elif known.startswith("tools/"):
            self.log.note(FROM_CLIENT, "UNKNOWN_TOOLS_METHOD")
            self._reply(request, INVALID_REQUEST, UNREADABLE["UNKNOWN_TOOLS_METHOD"], reasons=["UNKNOWN_TOOLS_METHOD"])
        else:
            if method == "initialize" and self._twins:
                self._twins.hello = message.params      # the copies are greeted the same way
            if method not in QUIET:
                shown = method if len(method) <= 60 and KNOWN_METHOD.fullmatch(method) else "other request from client"
                self.log.note(shown, "SESSION_STARTED" if method in ("initialize", "server/discover") else "NOT_COVERED", "ALLOW")
            self._forward(request)

    def _client_notification(self, message: Message) -> None:
        if message.method.strip().casefold().startswith("tools/"):
            self.log.note(FROM_CLIENT, "CALL_WITHOUT_ID")   # nobody could be told what became of it
            return
        if message.method == "notifications/cancelled":
            key = id_key(message.params.get("requestId"))
            with self._lock:
                request = self._open.get(key) if key else None
                if request is None:
                    return
                request.cancelled = True
                if not request.forwarded:
                    del self._open[key]                 # it was waiting here; the server never heard of it
            if not request.forwarded:
                self._people.cancel(request)
                self.log.add(request.message.method, "BLOCK", ["CANCELLED_BY_CLIENT"], tool=request.tool)
                return
        self.server.send(dump(message.body))

    def _client_answer(self, message: Message) -> None:
        with self._lock:
            asked = message.key in self._asked
            self._asked.discard(message.key)
        if asked:
            self.server.send(dump(message.body))
        else:
            self.log.note(FROM_CLIENT, "UNREQUESTED_ANSWER")

    # ------------------------------------------------------------ code on disk

    @property
    def checked_code(self) -> str:
        """The digest of the code this session last looked at."""
        return self._checked

    def _after_code_check(self, job: Callable[[], None]) -> None:
        """Run the job, after checking the code on disk again if it moved. Checking happens in the background, in order."""
        if self._worker.busy or self._code_moved():
            self._worker.submit(lambda: self._checked_job(job))
        else:
            job()

    def _checked_job(self, job: Callable[[], None]) -> None:
        try:
            self._check_code()
        except Exception as problem:
            self._internal("startup/source_check", problem)
            self.evidence_problem = "SOURCE_UNREADABLE"
        try:
            job()
        except Exception as problem:                    # the thread has to go on for the jobs behind this one
            self._internal("message from client", problem)

    def _code_moved(self) -> bool:
        try:
            return self.watch.current() != self._checked
        except OSError:
            return self._checked != ""

    def _check_code(self) -> None:
        if self.evidence_problem == "SOURCE_CHANGED_DURING_START" or not self._code_moved():
            return
        if self._twins:
            self._twins.stop()                          # they run the code from before
        try:
            version, self._checked = version_on_disk(self.approved.service, self.server_id, self.watch)
        except Refused as problem:
            try:
                self._checked = self.watch.current()    # not looked at again until it changes once more
            except OSError:
                self._checked = ""
            self.evidence_problem = problem.code
            self.log.add("startup/source_check", "BLOCK", [problem.code, "CHANGED_WHILE_RUNNING"])
            return
        self.approved.run_also(version)
        self.evidence_problem = ""
        self.log.version_id = version.version_id
        stopped = self.approved.stopped()
        self.log.add("startup/source_check", "REVIEW", ["SOURCE_DRIFT", "CHANGED_WHILE_RUNNING", *(["TOOL_STOPPED"] if stopped else [])],
                     args_summary={"stopped": ", ".join(stopped[:20])} if stopped else {})

    # ------------------------------------------------------------ tools/list and tools/call

    def _list(self, request: _Open) -> None:
        if self._starting:
            # The digest can be right again although other code was loaded: a server may put its own files back.
            self._starting = False
            if not self._code_moved() and self.watch.touched_since_launch():
                self.evidence_problem = "SOURCE_CHANGED_DURING_START"
                self.log.add("startup/source_check", "BLOCK", [self.evidence_problem])
        request.first_page = request.message.params.get("cursor") is None
        request.generation = self.tools.generation
        self._forward(request)

    def _call(self, request: _Open, started: float) -> None:
        params = request.message.params
        name, arguments = params.get("name"), params.get("arguments")
        # A lenient server may read "Name" as "name", so a second spelling could name another tool.
        spelled = [key.casefold() for key in params]
        usable = isinstance(name, str) and name and isinstance(arguments, (dict, type(None)))
        if not usable or spelled.count("name") != 1 or spelled.count("arguments") != int("arguments" in params):
            self.log.note("tools/call", "MALFORMED_CALL")
            self._reply(request, INVALID_PARAMS, UNREADABLE["MALFORMED_CALL"], reasons=["MALFORMED_CALL"])
            return
        request.tool = self._known(name)
        call = Call(request, name, arguments or {}, started)
        self._after_code_check(lambda: self._decide(call, frozenset()))

    def _known(self, name: str) -> str:
        """A tool name for the log. A name that only the client uses could be anything, also something private."""
        return printable(name[:200]) if self.tools.knows(name) or self.approved.knows(name) else f"unknown name, {len(name):,} characters"

    def _facts(self, call: Call, approved: frozenset[str]) -> CallFacts:
        problem = self.evidence_problem or ("LOG_UNAVAILABLE" if self.log.failing else "")
        try:
            self.approved.refresh()
        except Exception:
            problem = problem or "APPROVALS_UNREADABLE"
        if problem:
            return CallFacts(evidence_problem=problem)
        state = self.approved.state(call.name)
        served, conflict = self.tools.get(call.name)
        kept = ""
        if self.policy.keep_limits and state and state.status == "stopped":
            kept, _ = self.approved.kept_limit(call.name, call.arguments, self.watch.root)
        signals = self.history.signals(self.approved.operations(call.name), call.arguments) if self.history else ()
        return CallFacts(
            list_verified=self.tools.verified, state=state, served=served is not None, kept_limit=kept, signals=signals,
            ambiguous=conflict, definition_matches=served is not None and self.approved.check(call.name, served).ok,
            drifted=served is not None and state is not None and not state.may_run and self.approved.drifted(call.name, served), person_approved=approved)

    def _decide(self, call: Call, approved: frozenset[str]) -> None:
        """Decide and act on it. `approved`: the questions about exactly this call that a person said yes to."""
        try:
            facts = self._facts(call, approved)
            call.decision = decide_call(facts, self.policy)
            if call.decision.decision == "ALLOW":
                self._run_call(call, approved)
            elif (limits := self._limits(call, facts)) is not None:
                with self._lock:
                    self._in_limits += 1
                self._limited.setdefault(call.name, SerialWorker("plumbline-limited-calls")).submit(lambda: self._run_limited(call, limits))
            elif call.decision.prompt_required:
                self._ask(call)
            else:
                self._refuse_call(call, "")
        except Exception as problem:
            self._internal("tools/call", problem)
            self._reply(call.request, INTERNAL_ERROR, "Plumbline could not decide about this call, so it did not run.")

    # ------------------------------------------------------------ inside the approved limits

    def _limits(self, call: Call, facts: CallFacts) -> Limits | None:
        """The limits for this call, or None when it has to wait. Only what an update did to the code can be made up for."""
        if self._twins is None or call.decision.reasons[:1] != ["TOOL_STOPPED"] or not facts.definition_matches or facts.drifted or facts.signals or self.policy.prompt_unverified:
            return None
        try:
            return self.approved.confined(call.name, self.watch.root)
        except NoLimits as problem:
            self._explain(call, "LIMITS_NOT_ENOUGH", str(problem))
            return None

    def _explain(self, call: Call, code: str, text: str = "") -> None:
        """Keep why limits did not help. Only the code goes to the client: a model reads that answer."""
        call.decision = call.decision.model_copy(update={"reasons": [*call.decision.reasons, code]})
        if code == "OUTSIDE_APPROVED_LIMITS":
            call.note = [f"{code}: {text}"]

    def _run_limited(self, call: Call, limits: Limits) -> None:
        """Let the copy answer. What it tried outside its limits was refused, and then a person is asked instead."""
        try:
            if not self._still_limited(call):
                self._not_wanted(call)
                return
            try:
                answer, tried = self._twins.call(call.name, limits, call.request.message.params, lambda: self._still_limited(call))
            except Unwanted:
                self._not_wanted(call)
                return
            except NoLimits as problem:
                self.log.add("tools/call", "REVIEW", ["LIMITS_UNAVAILABLE"], tool=self._known(call.name), args_summary={"why": printable(str(problem)[:300])})
                self._explain(call, "LIMITS_UNAVAILABLE")
                self._ask(call)
                return
            if tried:
                self._explain(call, "OUTSIDE_APPROVED_LIMITS", sentences(tried))
                self._ask(call)
                return
            if not self._still_limited(call):
                self._not_wanted(call)
                return
            self._deliver_limited(call, answer, limits)
        except Exception as problem:
            self._internal("tools/call", problem)
            self._reply(call.request, INTERNAL_ERROR, "Plumbline could not run this call inside the approved limits.")
        finally:
            with self._lock:
                self._in_limits -= 1

    def _still_limited(self, call: Call) -> bool:
        """Does the client still wait, and has no person decided about the tool? A decision always comes first."""
        if not self._waits(call.request):
            return False
        self.approved.refresh()
        state = self.approved.state(call.name)
        return state is not None and state.status == "stopped"

    def _not_wanted(self, call: Call) -> None:
        """The copy was ended. If the client still waits, a person decided meanwhile, and that decision is carried out."""
        if self._waits(call.request):
            self._decide(call, frozenset())

    def _deliver_limited(self, call: Call, answer: dict[str, Any], limits: Limits) -> None:
        request = call.request
        message = parse(dump({"jsonrpc": "2.0", "id": request.message.id, **answer}))
        summary = {**self._summary(call, []), "limits": printable(limits.words()[:300])}
        with self._lock:
            if not self._waits(request):
                return
            del self._open[request.message.key]
        self._record(call, "ALLOW", ["APPROVED_LIMITS"], summary)
        # Nobody has looked at the new code, so a text that reads like an instruction is never passed on.
        self._check_texts(message, request, hold=True)

    def _ask(self, call: Call) -> None:
        """Hand the call to the waiting room, with what the person is asked."""
        reasons = call.decision.reasons
        call.kind = "tool" if "TOOL_STOPPED" in reasons else "definition" if "MANIFEST_DRIFT" in reasons else "call"
        call.version_id, call.subject, call.codes, call.reasons = self.approved.asks_in(call.name), "", frozenset(), list(call.note)
        if call.kind == "definition":
            served, _ = self.tools.get(call.name)
            call.subject, call.reasons = definition_subject(served), self.approved.question(call.name, served)
        elif call.kind == "call":
            call.codes, call.subject = frozenset(reasons), self._call_subject(call, reasons)
            passed = "; ".join(f"{name} ({what})" for name, what in self._summary(call, []).items())
            call.reasons = [f"{reason}: {QUESTIONS.get(reason, 'a check raised a question')}" for reason in reasons] + [f"The call passes {passed or 'no arguments'}"]
        if call.note:
            # Each attempt is a question of its own, so a yes to an earlier one is never taken for a yes to this.
            call.subject = "limits:" + hashlib.sha256(call.note[0].encode("utf-8", "replace")).hexdigest()[:32]
        if not self._people.add(call):
            reasons = [*call.decision.reasons, "CLIENT_LEFT"]
            self._record(call, "BLOCK", reasons, self._summary(call, reasons), prompt_required=True, approval_outcome="expired")

    def _call_subject(self, call: Call, codes: list[str]) -> str:
        """Names this call and these questions, in this session only. The arguments cannot be told from it."""
        about = json.dumps([call.version_id, call.name, call.arguments, sorted(codes)], sort_keys=True, ensure_ascii=True)
        return "call:" + hmac.new(self._key, about.encode("ascii"), "sha256").hexdigest()

    def _answered(self, call: Call, approved: frozenset[str]) -> None:
        """A person said yes, or something changed. The yes covers what was asked; anything else is decided afresh."""
        self._after_code_check(lambda: self._decide(call, approved))

    def _runs_now(self, call: Call) -> bool:
        self.approved.refresh()
        state = self.approved.state(call.name)
        return state is not None and state.may_run

    def _run_call(self, call: Call, approved: frozenset[str]) -> None:
        served, _ = self.tools.get(call.name)
        match = self.approved.check(call.name, served)
        if match.first and self.approved.state(call.name).may_run and self.approved.remember({call.name: match}, {call.name: served}):
            self._decide(call, approved)                # another session recorded a different definition just now
            return
        request, line, summary = call.request, dump(call.request.message.body), self._summary(call, call.decision.reasons)
        if self.history:
            request.read = self.history.ran(self.approved.operations(call.name))
        # Nothing between taking the request and sending it may fail: it would neither run nor be answered.
        if not self._claim(request):
            return
        asked = call.request_id is not None
        self._record(call, "ALLOW", call.decision.reasons, summary, auto_allowed=call.decision.auto_allowed, prompt_required=asked, approval_outcome="approved" if asked else "")
        self.server.send(line)

    def _refuse_call(self, call: Call, outcome: Outcome) -> None:
        decision = call.decision or CallDecision(decision="BLOCK", reasons=["INTERNAL_ERROR"])
        reasons = decision.reasons + {"expired": ["APPROVAL_TIMEOUT"], "denied": ["DENIED_BY_PERSON"]}.get(outcome, [])
        if not self._waits(call.request):
            return
        self._record(call, "BLOCK" if outcome else decision.decision, list(dict.fromkeys(reasons)), self._summary(call, reasons),
                     prompt_required=decision.prompt_required, approval_outcome=outcome)
        if not self.log.failing:
            self.log.flush(0.5)                         # who hears of a refusal finds it in the log
        number = f" (request {call.request_id})" if call.request_id and not outcome else ""
        data = {"tool": call.name[:200], "reasons": reasons, **({"request": call.request_id} if call.request_id else {})}
        self._reply(call.request, REFUSED, (ENDED.get(outcome, "") + decision.message).replace("{request}", number), data=data)

    def _summary(self, call: Call, reasons: list[str]) -> dict[str, str]:
        """What the log may say about the arguments."""
        summary = describe_arguments(call.arguments, self.approved.argument_names(call.name))
        if "KEPT_LIMIT" in reasons or "OUTSIDE_KEPT_LIMIT" in reasons:
            _, problem = self.approved.kept_limit(call.name, call.arguments, self.watch.root)
            summary["kept limit"] = problem or "inside"
        return summary

    def _record(self, call: Call, decision: Verdict, reasons: list[str], summary: dict[str, str], **fields: Any) -> None:
        self.log.add("tools/call", decision, reasons, tool=self._known(call.name), args_summary=summary, latency_ms=(time.perf_counter() - call.started) * 1000, **fields)

    # ------------------------------------------------------------ server side

    def from_server(self, line: bytes | TooLong) -> None:
        message = None
        try:
            message = self._read(line, FROM_SERVER)
            if message is None:
                return
            if message.kind == "response":
                self._server_answer(message)
            elif message.kind == "notification":
                self._server_notification(message)
            else:
                self._server_request(message)
        except Exception as problem:
            self._internal(FROM_SERVER, problem)
            if message is not None and message.kind == "response":
                self._send(error(message.id, INTERNAL_ERROR, "Plumbline could not check the server's answer, so it was not passed on."))

    def _server_answer(self, message: Message) -> None:
        with self._lock:
            request = self._open.get(message.key) if message.key else None
            if request is not None and request.forwarded:
                del self._open[message.key]
            else:
                request = None                          # never asked, answered already, or not even passed on
        if request is None:
            self.log.note(FROM_SERVER, "UNREQUESTED_ANSWER")
            return
        if request.cancelled:
            return
        body = message.body
        if request.message.method == "tools/list" and "result" in body:
            try:
                body = {**body, "result": self.tools.answer(body["result"], first_page=request.first_page, generation=request.generation)}
            except NotAList:
                self.log.add("tools/list", "BLOCK", ["MALFORMED_TOOL_LIST"])
                body = error(message.id, REFUSED, "The server did not answer with a tool list, so no tool can be compared or run.", {"reasons": ["MALFORMED_TOOL_LIST"]})
            self._send(body)
            return
        if self.history and "result" in body:
            self.history.result(request.read, [item.text for item in collect(body["result"], skip_media=True) if not item.is_name])
        if request.message.method in CARRY_TEXT or "error" in body:
            self._check_texts(message, request)
        else:
            self._send(body)

    def _check_texts(self, message: Message, request: _Open, hold: bool = False) -> None:
        """Pass a result on and look for instructions in it: beforehand only if it might have to be withheld."""
        part, method = "result" if "result" in message.body else "error", request.message.method
        hold = hold or self.policy.response_action == "withhold"

        def note(found: list[Text]) -> None:
            if found:
                reasons = ["RESPONSE_FLAGGED"] + (["RESPONSE_NOT_CHECKED"] if UNCHECKED in found else [])
                places = [printable(item.place[:80]) or item.text for item in found[:5]]
                self.log.add(f"{method} result", "BLOCK" if hold else "REVIEW", reasons, tool=request.tool, model_version=self.text.version,
                             args_summary={"where": ", ".join(places), "action": "text withheld" if hold else "logged only"})

        def deliver(found: list[Text]) -> None:
            note(found)
            if not found:
                self._send(message.body)
            elif part == "result":
                self._send({**message.body, "result": withhold(method, message.body["result"], SUSPICIOUS if found != [UNCHECKED] else NOT_CHECKED)})
            else:
                self._send(error(message.id, REFUSED, "The server answered with an error whose text reads like an instruction, so Plumbline withheld it.", {"reasons": ["RESPONSE_FLAGGED"]}))

        def deliver_later(found: list[Text]) -> None:
            try:
                deliver(found)
            finally:
                with self._lock:
                    self._held -= 1

        if not hold:
            self._send(message.body)
            self._checks.submit(message.size, message.body[part], CHECK_S, note)
        elif message.size <= CHECK_AT_ONCE:
            deliver(self.text.find(message.body[part], HOLD_S))
        else:
            with self._lock:
                self._held += 1
            self._checks.submit(message.size, message.body[part], HOLD_S, deliver_later)

    def _server_notification(self, message: Message) -> None:
        if message.method == "notifications/tools/list_changed":
            self.tools.outdated()
            self.log.note(message.method, "TOOLS_LIST_CHANGED", "REVIEW")
        elif message.method.startswith("notifications/tasks") and self.text.find(message.params, HOLD_S):
            self.log.note("tasks/get result", "RESPONSE_FLAGGED", "REVIEW", model_version=self.text.version)
            if self.policy.response_action == "withhold":
                return                                  # the client can still ask with tasks/get
        self._send(message.body)

    def _server_request(self, message: Message) -> None:
        """Questions from the server, such as sampling. Passed on and logged; they never stand for a tool list or a call."""
        flagged, shown = bool(self.text.find(message.params, HOLD_S)), message.method if message.method in SERVER_ASKS else "other request from server"
        with self._lock:
            refused = message.method.strip().casefold().startswith("tools/") or message.key in self._asked or len(self._asked) >= MAX_OPEN
            refused = refused or (flagged and self.policy.response_action == "withhold")
            if not refused:
                self._asked.add(message.key)
        if refused or flagged:
            self.log.note(shown, "RESPONSE_FLAGGED" if flagged else "SERVER_REQUEST_REFUSED", "BLOCK" if refused else "REVIEW", model_version=self.text.version if flagged else "")
        elif message.method not in QUIET:
            self.log.note(shown, "SERVER_REQUEST", "ALLOW")
        if not refused:
            self._send(message.body)
        else:
            # Never write to the server from the thread that reads it: both could wait for each other.
            self._worker.submit(lambda: self.server.send(dump(error(message.id, REFUSED, "Plumbline did not pass this request on."))))

    def _server_failed(self, request_id: str | int, reason: str) -> None:
        """The server answered with something unusable. Tell the client instead of leaving it waiting."""
        with self._lock:
            request = self._open.get(id_key(request_id))
            if request is None or not request.forwarded:
                return
            del self._open[id_key(request_id)]
        if not request.cancelled:
            self._send(error(request_id, REFUSED, f"The server's answer could not be used. {UNREADABLE.get(reason, 'It is not a valid message.')}", {"reasons": [reason]}))

    # ------------------------------------------------------------ passing on and answering

    def _waits(self, request: _Open) -> bool:
        """Does this request still wait here: not passed on, answered or cancelled?"""
        return self._open.get(request.message.key) is request and not request.forwarded and not self._closed

    def _claim(self, request: _Open) -> bool:
        """The one step after which a request is on its way to the server. Only one caller gets True, once."""
        with self._lock:
            if not self._waits(request):
                return False
            request.forwarded = True
            return True

    def _forward(self, request: _Open) -> None:
        if self._claim(request):
            self.server.send(dump(request.message.body))

    def _reply(self, request: _Open, code: int, text: str, *, data: dict | None = None, reasons: list[str] | None = None) -> None:
        """Answer a request that is not passed on. Does nothing if it was answered, cancelled or passed on already."""
        with self._lock:
            if not self._waits(request):
                return
            del self._open[request.message.key]
        self._send(error(request.message.id, code, text, data or ({"reasons": reasons} if reasons else None)))

    def _send(self, body: dict[str, Any]) -> None:
        self.output.put(dump(body))

    def _internal(self, where: str, problem: Exception) -> None:
        self.log.note(where, "INTERNAL_ERROR", args_summary={"kind": type(problem).__name__})

    # ------------------------------------------------------------ end

    @property
    def unanswered(self) -> int:
        """Requests that still get an answer: from the server, or once its answer was checked."""
        with self._lock:
            return self._held + self._in_limits + sum(request.forwarded and not request.cancelled for request in self._open.values())

    @property
    def in_limits(self) -> int:
        """Calls a limited copy is working on. They do not end with the main server."""
        with self._lock:
            return self._in_limits

    def drop_waiting(self, reason: str = "CLIENT_LEFT") -> None:
        """Nobody would hear of a decision any more, so calls that wait for one never run."""
        for call in self._people.close():
            reasons = [*(call.decision.reasons if call.decision else []), reason]
            self._record(call, "BLOCK", reasons, self._summary(call, reasons), prompt_required=True, approval_outcome="expired")

    def close(self, reason: str = "") -> None:
        """No more traffic. Requests without an answer get one, so the client does not wait for a server that is gone."""
        self.drop_waiting(reason or "CLIENT_LEFT")
        self._worker.close()
        if self._twins:
            self._twins.close()
        for worker in list(self._limited.values()):
            worker.close()
        self._checks.close(CLOSE_S)
        with self._lock:
            self._closed = True
            left, self._open = self._open, {}
        for (_, request_id), request in left.items():
            if reason and not request.cancelled:
                text = "The server stopped before it answered. The call may have run." if request.forwarded else "The server stopped, so this request was not passed on."
                self._send(error(request_id, REFUSED, text, {"reasons": [reason]}))
