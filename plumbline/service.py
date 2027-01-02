"""Which tools may run in which version of a server. Command line, proxy, dashboard and experiments all ask here.

Every tool is compared with the version a person last approved for it, so many small updates cannot add up unnoticed.
"approved" and "carried" say that a person accepted this code, or code in which no relevant difference was found.
They do not say that a tool is safe. Nothing here runs server code.
"""
import re
import warnings
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import get_args

from plumbline.common.protocols import TextScorer
from plumbline.common.schemas import (
    ApprovalRequest, CapabilityProfile, Finding, Grade, RequestKind, ScanReport, ToolApproval, ToolDiff, ToolProfile, ToolState, UpdateDiffReport,
    VersionRecord,
)
from plumbline.static.scanner import scan_server
from plumbline.store.errors import (
    AlreadyDecided, BlockedByScan, InvalidInput, NothingApproved, NotShownCompletely, PlumblineError, QuestionArrived, ScanFailed, StoreError, UnknownRequest,
    UnknownTool, UnknownVersion,
)
from plumbline.store.interface import Storage, StoredComparison
from plumbline.store.ledger import WHOLE_SERVER, Ledger
from plumbline.store.redact import without_secrets
from plumbline.update.compare import Baseline, compare_update

__all__ = [
    "WHOLE_SERVER", "PlumblineService", "AlreadyDecided", "BlockedByScan", "InvalidInput", "NothingApproved", "NotShownCompletely", "PlumblineError",
    "QuestionArrived", "ScanFailed", "StoreError", "UnknownRequest", "UnknownTool", "UnknownVersion", "shipped_text_scorer",
]

NAMED_DESPITE_BLOCK = "Named although the scan verdict is BLOCK."
# What the proxy writes into a question when a part of it did not fit.
_CUT = re.compile(r"\([\d,]+ more characters?\)|[\d,]+ more parts? (?:is|are) not shown")
_RANK: dict[Grade, int] = {"COSMETIC": 0, "REVIEW": 1, "BLOCK": 2}


