"""What each command prints for a person. Reads records, decides nothing."""
import re
from collections import Counter
from collections.abc import Iterable, Sequence

from plumbline.causes import Cause
from plumbline.cli.render import clean, command, count, listing, name, paragraph, say, table, when
from plumbline.common.schemas import ApprovalRequest, ArgumentPath, CapabilityProfile, ScanReport, ToolApproval, ToolDiff, ToolProfile, ToolState, UpdateDiffReport, VersionRecord
from plumbline.store.ledger import WHOLE_SERVER
from plumbline.update.wording import CAN

STATUS = {"approved": "may run, approved in this version", "carried": "may run, approval carried over", "stopped": "stopped until you decide", "denied": "denied"}
REACH = {"fixed": "the code decides", "limited": "a check limits the caller", "open": "the caller decides", "unknown": "not known who decides"}
HINTS = {"readOnlyHint": (True, "read-only"), "destructiveHint": (False, "not destructive"), "openWorldHint": (False, "no outside contact")}
ABOUT = {"tool": "the tool is stopped", "definition": "the server describes this tool differently", "call": "one waiting call"}
_CLAIM = {"verified": "agrees with the code", "violated": "CONTRADICTED by the code", "unverifiable": "cannot be checked"}
CALL_DETAIL = re.compile(r":(?:fs|network)_\w+|:exec\b|:credential_read\b|^\?\.")     # what the engine adds to a call name, as in "httpx.Request:network_read.add_header"
_WORST = {"BLOCK": 0, "REVIEW": 1, "COSMETIC": 2, None: 3}
_REACH_ORDER = {"open": 0, "unknown": 1, "limited": 2, "fixed": 3}


def tool_name(tool: str) -> str:
    return "* (start-up code and dependencies)" if tool == WHOLE_SERVER else name(tool)


def sentence(reason: str) -> str:
    """The part of "CODE: sentence" that is written for a person."""
    code, colon, text = reason.partition(": ")
    return clean(text if colon and code.isupper() else reason)


# ---------------------------------------------------------------- one scan

def scan(record: VersionRecord, report: ScanReport, profile: CapabilityProfile) -> None:
    say(f"{name(record.server_id)}, version {record.version_id}: scan verdict {report.verdict}")
    say(f"Source: {clean(record.source_path or 'not recorded')}")
    say()
    table(("TOOL", "CLAIMS", "WHAT IT CAN DO"), [(name(tool.name), _claims(tool), _abilities(tool)) for tool in profile.tools])
    attention(report, profile, "Findings")
    if report.verdict == "ALLOW":
        say()
        say("No finding does not mean that the server is safe.")


def attention(report: ScanReport, profile: CapabilityProfile, title: str) -> None:
    """What a person should look at before trusting this version."""
    if report.reasons:
        say()
        say(title)
        table(("TOOL", "CODE", "WHERE"), [(name(reason.tool or "-"), reason.code, clean(reason.evidence, 300)) for reason in report.reasons])
    if profile.parse_errors or profile.unread:
        say()
    for error in profile.parse_errors[:10]:
        paragraph(f"Could not be read: {clean(error, 200)}")
    not_read(profile)


def not_read(profile: CapabilityProfile | None, where: str = "") -> None:
    if profile and profile.unread:
        number = len(profile.unread)
        paragraph(f"{where}{count(number, 'file')} can run but {'is' if number == 1 else 'are'} not read by Plumbline: {listing(profile.unread)}. Nothing is known about what {'it does' if number == 1 else 'they do'}.")


def _claims(tool: ToolProfile) -> str:
    """Only hints that promise something. A tool without hints promises nothing."""
    found = [f"{text}: {_CLAIM[tool.annotation_check.get(hint, 'unverifiable')]}" for hint, (promise, text) in HINTS.items() if tool.declared.annotations.get(hint) is promise]
    return "; ".join(found) or "none"


def _abilities(tool: ToolProfile) -> str:
    widest: dict[str, ArgumentPath] = {}
    for path in tool.paths:
        if path.operation and (path.operation not in widest or _REACH_ORDER[path.reach] < _REACH_ORDER[widest[path.operation].reach]):
            widest[path.operation] = path
    parts = [f"{CAN[kind]} ({REACH[path.reach]}{f', {name(path.argument)}' if path.argument else ''})" for kind, path in widest.items()]
    # Operations found without knowing who decides their target.
    parts += [CAN[kind] for kind in dict.fromkeys(sink.kind for sink in tool.observed.sinks) if kind not in widest]
    if not tool.followed or tool.observed.unresolved_calls:
        parts.append("some code could not be followed")
    return "; ".join(parts) or "no file, command or network operation found"


# ---------------------------------------------------------------- states and updates

def states(rows: Iterable[ToolState]) -> None:
    ordered = sorted(rows, key=lambda state: (state.may_run, _WORST[state.grade]))
    table(("TOOL", "GRADE", "STATUS", "WHY"), [(name(state.tool), state.grade or "-", STATUS[state.status] + (f" from version {state.approved_version}" if state.status == "carried" else ""),
                                                 " ".join(sentence(reason) for reason in state.reasons) or "-") for state in ordered])


