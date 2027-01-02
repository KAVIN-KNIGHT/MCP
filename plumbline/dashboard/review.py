"""The main screen: what an update changed for each tool, and what a person needs to decide about it."""
import re
from collections import Counter

from plumbline.causes import Cause, causes
from plumbline.common.protocols import Service
from plumbline.common.schemas import ArgumentPath, CapabilityProfile, Finding, ToolDiff, ToolState
from plumbline.dashboard import definition, sidebyside, wording
from plumbline.dashboard.overview import MAX_ROWS, claims, decision, status_label, tool_label, whole_server_waits
from plumbline.dashboard.snapshot import NotFound, Records, Snapshot, by_grade
from plumbline.store.ledger import WHOLE_SERVER

GROUPS = (
    ("off", "Off", "The whole server is denied in this version, so nothing in it runs."),
    ("asked", "Has a question", "The tool may run, but something about it needs your answer."),
    ("blocked", "Blocked", "Can do more than what was approved, or contradicts a claim."),
    ("review", "Needs review", "Something changed that only a person can judge."),
    ("denied", "Denied", "These stay stopped in this version."),
    ("approved", "Approved", "Approved in this version."),
    ("carried", "Carried over", "Same reach and same checks as approved, so the earlier approval still counts."),
    ("removed", "Removed", "No longer part of the server."),
)
_ORDER = {key: place for place, (key, _, _) in enumerate(GROUPS)}
# Text the comparison keeps for programs: routes, digests and hint values. The page says the same in words.
_TECHNICAL = re.compile(r" -> .*\((?:fixed|limited|open|unknown)\)|\bsha256:|^\w+Hint(?::|=)", re.S)
MAX_LINES = 20          # lines of code quoted for one finding
MAX_FLAGGED = 10        # flagged texts repeated at the top of the page; all of them are marked where they stand
# What a request is about, and the button that says yes to it. The answer to one question never approves the tool.
_QUESTIONS = {
    "call": ("One call waits for your answer", "Allow this call once", "Your answer counts for this one call. The next one asks again."),
    "definition": ("The running server describes this tool differently", "Accept this definition", "If you accept, this definition counts from now on."),
    "tool": ("A stopped call also asks about this", "", "Your decision about the tool answers this."),
}
# What a person accepts together with a tool, by the finding about the whole server.
_AROUND = {"STARTUP_CHANGED": "the changed start-up code", "DEPENDENCY_CHANGED": "the changed package lists", "UNREAD_FILE_CHANGED": "the changed files that can run but cannot be read"}


def review(service: Service, records: Records, server_id: str, version_id: int) -> dict:
    snapshot = Snapshot(service, records, server_id, version_id)
    rows = [_row(snapshot, tool) for tool in snapshot.tools()]
    if snapshot.diff:
        present = {row["id"] for row in rows}
        rows += [{"id": diff.tool, "label": wording.name(diff.tool), "group": "removed", "headline": "", "stamp": ""}
                 for diff in snapshot.diff.tools if diff.tool not in present]
    rows.sort(key=lambda row: _ORDER[row["group"]])
    found = Counter(row["group"] for row in rows)
    waiting, running = found["blocked"] + found["review"], found["asked"] + found["approved"] + found["carried"]
    total, whole = sum(found.values()) - found["removed"], _whole_server(snapshot)
    asking = sum(len(snapshot.open(row["id"])) for row in rows if row["group"] == "asked")
    shared = [] if snapshot.off else [cause for cause in causes(service, server_id, snapshot.record.version_id) if not any(missing(snapshot, tool) for tool in cause.tools)]
    approved_before = any(item.decision == "approved" and item.version_id != version_id for item in snapshot.decisions)
    return {
        "server": server_id, "server_label": wording.name(server_id), "server_note": wording.name_note(server_id), "version": snapshot.record.version_id, "newest": snapshot.newest.version_id,
        "mode": "update" if _update(snapshot) else "not_compared" if approved_before else "first",
        "headline": _headline(snapshot, waiting, asking, total), "detail": "Nothing in it runs." if snapshot.off else _detail(waiting, running, found["denied"]),
        "waiting": waiting, "total": total,
        "hidden": _hidden_change(snapshot, [row["id"] for row in rows if row["group"] in ("blocked", "review")]), "whole": whole,
        "groups": [{"key": key, "label": label, "note": note, "count": found[key]} for key, label, note in GROUPS if found[key]], "tools": rows,
        "causes": [_cause(cause) for cause in shared], "questions": waiting - sum(len(cause.tools) - 1 for cause in shared),
    }


