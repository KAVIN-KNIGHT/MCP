"""The decision for one tool call, as a pure function over plain data.

No database, clock, network or model is used here, so every combination can be tested and experiments can replay it.
Hard stops come first. Signals from models and from the session can add a question for a person; they are never read
where a stop is decided, so they cannot turn a stop into a run.
"""
import re
from dataclasses import dataclass
from typing import Literal

from plumbline.common.schemas import CallDecision, Grade, PolicyConfig, ToolState

# What an update did, in the words of the refusal the client gets. Free text from a server never goes into it, because
# the client may show the refusal to a model.
CHANGES = {
    "NEW_REACH": "one of its arguments now reaches further",
    "CHECK_REMOVED": "a safety check was removed",
    "CHECK_CHANGED": "a safety check was changed",
    "NEW_OPERATION": "it does something it did not do before",
    "NEW_TARGET": "it uses a new fixed file, command or address",
    "NEW_UNKNOWN_CALL": "one of its arguments goes to a call Plumbline does not know",
    "CALL_CHANGED": "it calls something else than before, or with other settings",
    "EVIDENCE_LOST": "something that could be checked before cannot be checked now",
    "NOT_FOLLOWED": "its code changed and could not be followed",
    "CLAIM_VIOLATED": "its code contradicts what it says about itself",
    "NEW_TEXT": "its code contains new text that reads like an instruction",
    "DEFINITION_CHANGED": "its description or arguments changed",
    "SCHEMA_WIDENED": "it accepts more input than before",
    "TOOL_ADDED": "it is new and nobody approved it",
    "STARTUP_CHANGED": "the server's start-up code changed",
    "DEPENDENCY_CHANGED": "the server's dependencies changed",
    "UNREAD_FILE_CHANGED": "a file that can run but cannot be read as code changed",
}
QUESTIONS = {
    "NOT_VERIFIED_READ_ONLY": "it is not confirmed that this tool only reads",
    "READ_THEN_SEND": "an earlier call read files or secrets, and this one sends data to the network",
    "RESULT_TEXT_IN_ARGUMENTS": "this call contains text from an earlier result",
}
HARD_STOPS = {
    "PIN_NOT_VERIFIED": "Call blocked until tools/list verifies the pin. Request tools/list first, then call again.",
    "UNKNOWN_TOOL": "Changed or unpinned tool quarantined. The approved version of this server has no such tool.",
    "DUPLICATE_TOOL": "The server lists this name with two different definitions, so it is not clear what would run.",
    "TOOL_NOT_LISTED": "Changed or unpinned tool quarantined. The server does not list this tool now.",
    "DENIED_BY_PERSON": "A person denied this tool. It stays off until that decision is changed in Plumbline.",
    "SOURCE_UNREADABLE": "The server's code changed and can no longer be checked, so no tool may run. Restart the server once its code is complete.",
    "SOURCE_CHANGED_DURING_START": "A code file was written while the server started, so it is not known which code it runs. Restart the server.",
    "APPROVALS_UNREADABLE": "Plumbline cannot read its approvals, so no tool may run.",
    "LOG_UNAVAILABLE": "Plumbline cannot write its log, so no tool may run.",
}
# A model reads this. It must send the question to the person, not invite the caller to approve its own call.
ASK = "Tell the user to review it in Plumbline{request}. Only the user may decide. Do not look for another way to do the same thing."
_CODE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")


@dataclass(frozen=True)
class CallFacts:
    """Everything the decision depends on."""
    request_problem: str = ""        # the request is malformed or tries to get around the checks
    evidence_problem: str = ""       # code, approvals or the log cannot be relied on right now
    list_verified: bool = False      # tools/list was answered and compared since the last change
    state: ToolState | None = None   # None: the approved version has no such tool
    served: bool = False             # the server lists this tool now
    ambiguous: bool = False          # it lists the name with more than one definition
    definition_matches: bool = False # its definition is one that the scan or an earlier approved run recorded
    drifted: bool = False            # its definition differs from the last approved one
    kept_limit: Literal["", "inside", "outside"] = ""
    signals: tuple[str, ...] = ()    # model scores, session correlation: only ever add a question
    person_approved: frozenset[str] = frozenset()   # the questions about this very call that a person said yes to