def whole_server(state: ToolState, tools: Iterable[ToolState]) -> None:
    """The line about "*": what runs when the server starts, before any tool is called."""
    text = f"Start-up code and dependencies (*): {STATUS[state.status]}{f' from version {state.approved_version}' if state.status == 'carried' else ''}."
    reasons = " ".join(sentence(reason) for reason in state.reasons)
    running = [tool.tool for tool in tools if tool.may_run]
    if state.status == "denied":
        reasons += " The server does not start in this version."
    elif state.status == "stopped" and running:
        reasons += f" They run all the same when the server starts, because a tool that needs them may run: {listing(running)}."
    say()
    paragraph(f"{text} {reasons}".strip())


def update(report: UpdateDiffReport, current: dict[str, ToolState], details: bool) -> None:
    """Tools that wait first, then what else changed. Tools without any finding are only counted."""
    diffs = {diff.tool: diff for diff in report.tools}
    listed = sorted((state for state in current.values() if state.status != "carried" or (state.tool in diffs and diffs[state.tool].findings)),
                    key=lambda state: (state.may_run, _WORST[state.grade], state.tool))
    if listed:
        states(listed)
    quiet = [tool for tool in current if tool not in {state.tool for state in listed}]
    if quiet:
        say()
        paragraph(f"No relevant change found in {count(len(quiet), 'tool')}, so the approval carries over: {listing(quiet)}.")
    gone = [diff.tool for diff in report.tools if diff.tool not in current]
    if gone:
        paragraph(f"No longer offered: {listing(gone)}.")
    if details:
        for state in listed:
            if state.tool in diffs:
                side_by_side(diffs[state.tool], report.to_version)


def side_by_side(diff: ToolDiff, version: int | None) -> None:
    say()
    say(f"{name(diff.tool)}: {diff.grade}")
    notes = {"not_described": "The description does not mention this change.", "contradicted": "The description says the opposite of what the code does."}
    for finding in diff.findings:
        paragraph(f"- {finding.grade}: {clean(finding.detail) or finding.code}", "  ")
        for label, text in (("before", finding.before), ("after", finding.after)):
            if text:
                paragraph(f"{label}: {clean(text, 400)}", "      ")
    if diff.disclosure in notes:
        say(f"  {notes[diff.disclosure]}")
    before, after = ({path.key(): path for path in paths} for paths in (diff.paths_before, diff.paths_after))
    keys = sorted({*before, *after}, key=lambda key: (key[0] or "", key[1] or "", key[2]))
    if keys:
        say()
        table(("ARGUMENT", f"BEFORE (version {diff.baseline_version or '-'})", f"AFTER (version {version or '-'})"),
              [(name(key[0]) if key[0] else "(none)", _path(before.get(key)), _path(after.get(key))) for key in keys])


def _path(path: ArgumentPath | None) -> str:
    if path is None:
        return "-"
    does = CAN[path.operation] if path.operation else "goes to a call Plumbline does not know"
    checks = f"; checks: {', '.join(clean(check, 100) for check in path.checks)}" if path.checks else "; no check"
    target = f" {clean(path.target, 80)}" if path.target else ""
    return f"{does}: {REACH[path.reach]}{target}{checks if path.reach != 'fixed' or path.checks else ''} [{clean(CALL_DETAIL.sub('', path.call), 60)}, {clean(path.file, 80)}:{path.line}]"


def next_steps(server_id: str, version_id: int, waiting: Sequence[ToolState], whole: ToolState | None, options: str = "") -> None:
    """Commands to copy. The names in them are checked, see render.command."""
    if not waiting:
        return
    say()
    if whole and whole.status == "stopped" and whole.approved_version is not None:
        say("Accept the start-up code and dependencies for every tool:")
        say(f"  {command('decide', server_id, WHOLE_SERVER, 'approve', '--version', version_id)}{options}")
    tool = waiting[0].tool
    if len(waiting) > 1:
        say(f"Tools that wait for the same reason can be decided together: {command('causes', server_id, '--version', version_id)}{options}")
    say(f"{count(len(waiting), 'tool')} stopped. Decide one by one, for example:")
    for answer in ("approve", "deny"):
        say(f"  {command('decide', server_id, tool, answer, '--version', version_id)}{options}")