def _cause(cause: Cause) -> dict:
    """One change that stops several tools, with everything the comparison found. It is the same for each of them."""
    texts = list(dict.fromkeys(wording.finding_sentence(finding) for finding in by_grade(cause.findings)))
    return {"key": cause.key, "tools": list(cause.tools), "blocked": cause.grade == "BLOCK", "texts": texts[:MAX_ROWS], "more_texts": max(0, len(texts) - MAX_ROWS),
            "changed": [wording.one_line(name, 200) for name in cause.changed[:10]], "more_changed": max(0, len(cause.changed) - 10)}


def _update(snapshot: Snapshot) -> bool:
    """Is there an older version to compare with? A first version is compared with itself once one of its tools is approved."""
    return snapshot.diff is not None and snapshot.diff.from_version != snapshot.record.version_id


def _headline(snapshot: Snapshot, waiting: int, asking: int, total: int) -> str:
    if snapshot.off:
        return "This version is denied as a whole"
    if not total:
        return "This version has no tools"
    if waiting == total:
        return {1: "The only tool needs your decision", 2: "Both tools need your decision"}.get(total, f"All {total:,} tools need your decision")
    if waiting:
        return f"{waiting:,} of {total:,} tools {'needs' if waiting == 1 else 'need'} your decision"
    if whole_server_waits(snapshot):
        return "A change to the whole server needs your decision"
    if asking:
        return "One question waits for your answer" if asking == 1 else f"{asking:,} questions wait for your answer"
    return "Every tool in this version is decided"


def _detail(waiting: int, running: int, denied: int) -> str:
    refused = f"{denied:,} {'is' if denied == 1 else 'are'} denied"
    if waiting and running and not denied:
        return "The other one may run." if running == 1 else f"The other {running:,} may run."
    if running:
        return f"{wording.count(running, 'tool')} may run{', ' + refused if denied else ''}."
    return " ".join(filter(None, [f"{refused}." if denied else "", "Nothing runs until you decide." if waiting else ""]))


def _hidden_change(snapshot: Snapshot, waiting: list[str]) -> dict | None:
    """Did anything change that a user would see? Only said about tools that wait and that somebody approved before."""
    diffs = [diff for diff in map(snapshot.tool_diff, waiting) if diff and diff.baseline_version is not None and diff.code_changed]
    if not diffs:
        return None
    changed = [wording.name(diff.tool) for diff in diffs if diff.definition_changed]
    return {"all_same": not changed, "changed": changed[:20], "more": max(0, len(changed) - 20), "compared": len(diffs)}


def _whole_server(snapshot: Snapshot) -> dict | None:
    """What runs before any tool: start-up code, packages, and files Plumbline cannot read. It gets a decision of its own."""
    findings, made, compared = snapshot.server_findings(), decision(snapshot, WHOLE_SERVER, snapshot.record.version_id), _update(snapshot)
    old, new = snapshot.profile(snapshot.diff.from_version) if compared else None, snapshot.profile()
    startup, files = _startup(old, new), _files(old, new)
    unreadable = [wording.one_line(error) for error in new.parse_errors[:MAX_ROWS]] if new else []
    if not findings and not snapshot.off and (compared or not (startup or files or unreadable)):
        return None
    status = snapshot.state(WHOLE_SERVER).status
    group = "denied" if snapshot.off else "review" if whole_server_waits(snapshot) else {"stopped": "review"}.get(status, status)
    return {
        "id": WHOLE_SERVER, "label": tool_label(WHOLE_SERVER), "group": group, "stamp": snapshot.stamp(WHOLE_SERVER), "first": not compared,
        "headline": wording.phrases([wording.FINDINGS[finding.code] for finding in findings]) or _first_headline(new), "accepts": _accepts(snapshot),
        "findings": [_finding(finding) for finding in findings], "startup": startup[:MAX_ROWS], "more_startup": max(0, len(startup) - MAX_ROWS),
        "files": files[:MAX_ROWS], "more_files": max(0, len(files) - MAX_ROWS),
        "unreadable": unreadable, "more_unreadable": max(0, len(new.parse_errors) - MAX_ROWS) if new else 0,
        "from_version": snapshot.diff.from_version if compared else None, "decision": made, **_asked(snapshot, WHOLE_SERVER),
    }