def decide_call(facts: CallFacts, policy: PolicyConfig) -> CallDecision:
    """ALLOW runs the call. REVIEW and BLOCK do not; `prompt_required` says whether a person can still allow it."""
    for problem in (facts.request_problem, facts.evidence_problem):
        if problem:
            return _stop(problem)
    if not facts.list_verified:
        return _stop("PIN_NOT_VERIFIED")
    state = facts.state
    if state is None:
        return _stop("UNKNOWN_TOOL")
    if state.status == "denied":
        # No new question: a caller that keeps trying must not be able to wear a person down.
        return _stop("DENIED_BY_PERSON")
    if not facts.served:
        return _stop("TOOL_NOT_LISTED")
    if facts.ambiguous:
        return _stop("DUPLICATE_TOOL")

    if state.may_run and not facts.definition_matches:
        return CallDecision(decision="BLOCK", reasons=["MANIFEST_DRIFT"], prompt_required=True,
                            message=f"Plumbline stopped this tool: the server describes it differently from the version that was approved. {ASK}")
    if state.may_run:
        reasons = ["PIN_MATCH"] + (["APPROVAL_CARRIED_OVER"] if state.status == "carried" else [])
    elif policy.keep_limits and facts.kept_limit == "inside" and facts.definition_matches:
        reasons = ["KEPT_LIMIT"]
    else:
        reasons = ["TOOL_STOPPED", *codes(state.reasons)]
        reasons += ["MANIFEST_DRIFT"] if facts.drifted or not facts.definition_matches else []
        reasons += ["OUTSIDE_KEPT_LIMIT"] if policy.keep_limits and facts.kept_limit == "outside" else []
        return CallDecision(decision="REVIEW" if state.grade == "REVIEW" else "BLOCK", reasons=list(dict.fromkeys(reasons)),
                            prompt_required=True, message=f"Plumbline stopped this tool: {stop_reason(state)}. {ASK}")

    questions = list(facts.signals)
    if policy.prompt_unverified and not state.verified_read_only:
        questions.append("NOT_VERIFIED_READ_ONLY")
    if set(questions) - facts.person_approved:
        words = " and ".join(QUESTIONS.get(question, "a check raised a question") for question in dict.fromkeys(questions))
        return CallDecision(decision="REVIEW", reasons=questions, prompt_required=True,
                            message=f"This call needs a person's approval: {words}. {ASK}")
    auto = state.may_run and state.verified_read_only and not questions
    return CallDecision(decision="ALLOW", reasons=reasons + (["VERIFIED_READONLY"] if auto else []) + questions, auto_allowed=auto)


def _stop(problem: str) -> CallDecision:
    return CallDecision(decision="BLOCK", reasons=[problem], message=HARD_STOPS.get(problem, "Plumbline refused this request."))


def codes(reasons: list[str]) -> list[str]:
    """The stable codes in a list of reasons, without the free text around them."""
    return list(dict.fromkeys(match.group() for reason in reasons if (match := _CODE.match(reason.strip()))))


def stop_reason(state: ToolState) -> str:
    """Why a tool is stopped, in words that are safe to show to a client."""
    known = [CHANGES[code] for code in codes(state.reasons) if code in CHANGES]
    if known:
        return " and ".join(known[:2])
    if state.approved_version is None and state.grade is None:
        return "nobody approved it yet"
    return "an update gave it more reach or dropped a check" if state.grade == "BLOCK" else "an update changed it in a way that needs a decision"


def worst(states: list[ToolState | None]) -> ToolState | None:
    """The state to use when the running process may contain code of more than one version."""
    known = [state for state in states if state is not None]
    if not known or len(known) < len(states):
        return None
    order = ("denied", "stopped", "carried", "approved")
    chosen = min(known, key=lambda state: (order.index(state.status), _severity(state.grade)))
    return chosen.model_copy(update={"verified_read_only": all(state.verified_read_only for state in known)})


def _severity(grade: Grade | None) -> int:
    return {"BLOCK": 0, "REVIEW": 1}.get(grade or "", 2)