class PlumblineService:
    """Implements plumbline.common.protocols.Service on top of any store.

    The pseudo-tool "*" (WHOLE_SERVER) stands for start-up code and dependencies. They run before any tool, so a change
    there stops every tool of the version until a person approves "*", or approves the tool itself. Once "*" is denied, no
    tool of that version runs until "*" is approved.
    """

    def __init__(self, store: Storage, *, scan: Callable[..., tuple[ScanReport, CapabilityProfile, list[dict]]] = scan_server,
                 compare: Callable[..., UpdateDiffReport] = compare_update, text_scorer: TextScorer | None = None):
        self.store = store
        self._scan, self._compare, self._scorer = scan, compare, text_scorer
        self._known: dict[tuple[str, int], tuple[tuple, dict[str, ToolState]]] = {}

    @classmethod
    def open(cls, path: str | Path, **options) -> "PlumblineService":
        """A service on the SQLite store at `path` with the shipped text model. Every command uses this, so all of them agree."""
        from plumbline.store.db import Store
        if "text_scorer" not in options:
            options["text_scorer"] = shipped_text_scorer()
        return cls(Store(path), **options)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "PlumblineService":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # ------------------------------------------------------------ versions

    def register(self, source: str | Path, server_id: str | None = None) -> tuple[VersionRecord, ScanReport, CapabilityProfile]:
        """Scan a source and keep it as a version. An unchanged source gives the version it already has."""
        if server_id is not None:
            _name("server id", server_id)
        try:
            report, profile, manifest = self._scan(source, server_id)
        except PlumblineError:
            raise
        except Exception as error:      # the source is not trusted, so whatever it provokes has to end here
            raise ScanFailed(f"Could not scan {source}: {str(error) or type(error).__name__}") from error
        _name("server id", profile.server_id)
        if WHOLE_SERVER in [tool.name for tool in profile.tools]:
            raise ScanFailed(f'This server has a tool called "{WHOLE_SERVER}". Plumbline uses that name for the whole server, so it cannot tell the two apart.')
        try:
            record = self.store.add_version(report, profile, manifest, Path(source).resolve())
        except PlumblineError:
            raise
        except ValueError as error:     # for example text that is not valid Unicode
            raise ScanFailed(f"Could not store the scan of {source}: {error}") from error
        where = record.server_id, record.version_id
        return record, self.store.report(*where), self.store.profile(*where)

    def version(self, server_id: str, version_id: int | None = None) -> VersionRecord | None:
        """One version, or the newest one in which an approval still stands."""
        wanted = self.store.ledger(server_id).newest_approved() if version_id is None else version_id
        return None if wanted is None else self.store.version(server_id, wanted)

    def version_for_source(self, server_id: str, source_hash: str) -> VersionRecord | None:
        return self.store.version_for_source(server_id, source_hash)

    def profile(self, server_id: str, version_id: int) -> CapabilityProfile | None:
        return self.store.profile(server_id, version_id)

    def manifest(self, server_id: str, version_id: int) -> list[dict]:
        """Tool definitions found by the scan. What the running server answers can differ; see Storage.served_manifest."""
        self._version(server_id, version_id)
        return self.store.manifest(server_id, version_id) or []

    # ------------------------------------------------------------ updates

    def assess(self, server_id: str, source: str | Path) -> UpdateDiffReport:
        """Register an update and compare every tool with the version a person last approved for it."""
        _name("server id", server_id)
        if self.store.ledger(server_id).newest_approved() is None:
            raise NothingApproved(f"No version of {server_id} is approved, so there is nothing to compare an update with. Approve a version first.")
        record, _, _ = self.register(source, server_id)
        comparison = self._comparison(record, self.store.ledger(server_id))
        if comparison is None:
            raise NothingApproved(f"No tool of {server_id} is approved any more, so there is nothing to compare version {record.version_id} with.")
        return comparison.report

    def diff(self, server_id: str, version_id: int) -> UpdateDiffReport | None:
        """The comparison this version's states rest on. None if it was never compared with an approved version."""
        record = self._version(server_id, version_id)
        stored = self.store.comparison(server_id, version_id)
        current = self._comparison(record, self.store.ledger(server_id)) if stored else None
        found = current or stored
        return found.report if found else None

    # ------------------------------------------------------------ what may run

    def states(self, server_id: str, version_id: int) -> dict[str, ToolState]:
        """What may run in this version. A tool that is not in the answer may not run.

        Asking again is cheap: the answer is only worked out again after something changed in the store.
        """
        return {name: _copy(state) for name, state in self._states(server_id, version_id).items()}

    def state(self, server_id: str, version_id: int, tool: str) -> ToolState | None:
        """One entry of states()."""
        found = self._states(server_id, version_id).get(tool)
        return _copy(found) if found else None

    def server_state(self, server_id: str, version_id: int) -> ToolState:
        """The same answer for start-up code and dependencies. "stopped": tools are waiting for a decision about "*"."""
        record, ledger = self._version(server_id, version_id), self.store.ledger(server_id)
        decision = ledger.decision(WHOLE_SERVER, version_id)
        findings, baseline = self._server_level(record, ledger)
        reasons, grade = _reasons(findings), _worst(findings) if findings else None
        if decision:
            approved = decision.decision == "approved"
            return ToolState(tool=WHOLE_SERVER, status=decision.decision, grade=None if approved else grade, reasons=[] if approved else [_denied(decision)],
                             approved_version=version_id if approved else baseline)
        waiting = bool(findings) or baseline is None
        return ToolState(tool=WHOLE_SERVER, status="stopped" if waiting else "carried", grade=grade or ("REVIEW" if waiting else "COSMETIC"),
                         reasons=reasons or (["TOOL_ADDED: Nobody has approved the start-up code and dependencies of this server yet."] if waiting else []), approved_version=baseline)

    def _states(self, server_id: str, version_id: int) -> dict[str, ToolState]:
        _number(version_id)
        key, mark = (server_id, version_id), self.store.state_mark(server_id)
        known = self._known.get(key)
        if known is None or known[0] != mark:
            # The mark from before the work is kept, so a decision that arrives meanwhile is noticed at the next question.
            known = self._known[key] = (mark, self._judge(self._version(server_id, version_id)))
        return known[1]

    def _judge(self, record: VersionRecord) -> dict[str, ToolState]:
        ledger, profile = self.store.ledger(record.server_id), self.store.profile(record.server_id, record.version_id)
        names = self._tools(record, profile)
        if all(ledger.decision(name, record.version_id) for name in names):
            comparison = self.store.comparison(record.server_id, record.version_id)
        else:
            comparison = self._comparison(record, ledger)
        report = comparison.report if comparison else self.first_look(record.server_id, record.version_id)
        whole_approved = record.version_id in ledger.approvals(WHOLE_SERVER)
        states = {}
        for name in names:
            state = ToolState(tool=name, status="stopped", verified_read_only=_read_only(profile.tool(name) if profile else None))
            decision, diff = ledger.decision(name, record.version_id), report.tool(name) if report else None
            if decision and decision.decision == "approved":
                state.status, state.approved_version = "approved", record.version_id
            elif decision:
                state.status, state.approved_version = "denied", _newest(ledger.approvals(name))
                state.grade, state.reasons = diff.grade if diff else None, [_denied(decision)]
            elif diff is None:
                state.grade, state.approved_version = "REVIEW", _newest(ledger.approvals(name))
                state.reasons = ["EVIDENCE_LOST: No scan of this version is stored, so nothing is known about this tool."]
            else:
                around = _serious(comparison.server_level.get(comparison.basis["server"].get(name), [])) if comparison and not whole_approved else []
                state.approved_version = comparison.basis["tools"].get(name) if comparison else None
                if diff.grade == "COSMETIC" and not around and state.approved_version is not None:
                    state.status, state.grade, state.reasons = "carried", "COSMETIC", _reasons(diff.findings)
                else:
                    state.grade = max(diff.grade, _worst(around), "REVIEW", key=_RANK.__getitem__)
                    state.reasons = _reasons([*_serious(diff.findings), *around])
                    # A kept limit covers one argument. It says nothing about changed start-up code.
                    state.kept_limits = [] if around else diff.kept_limits
            states[name] = state
        return states

    def _server_level(self, record: VersionRecord, ledger: Ledger) -> tuple[list[Finding], int | None]:
        """Findings about the server that hold tools back, or would without a decision, and the version last accepted."""
        comparison = self._comparison(record, ledger)
        if comparison is None:
            return [], None
        names = self._tools(record, self.store.profile(record.server_id, record.version_id))
        versions = {comparison.basis["server"][name] for name in names if name in comparison.basis["server"]} or {comparison.report.from_version}
        return _unique(finding for version in sorted(versions) for finding in _serious(comparison.server_level.get(version, []))), max(versions)

    def first_look(self, server_id: str, version_id: int) -> UpdateDiffReport | None:
        """Grades and findings for every tool as if nobody had approved anything, for a first approval.

        Nothing is compared and nothing is stored, so the findings about the server as a whole mean nothing here.
        None if no scan of this version is stored.
        """
        record = self._version(server_id, version_id)
        profile = self.store.profile(server_id, version_id)
        if profile is None:
            return None
        manifest = self.store.manifest(server_id, version_id) or []
        report = self._compare({}, Baseline(None, _empty(record), []), profile, manifest, to_version=version_id, text_scorer=self._scorer)
        return report.model_copy(update={"server_findings": []})

    # ------------------------------------------------------------ comparisons with approved versions

    def _comparison(self, record: VersionRecord, ledger: Ledger) -> StoredComparison | None:
        """The comparison of a version with what is approved now, from the store when nothing relevant changed."""
        basis = self._basis(record, ledger)
        if not (basis["tools"] or basis.get("whole")) or basis["analysis"] is None:
            return None
        where, scorer = (record.server_id, record.version_id), self._scorer.version if self._scorer else ""
        stored = self.store.comparison(*where, basis, scorer=scorer)
        if stored is None:
            self.store.save_comparison(*where, self._compare_with(record, basis), scorer=scorer)
            stored = self.store.comparison(*where, basis, scorer=scorer)      # another process may have been first
        return stored

    def _basis(self, record: VersionRecord, ledger: Ledger) -> dict:
        """The approved version to compare each tool with, and the version whose start-up code was last accepted for it."""
        here = record.version_id
        previous = self.store.comparison(record.server_id, here)
        was_tools, was_server = (previous.basis["tools"], previous.basis["server"]) if previous else ({}, {})
        whole = {version: order for version, order in ledger.approvals(WHOLE_SERVER).items() if version != here}
        tools: dict[str, int] = {}
        server: dict[str, int] = {}
        for name in ledger.tools():
            approvals, decision = ledger.approvals(name), ledger.decision(name, here)
            if decision and previous:
                # Decided. The comparison stays the one the person saw.
                if name in was_tools:
                    tools[name], server[name] = was_tools[name], was_server[name]
            elif decision and decision.decision == "approved":
                tools[name] = server[name] = here
            elif approvals:
                accepted = {version: max(whole.get(version, -1), approvals.get(version, -1)) for version in {*whole, *approvals}}
                diff = previous.report.tool(name) if previous else None
                same_tool = diff is not None and diff.grade == "COSMETIC"
                same_server = previous is not None and not _serious(previous.server_level.get(was_server.get(name), []))
                tools[name] = _still_valid(here, was_tools.get(name), approvals, same_tool)
                server[name] = _still_valid(here, was_server.get(name), accepted, same_server)
        # Only the server around the tools was ever approved: then that is all there is to compare.
        only = {} if tools else {"whole": _newest(whole) or _newest(ledger.approvals(WHOLE_SERVER))}
        return {"analysis": self._analysis(record, {*tools.values(), *server.values(), *filter(None, only.values())}), "tools": tools, "server": server, **only}

    def _analysis(self, record: VersionRecord, approved: set[int]) -> str | None:
        """The newest analyser that scanned this version and all approved ones. Records of different analysers differ even for equal code."""
        mine = self.store.analyses(record.server_id, record.version_id)
        others = [self.store.analyses(record.server_id, version) for version in approved]
        return next((name for name in mine if all(name in known for known in others)), mine[0] if mine else None)

    def _compare_with(self, record: VersionRecord, basis: dict) -> StoredComparison:
        server_id, analysis = record.server_id, basis["analysis"]
        update, manifest = self.store.profile(server_id, record.version_id, analysis), self.store.manifest(server_id, record.version_id) or []
        baselines = {version: self._baseline(server_id, version, analysis) for version in {*basis["tools"].values(), *(basis["server"].values() or [basis["whole"]])}}
        # Usually one version. More when some tools were approved on their own, without approving the server around them.
        main, *others = [version for version, _ in Counter(basis["server"].values() or [basis["whole"]]).most_common()]
        report = self._compare({name: baselines[version] for name, version in basis["tools"].items()}, baselines[main], update, manifest,
                               to_version=record.version_id, text_scorer=self._scorer)
        levels = {main: report.server_findings}
        for version in others:
            levels[version] = self._compare({}, baselines[version], update, manifest, to_version=record.version_id).server_findings
        around = _unique(finding for findings in levels.values() for finding in findings)
        tools = []
        for diff in report.tools:
            approved = baselines.get(basis["tools"].get(diff.tool))
            same_source = approved is not None and approved.profile.source_hash == update.source_hash
            tools.append(_ask_without_evidence(_unknown_baseline(diff, basis["tools"].get(diff.tool)), update.tool(diff.tool), same_source))
        grade = max(report.grade, _worst(around), *(diff.grade for diff in tools), key=_RANK.__getitem__)
        return StoredComparison(report.model_copy(update={"tools": tools, "server_findings": around, "grade": grade}), basis, levels)

    def _baseline(self, server_id: str, version_id: int, analysis: str) -> Baseline:
        profile = self.store.profile(server_id, version_id, analysis) or self.store.profile(server_id, version_id)
        return Baseline(version_id, profile or _empty(self.store.version(server_id, version_id)), self.store.manifest(server_id, version_id) or [])

    # ------------------------------------------------------------ decisions

    def approve_version(self, server_id: str, version_id: int, tools: list[str] | None = None, *, by: str = "user", reason: str = "",
                        seen: Collection[int] | None = None) -> list[ToolState]:
        """A person approves tools in one version; without `tools`, the whole version including its start-up code.

        Tools denied in this version stay denied unless they are named. If the scan verdict is BLOCK, every tool has to
        be named, and the decision records that. `seen` as in decide(), for all these tools together. Returns the named
        tools, or all tools of the version.
        """
        record, ledger = self._version(server_id, version_id), self.store.ledger(server_id)
        known = self._tools(record, self.store.profile(server_id, version_id))
        if tools is not None:
            chosen = self._chosen(record, known, tools)
        else:
            if record.verdict == "BLOCK":
                raise BlockedByScan(f"The scan verdict for version {version_id} of {server_id} is BLOCK{self._blamed(record)}. Look at it first. To approve it anyway, name each tool.")
            self._check_not_denied(record)
            denied = {name for name in known if (item := ledger.decision(name, version_id)) and item.decision == "denied"}
            chosen = [*(name for name in known if name not in denied), WHOLE_SERVER]
        self._decide(record, chosen, "approved", by, reason, None, seen)
        return [self._one(record, name) for name in (known if tools is None else chosen)]

    def decide(self, server_id: str, version_id: int, tool: str, decision: str, *, by: str = "user", reason: str = "",
               request_id: int | None = None, seen: Collection[int] | None = None) -> ToolState:
        """Record "approved" or "denied" for one tool, or for "*", in one version and close the requests this settles.

        `request_id`: this answers exactly that request. Nothing is recorded if somebody closed it first (AlreadyDecided).
        A yes to a request about one definition or one call does not approve the tool as a whole.
        A request whose text was cut can only be denied (NotShownCompletely).
        `seen`: the open requests that were in front of the person. Nothing is recorded if there is another one about this
        tool (QuestionArrived). Without it, an approval leaves questions about a definition or a call open.
        A later decision overrules an earlier one; both stay in the history.
        """
        record = self._version(server_id, version_id)
        if decision not in ("approved", "denied"):
            raise InvalidInput(f'A decision is "approved" or "denied", not {decision!r}')
        chosen = self._chosen(record, self._tools(record, self.store.profile(server_id, version_id)), [tool])
        asked = self.store.request(request_id) if request_id is not None else None
        if decision == "approved" and asked and any(map(_CUT.search, asked.reasons)):
            raise NotShownCompletely(f"Request {request_id} cannot be approved: what the server sent is too long to be shown completely, so nobody can know what they accept. You can deny it.")
        self._decide(record, chosen, decision, by, reason, request_id, seen)
        return self._one(record, tool)

    def decide_together(self, server_id: str, version_id: int, tools: Sequence[str], decision: str, *, by: str = "user", reason: str = "",
                        seen: Collection[int] | None = None) -> list[ToolState]:
        """The same answer for several named tools, saved for each of them, all or none. `seen` as in approve_version()."""
        if decision == "approved":
            return self.approve_version(server_id, version_id, list(tools), by=by, reason=reason, seen=seen)
        if decision != "denied":
            raise InvalidInput(f'A decision is "approved" or "denied", not {decision!r}')
        record = self._version(server_id, version_id)
        chosen = self._chosen(record, self._tools(record, self.store.profile(server_id, version_id)), list(tools))
        self._decide(record, chosen, decision, by, reason, None, seen)
        return [self._one(record, name) for name in chosen]

    def _decide(self, record: VersionRecord, tools: list[str], decision: str, by: str, reason: str, request_id: int | None, seen: Collection[int] | None) -> None:
        _name("person who decides", by)
        reason = _reason(reason)
        if decision == "approved" and WHOLE_SERVER not in tools:
            self._check_not_denied(record)
        if decision == "approved" and record.verdict == "BLOCK":
            reason = f"{NAMED_DESPITE_BLOCK} {reason}".strip()
        self.store.add_decisions(record.server_id, record.version_id, tools, decision, by=by, reason=reason, request_id=request_id, seen=None if seen is None else set(seen))
        # A decision can settle requests about other tools too, for example when "*" releases a whole version.
        for request in self.store.requests(record.server_id):
            state = self.state(record.server_id, request.version_id, request.tool)
            if state and state.status == "denied":
                self.store.close_request(request.request_id, "denied", by=by)
            elif state and state.may_run and request.kind == "tool":        # it only asked whether the tool may run
                self.store.close_request(request.request_id, "approved", by=by)

    # ------------------------------------------------------------ approval requests

    def request_approval(self, server_id: str, version_id: int, tool: str, reasons: Sequence[str] = (), *, kind: RequestKind = "tool", subject: str = "") -> ApprovalRequest:
        """Open a request, or return the pending one about the same thing.

        Kind "tool" asks whether a stopped tool may run. "definition" and "call" ask about one definition or one call of a
        tool that may run; `subject` names it, without argument values, and `reasons` explains the question. A decision
        made just before the request was opened does not close it, so look at states() once more before waiting.
        """
        record = self._version(server_id, version_id)
        self._chosen(record, self._tools(record, self.store.profile(server_id, version_id)), [tool])
        if kind not in get_args(RequestKind):
            raise InvalidInput(f"A request is about a {' or a '.join(get_args(RequestKind))}, not {kind!r}")
        state = self._one(record, tool)
        if kind == "tool" and reasons and state.may_run:
            kind = "call"       # from a caller that does not name the kind: the tool is not stopped, so this asks something else
        return self.store.open_request(server_id, version_id, tool, "BLOCK" if state.grade == "BLOCK" else "REVIEW", [*reasons, *state.reasons],
                                       was_stopped=not state.may_run, kind=kind, subject=subject)

    def request(self, request_id: int) -> ApprovalRequest | None:
        return self.store.request(request_id)

    def expire_request(self, request_id: int) -> None:
        """Nobody decided in time. A request that was decided at the last moment keeps that decision."""
        if self.store.request(request_id) is None:
            raise UnknownRequest(f"There is no request {request_id}")
        self.store.close_request(request_id, "expired")

    def pending(self, server_id: str | None = None) -> list[ApprovalRequest]:
        """Requests waiting for a person, oldest first."""
        return self.store.requests(server_id)

    # ------------------------------------------------------------ checked input

    def _version(self, server_id: str, version_id: int) -> VersionRecord:
        _number(version_id)
        record = self.store.version(server_id, version_id) if isinstance(server_id, str) else None
        if record is None:
            known = self.store.versions(server_id) if isinstance(server_id, str) else []
            if known:
                raise UnknownVersion(f"{server_id} has no version {version_id}. It has {_listing(str(item.version_id) for item in known)}.")
            raise UnknownVersion(f"No server called {server_id!r} is stored. Known servers: {_listing(self.store.servers()) or 'none'}.")
        return record

    def _check_not_denied(self, record: VersionRecord) -> None:
        whole = self.store.ledger(record.server_id).decision(WHOLE_SERVER, record.version_id)
        if whole and whole.decision == "denied":
            raise InvalidInput(f'Version {record.version_id} of {record.server_id} was denied as a whole by {whole.decided_by} at {whole.decided_at}, so it does not start. To change that, approve "{WHOLE_SERVER}" first.')

    def _tools(self, record: VersionRecord, profile: CapabilityProfile | None) -> list[str]:
        if profile:
            return [tool.name for tool in profile.tools]
        return [str(tool.get("name")) for tool in self.store.manifest(record.server_id, record.version_id) or [] if tool.get("name") != WHOLE_SERVER]

    def _chosen(self, record: VersionRecord, known: list[str], tools: Sequence[str]) -> list[str]:
        if isinstance(tools, str) or not all(isinstance(name, str) for name in tools):
            raise InvalidInput("Tools are given as a list of names")
        if not tools:
            raise InvalidInput("Name at least one tool")
        unknown = [name for name in tools if name != WHOLE_SERVER and name not in known]
        if unknown:
            raise UnknownTool(f"Version {record.version_id} of {record.server_id} has no tool called {_listing(map(repr, unknown))}. It has {_listing(known)}.")
        return list(dict.fromkeys(tools))

    def _one(self, record: VersionRecord, tool: str) -> ToolState:
        where = record.server_id, record.version_id
        return self.server_state(*where) if tool == WHOLE_SERVER else self.state(*where, tool)

    def _blamed(self, record: VersionRecord) -> str:
        report = self.store.report(record.server_id, record.version_id)
        names = dict.fromkeys(reason.tool for reason in report.reasons if reason.tool) if report else {}
        return f", with findings about {_listing(names)}" if names else ""