def _startup(old: CapabilityProfile | None, new: CapabilityProfile | None) -> list[dict]:
    """Start-up operations, next to those of the version the server as a whole was approved in."""
    if new is None or (old and old.startup_digest == new.startup_digest):
        return []
    if old is None:
        return _single(new.startup)
    rows = [row for row in sidebyside.pairs(old.startup, new.startup, []) if row["change"] != "same"]
    return [{**row, "tone": "ask" if row["change"] != "gone" else ""} for row in rows]


_FILE_STATES = {"new": "added", "gone": "removed", "changed": "changed", "same": "same as before", "alone": ""}


def _files(old: CapabilityProfile | None, new: CapabilityProfile | None) -> list[dict]:
    """Files nobody looked into: package lists, and what can run although Plumbline cannot read it as code."""
    rows = []
    for kind in ("unread", "dependencies"):
        after, before = (getattr(profile, kind) if profile else {} for profile in (new, old))
        for name in sorted({*after, *before}):
            state = "alone" if old is None else "new" if name not in before else "gone" if name not in after else "same" if before[name] == after[name] else "changed"
            rows.append({"kind": kind, "name": wording.one_line(name, 400, emoji=False), "note": wording.name_note(name), "state": state, "label": _FILE_STATES[state]})
    return sorted(rows, key=lambda row: row["state"] == "same")


def _first_headline(profile: CapabilityProfile | None) -> str:
    if profile is None:
        return ""
    counts = ((len(profile.startup), "operation", "operations"), (len(profile.unread), "file that cannot be read", "files that cannot be read"), (len(profile.dependencies), "package list", "package lists"),
              (len(profile.parse_errors), "file with errors", "files with errors"))
    return ", ".join(wording.count(number, one, many) for number, one, many in counts if number)


def _accepts(snapshot: Snapshot) -> str:
    """What a person who approves a single tool says yes to as well. The service counts it the same way."""
    profile, last = snapshot.profile(), "the files with errors, which Plumbline could not read"
    if whole_server_waits(snapshot):
        parts = [_AROUND.get(finding.code, last) for finding in snapshot.server_findings()]
    elif not _update(snapshot) and profile and snapshot.state(WHOLE_SERVER).status == "stopped":
        parts = [text for text, there in (("the code that runs when the server starts", profile.startup), ("the package lists", profile.dependencies),
                                          ("files that can run but cannot be read", profile.unread), (last, profile.parse_errors)) if there]
    else:
        parts = []
    return wording.listing(list(dict.fromkeys(parts)), 4)


def _row(snapshot: Snapshot, tool: str) -> dict:
    return {"id": tool, "label": wording.name(tool), "note": wording.name_note(tool), "group": snapshot.group(tool), "headline": _short(snapshot, tool), "stamp": snapshot.stamp(tool)}


def _short(snapshot: Snapshot, tool: str) -> str:
    """A few words for the tool list."""
    diff, state = snapshot.tool_diff(tool), snapshot.state(tool)
    if snapshot.group(tool) == "off":
        return ""
    if snapshot.group(tool) == "asked":
        return wording.phrases([_QUESTIONS[request.kind][0] for request in snapshot.open(tool)])
    if diff and diff.findings:
        findings = by_grade(diff.findings)
        worst = [finding for finding in findings if finding.grade == findings[0].grade]
        return wording.phrases([wording.FINDINGS[finding.code] for finding in worst])
    if state.status == "stopped" and snapshot.server_findings():
        return "Waits because of the whole server"
    if state.status == "stopped" and state.reasons:
        return wording.phrases([wording.reason_title(text) for text in state.reasons])
    if diff:
        return "Code changed, same reach and checks" if diff.code_changed else "No change it can reach"
    return ""


# ---------------------------------------------------------------- one tool