def causes(server_id: str, version_id: int, found: Sequence[Cause], waiting: int, profile: CapabilityProfile | None, around: str = "", options: str = "") -> None:
    """Tools that wait because of one change, each group with the two commands that answer for all of it."""
    if not found:
        say("No two stopped tools wait for exactly the same reason.")
        return
    say(f"{count(waiting, 'tool')} stopped, {count(waiting - sum(len(cause.tools) - 1 for cause in found), 'question')}.")
    if around:
        paragraph(around)
    for cause in found:
        say()
        say(f"Cause {cause.key}: {cause.grade}, {count(len(cause.tools), 'tool')}")
        for text in dict.fromkeys(finding.detail for finding in cause.findings):
            paragraph(clean(text), "  ")
        paragraph(f"Changed code: {listing(cause.changed)}", "  ")
        tool = profile.tool(cause.tools[0]) if profile else None
        if tool:
            paragraph(f"Each of them can now: {_abilities(tool)}", "  ")
        paragraph(f"Tools: {', '.join(map(name, cause.tools))}", "  ")       # all of them: this is what a yes covers
        for answer in ("approve", "deny"):
            say(f"    {command('decide-cause', server_id, cause.key, answer, '--version', version_id)}{options}")


def questions(items: Sequence[ApprovalRequest], options: str = "") -> None:
    """Open questions that a decision about the tool does not answer."""
    for item in items:
        paragraph(f"Open question {item.request_id} about {tool_name(item.tool)}: {ABOUT[item.kind]}. " + " ".join(map(sentence, item.reasons)))
        say(f"  {command('decide', item.server_id, item.tool, 'approve', '--request', item.request_id)}{options}")


# ---------------------------------------------------------------- lists

def history(versions: Sequence[VersionRecord], decisions: Sequence[ToolApproval], grades: dict[int, UpdateDiffReport | None], profiles: dict[int, CapabilityProfile | None]) -> None:
    rows = []
    for version in reversed(versions):
        made = Counter(item.decision for item in decisions if item.version_id == version.version_id)
        report = grades.get(version.version_id)
        compared = f"{report.grade}, with version {report.from_version}" if report else "not compared"
        rows.append((version.version_id, when(version.created_at), version.verdict, compared, ", ".join(f"{number} {word}" for word, number in made.items()) or "none", clean(version.source_path or "-")))
    table(("VERSION", "FIRST SEEN", "SCAN", "AS AN UPDATE", "DECISIONS", "SOURCE"), rows)
    say()
    for version in reversed(versions):
        report = grades.get(version.version_id)
        if report and report.server_findings:
            paragraph(f"Version {version.version_id}, the whole server: " + " ".join(clean(finding.detail) or finding.code for finding in report.server_findings))
        not_read(profiles.get(version.version_id), f"Version {version.version_id}: ")
    if decisions:
        say()
        say("Decisions, newest first. The last one about a tool in a version counts.")
        table(("WHEN", "WHO", "VERSION", "TOOL", "DECISION", "REASON"),
              [(when(item.decided_at), name(item.decided_by), item.version_id, tool_name(item.tool), item.decision, clean(item.reason, 300) or "-") for item in reversed(decisions)])


def requests(items: Sequence[ApprovalRequest], options: str = "") -> None:
    if not items:
        say("Nothing is waiting for a decision.")
        return
    table(("NO", "SINCE", "SERVER", "VERSION", "TOOL", "ASKED BECAUSE", "GRADE", "WHY"),
          [(item.request_id, when(item.created_at), name(item.server_id), item.version_id, tool_name(item.tool), ABOUT[item.kind], item.grade, " ".join(map(sentence, item.reasons)) or "-") for item in items])
    say()
    for item in {item.kind == "tool": item for item in reversed(items)}.values():
        what = "Decide about a tool" if item.kind == "tool" else "Answer one question"
        number = ("--version", item.version_id) if item.kind == "tool" else ("--request", item.request_id)
        say(f"{what}, for example:")
        say(f"  {command('decide', item.server_id, item.tool, 'approve', *number)}{options}")


def events(items: Sequence[dict]) -> None:
    if not items:
        say("No events yet. They appear when a client talks to a server through plumbline run.")
        return
    table(("WHEN", "SERVER", "SESSION", "WHAT", "TOOL", "DECISION", "MS", "REASONS"),
          [(when(item.get("ts")), name(item.get("server_id")), clean(item.get("session_id") or "-", 9), clean(item.get("method"), 40), name(item["tool"], 40) if item.get("tool") else "-",
            item.get("decision"), f"{item.get('latency_ms') or 0:.1f}", clean(", ".join(map(str, item.get("reasons") or [])), 300) or "-") for item in items])


def sessions(items: Sequence[dict]) -> None:
    if not items:
        say("No sessions yet.")
        return
    table(("STARTED", "LAST EVENT", "SERVER", "CALLS", "ALLOWED", "NOT RUN", "SESSION"),
          [(when(item["started_at"]), when(item["last_event_at"]), name(item["server_id"]), item["calls"], item["allowed"], item["stopped"], clean(item["session_id"], 64)) for item in items])


def features(records: Sequence[dict]) -> None:
    for record in records:
        say(f"{name(record['tool'])}")
        values = [f"{key} {value}" for key, value in record.items() if key not in ("tool", "server_id", "source_hash", "schema_version", "feature_version") and value not in (None, 0, "unlabelled")]
        paragraph(", ".join(values) or "all values are 0", "  ")