def shipped_text_scorer() -> TextScorer | None:
    """The trained text model. None when it cannot be loaded; the comparison applies the fixed text rules in any case."""
    from plumbline.ml.registry import load_text_scorer
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        scorer = load_text_scorer()
    return None if scorer.is_fallback else scorer


# ---------------------------------------------------------------- helpers

def _still_valid(here: int, was: int | None, approvals: dict[int, int], same: bool) -> int:
    """The approval to compare with: the last one a person gave.

    Exception, for going back: an older version keeps the approval that was carried over to it, as long as that approval
    stands. Newer versions never get this, so approving a stricter version raises the bar for everything after it.
    """
    newest = _newest(approvals)
    return was if was in approvals and same and here < newest else newest


def _newest(approvals: dict[int, int]) -> int | None:
    return max(approvals, key=approvals.__getitem__, default=None)


def _unknown_baseline(diff: ToolDiff, approved: int | None) -> ToolDiff:
    """A Review 1 pin can lack the scan of what was approved. Such a tool is not new, but it cannot be compared either."""
    if approved is None or diff.baseline_version is not None:
        return diff
    detail = f"Version {approved} was approved, but no scan of it is stored, so this update cannot be compared with it."
    findings = [Finding(code="EVIDENCE_LOST", grade=item.grade, detail=detail, after=item.after) if item.code == "TOOL_ADDED" else item for item in diff.findings]
    return diff.model_copy(update={"findings": findings, "baseline_version": approved})