def review_tool(service: Service, records: Records, server_id: str, version_id: int, tool: str) -> dict:
    snapshot = Snapshot(service, records, server_id, version_id)
    diff, profile = snapshot.tool_diff(tool), snapshot.tool_profile(tool)
    if tool not in snapshot.tools():
        if diff is None:
            raise NotFound("This tool is not part of this version.")
        return {"tool": tool, "label": wording.name(tool), "group": "removed", "why": "The update no longer offers this tool.", "stamp": ""}
    state = snapshot.state(tool)
    findings = by_grade(diff.findings) if diff else []
    others = findings if snapshot.group(tool) == "asked" else [finding for finding in findings[1:] if not (_about_claim(findings[0]) and _about_claim(finding))]
    baseline = diff.baseline_version if diff else None
    old = snapshot.tool_profile(tool, baseline) if baseline is not None else None
    after = profile.paths if profile else diff.paths_after if diff else []
    rows = _single(after) if baseline is None else sidebyside.pairs(old.paths if old else diff.paths_before, after, findings)
    same = sorted(set(old.checks) & set(profile.checks)) if old and profile else []
    alone = profile.checks if profile and baseline is None else []
    kept = diff.kept_limits if diff else state.kept_limits
    return {
        "tool": tool, "label": wording.name(tool), "note": wording.name_note(tool), "group": snapshot.group(tool), "status_label": status_label(snapshot, tool), "stamp": snapshot.stamp(tool),
        "why": _why(snapshot, findings, diff, state), "evidence": _finding(findings[0]) if findings and snapshot.group(tool) != "asked" else None, "findings": [_finding(finding) for finding in others[:MAX_ROWS]],
        "more_findings": max(0, len(others) - MAX_ROWS),
        "disclosure": wording.DISCLOSURES[diff.disclosure] if diff else "", "disclosure_kind": diff.disclosure if diff else "not_needed",
        "before": _baseline(snapshot, tool, baseline), "after": {"version": snapshot.record.version_id, "found_at": snapshot.record.created_at},
        "pairs": rows[:MAX_ROWS], "more_pairs": max(0, len(rows) - MAX_ROWS),
        "same_checks": [wording.check(identity) for identity in same[:MAX_ROWS]], "same_count": len(same),
        "all_checks": [wording.check(identity) for identity in alone[:MAX_ROWS]], "all_count": len(alone),
        "claims": _claim_changes(snapshot, tool, baseline), "definition": _definition(snapshot, tool, findings),
        "followed": bool(profile and profile.followed), "not_followed": [wording.not_followed(text) for text in (profile.not_followed if profile else [])[:MAX_ROWS]],
        "more_not_followed": max(0, len(profile.not_followed) - MAX_ROWS) if profile else 0,
        "kept_limits": [{"argument": wording.name(item.argument), "limit": sidebyside.limit(item.limit)} for item in kept],
        "decision": decision(snapshot, tool, snapshot.record.version_id), **_asked(snapshot, tool),
        "accepts": _accepts(snapshot) if snapshot.group(tool) in ("blocked", "review", "denied") else "",
    }


def _single(paths: list[ArgumentPath]) -> list[dict]:
    """Operations of a version that has nothing to be compared with."""
    return [{"change": "single", "label": "", "tone": "", "before": None, "after": side, "checks": [{"state": "alone", "tone": "", "before": None, "after": item} for item in side["checks"]]}
            for side in sidebyside.sides(paths)]


def _about_claim(finding: Finding) -> bool:
    """A claim that can no longer be checked. The page lists every claim with its old and new result, so one sentence is enough."""
    return finding.code == "EVIDENCE_LOST" and bool(re.match(r"\w+Hint: ", finding.before))


def _asked(snapshot: Snapshot, tool: str) -> dict:
    """What waits for this decision, and every open question about the tool, in full, each with the one button that answers it."""
    rows = []
    for request, texts in snapshot.questions(tool):
        title, button, note = _QUESTIONS[request.kind]
        rows.append({"id": request.request_id, "kind": request.kind, "title": title, "button": "" if snapshot.off else button, "note": note, "since": request.created_at,
                     "items": [wording.question(text) for text in texts], "missing": missing(snapshot, tool, request.request_id)})
    since = next((request.created_at for request in snapshot.open(tool) if request.kind == "tool"), None)
    return {"questions": rows, "waiting_since": since, "missing": missing(snapshot, tool)}


def missing(snapshot: Snapshot, tool: str, request_id: int | None = None) -> str:
    """Why nobody can say yes here: a part of what they would accept is not on the page. Page and server both ask this.

    `request_id`: the yes is only about this question. Otherwise it is about the tool.
    """
    asked = [text for request, texts in snapshot.questions(tool) if (request.kind == "tool" if request_id is None else request.request_id == request_id) for text in texts]
    if any(wording.is_cut(text) for item in map(wording.question, asked) for text in item.values()):
        return "The server sent more text than can be shown here, so nobody can know what they accept. You can only deny the tool."
    hidden = 0 if request_id is not None or tool == WHOLE_SERVER else definition.view(tool, snapshot.definition(tool), _before(snapshot, tool), [])["hidden"]
    return f"{hidden:,} characters of this tool's definition do not fit on this page, so nobody can know what they accept. You can only deny the tool." if hidden else ""