def _ask_without_evidence(diff: ToolDiff, tool: ToolProfile | None, same_source: bool) -> ToolDiff:
    """Two empty records look equal. If the code behind a tool was not recorded, a change in it cannot be ruled out."""
    if diff.grade != "COSMETIC" or tool is None or tool.reachable or same_source:
        return diff
    finding = Finding(code="NOT_FOLLOWED", grade="REVIEW", detail="The scan did not record the code behind this tool, so Plumbline cannot tell whether it changed.")
    return diff.model_copy(update={"grade": "REVIEW", "findings": [finding, *diff.findings], "followed": False})


def _empty(record: VersionRecord) -> CapabilityProfile:
    return CapabilityProfile(server_id=record.server_id, source_hash=record.source_hash, tools=[], analysis_version="none")


def _read_only(tool: ToolProfile | None) -> bool:
    """Declared read-only, and the code agrees. A tool that does not claim it can pass the same check without being read-only."""
    return tool is not None and tool.declared.annotations.get("readOnlyHint") is True and tool.annotation_check.get("readOnlyHint") == "verified"


def _serious(findings: Iterable[Finding]) -> list[Finding]:
    return [finding for finding in findings if finding.grade != "COSMETIC"]


def _worst(findings: Iterable[Finding]) -> Grade:
    return max((finding.grade for finding in findings), key=_RANK.__getitem__, default="COSMETIC")


def _unique(findings: Iterable[Finding]) -> list[Finding]:
    return list({finding.model_dump_json(): finding for finding in findings}.values())


def _reasons(findings: Iterable[Finding]) -> list[str]:
    """ "CODE: one plain sentence". A program can use the part before the colon."""
    return list(dict.fromkeys(f"{finding.code}: {finding.detail}" if finding.detail else finding.code for finding in findings))


def _denied(decision: ToolApproval) -> str:
    return f"DENIED_BY_PERSON: Denied by {decision.decided_by} at {decision.decided_at}{f': {decision.reason}' if decision.reason else '.'}"


def _copy(state: ToolState) -> ToolState:
    return state.model_copy(update={"reasons": list(state.reasons), "kept_limits": list(state.kept_limits)})


def _number(version_id: object) -> None:
    if isinstance(version_id, bool) or not isinstance(version_id, int):
        raise InvalidInput(f"A version is a number, not {version_id!r}")


def _name(label: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or not value.isprintable() or len(value) > 200:
        raise InvalidInput(f"The {label} must be 1 to 200 printable characters without spaces around them, not {value!r:.80}")


def _reason(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2_000:
        raise InvalidInput("A reason is text of at most 2,000 characters")
    return without_secrets(value.strip())


def _listing(names: Iterable[str], limit: int = 10) -> str:
    items = list(names)
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")