def _why(snapshot: Snapshot, findings: list[Finding], diff: ToolDiff | None, state: ToolState) -> str:
    """One plain sentence. The most serious finding speaks; the others are listed below it."""
    if snapshot.off:
        return "The whole server is denied in this version, so this tool does not run, whatever is decided about it."
    if snapshot.group(state.tool) == "asked":
        kinds = [request.kind for request in snapshot.open(state.tool)]
        about = f"{len(kinds)} questions about it need your answer" if len(kinds) > 1 else "one call needs your answer" if kinds == ["call"] else "the running server now describes it differently"
        return f"The tool may run, but {about}."
    if findings:
        return wording.finding_sentence(findings[0])
    if state.status == "stopped":
        if snapshot.server_findings():
            return "This tool did not change. It waits because of a change that affects the whole server."
        reasons = wording.sentences(state.reasons)
        if reasons:
            return " ".join(reasons[:3]) + (f" {wording.count(len(reasons) - 3, 'more reason')} not shown." if len(reasons) > 3 else "")
        return "Plumbline could not confirm that this tool stayed the same." if snapshot.diff else "Nobody has approved this tool yet."
    if state.status == "carried":
        return "Its code changed, but it reaches the same things through the same checks." if diff and diff.code_changed else "Nothing this tool can reach has changed."
    return ""


def _baseline(snapshot: Snapshot, tool: str, version_id: int | None) -> dict | None:
    if version_id is None:
        return None
    approval = next((item for item in reversed(snapshot.decisions) if (item.tool, item.version_id, item.decision) == (tool, version_id, "approved")), None)
    return {"version": version_id, "approved_at": approval.decided_at if approval else None}


def _finding(finding: Finding) -> dict:
    row = {"title": wording.FINDINGS[finding.code], "text": wording.finding_sentence(finding), "tone": sidebyside.TONES[finding.grade], "before": [], "after": [], "quote": ""}
    if finding.code == "NEW_TEXT":
        return {**row, "quote": wording.visible(finding.after, wording.MAX_QUOTE)}
    if finding.code in ("STARTUP_CHANGED", "DEPENDENCY_CHANGED") or not (finding.code.startswith("CHECK_") or finding.code in ("NEW_TARGET", "DEFINITION_CHANGED", "EVIDENCE_LOST")):
        return row
    old, new = ([line for line in text.split("\n") if line.strip() and not _TECHNICAL.search(line)] for text in (finding.before, finding.after))
    if finding.code == "DEFINITION_CHANGED":
        return row          # the page shows both definitions in full further down
    if len(old) == len(new) == 1:
        left, right = sidebyside.checks_side_by_side(old[0], new[0])
        return {**row, "before": [left], "after": [right]}
    return {**row, "before": _checks(old), "after": _checks(new)}


def _checks(found: list[str]) -> list[dict]:
    rest = len(found) - MAX_LINES
    return [wording.check(line) for line in found[:MAX_LINES]] + ([{"label": f"{rest} more not shown", "code": ""}] if rest > 0 else [])


def _claim_changes(snapshot: Snapshot, tool: str, baseline: int | None) -> list[dict]:
    after = {claim["hint"]: claim for claim in claims(snapshot.tool_profile(tool))}
    before = {claim["hint"]: claim for claim in claims(snapshot.tool_profile(tool, baseline))} if baseline is not None else {}
    return [{"before": before.get(hint), "after": after.get(hint), "text": text} for hint, (_, text) in wording.CLAIMS.items() if hint in before or hint in after]


def _before(snapshot: Snapshot, tool: str) -> dict | None:
    """The approved definition. None if there is none, or if it was not recorded."""
    diff = snapshot.tool_diff(tool)
    return snapshot.definition(tool, diff.baseline_version) or None if diff and diff.baseline_version is not None else None


def _definition(snapshot: Snapshot, tool: str, findings: list[Finding]) -> dict:
    """All the server says about the tool. Texts that read like an instruction stand at the top once more, with their place."""
    if not snapshot.diff and (look := snapshot.service.first_look(snapshot.server_id, snapshot.record.version_id)):
        first = look.tool(tool)
        findings = first.findings if first else []
    told = [finding for finding in findings if finding.grade == "BLOCK" and finding.code in ("TOOL_ADDED", "DEFINITION_CHANGED") and (finding.after or "instruction" in finding.detail)]
    found = definition.view(tool, snapshot.definition(tool), _before(snapshot, tool), [finding.after for finding in told])
    flagged = found.pop("flagged")
    return {**found, "flagged": flagged[:MAX_FLAGGED], "more_flagged": max(0, len(flagged) - MAX_FLAGGED), "unplaced": bool(told and not flagged)}
