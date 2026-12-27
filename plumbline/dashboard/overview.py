"""The first page, and the page of one server."""
from plumbline.common.protocols import Service
from plumbline.common.schemas import ApprovalRequest, ToolProfile, VersionRecord
from plumbline.dashboard import sidebyside, wording
from plumbline.dashboard.snapshot import STATUSES, NotFound, Records, Snapshot, status_counts
from plumbline.store.ledger import WHOLE_SERVER

MAX_ROWS = 80      # paths, checks or notes listed for one tool; the page says how many were left out
MAX_SHORT = 12     # the same on the page of a server, where every tool has a row


def overview(service: Service, records: Records) -> dict:
    servers = []
    for server_id in records.servers():
        try:
            servers.append(_server_row(Snapshot(service, records, server_id)))
        except NotFound:
            continue
    order = {"waiting": 0, "new": 1, "denied": 2, "running": 3}
    servers.sort(key=lambda row: (order[row["state"]], not row["counts"]["blocked"], -row["counts"]["stopped"], row["label"].lower()))
    totals = {key: sum(row["counts"][key] for row in servers) for key in STATUSES}
    running, waiting = totals["approved"] + totals["carried"], totals["stopped"]
    asking = sum(row["state"] in ("waiting", "new") for row in servers)
    if waiting:
        headline = f"{wording.count(waiting, 'tool')} on {wording.count(asking, 'server')} {'waits' if waiting == 1 else 'wait'} for a decision"
        detail = "They stay stopped until someone decides." if waiting > 1 else "It stays stopped until someone decides."
        detail += f" {wording.count(running, 'other tool')} may run." if running else ""
    elif asking:
        headline = f"{wording.count(asking, 'server')} {'waits' if asking == 1 else 'wait'} for a decision"
        detail = "Something changed that affects the whole server."
    else:
        headline, detail = "Nothing is waiting for a decision", f"{wording.count(running, 'tool')} may run."
    return {
        "headline": headline, "detail": detail, "servers": servers, "requests": [_request(request) for request in service.pending()],
        "totals": {"servers": len(servers), "running": running, "waiting": waiting, "denied": totals["denied"]},
    }


def _server_row(snapshot: Snapshot) -> dict:
    counts = snapshot.counts()
    if counts["stopped"] or whole_server_waits(snapshot):
        approved_before = any(item.decision == "approved" for item in snapshot.decisions)
        state = "waiting" if snapshot.diff or approved_before else "new"
    else:
        state = "denied" if counts["denied"] else "running"
    if snapshot.off:
        state = "denied"
    label = {"waiting": "Update waits for a decision", "new": "Not approved yet", "denied": "Some tools are denied", "running": "All tools may run"}[state]
    if snapshot.off:
        label = "The whole server is denied"
    elif state == "denied" and not counts["approved"] + counts["carried"]:
        label = "All tools are denied"
    return {
        "id": snapshot.server_id, "label": wording.name(snapshot.server_id), "note": wording.name_note(snapshot.server_id), "state": state, "state_label": label, "counts": counts,
        "version": snapshot.record.version_id, "versions": len(snapshot.versions), "found_at": snapshot.record.created_at, "tools": sum(counts[key] for key in STATUSES),
    }


def whole_server_waits(snapshot: Snapshot) -> bool:
    return bool(snapshot.server_findings()) and snapshot.state(WHOLE_SERVER).status == "stopped"


def _request(request: ApprovalRequest) -> dict:
    return {
        "id": request.request_id, "server": request.server_id, "server_label": wording.name(request.server_id), "version": request.version_id,
        "tool": request.tool, "tool_label": tool_label(request.tool), "group": "asked" if request.kind != "tool" else "blocked" if request.grade == "BLOCK" else "review",
        "why": wording.question(request.reasons[0])["text"] if request.reasons else wording.GRADES[request.grade], "since": request.created_at,
    }


def tool_label(tool: str) -> str:
    return "Whole server" if tool == WHOLE_SERVER else wording.name(tool)


# ---------------------------------------------------------------- one server

def server(service: Service, records: Records, server_id: str, version_id: int | None = None) -> dict:
    snapshot = Snapshot(service, records, server_id, version_id)
    profile = snapshot.profile()
    timeline = []
    for version in reversed(snapshot.versions):
        states = snapshot.states if version.version_id == snapshot.record.version_id else service.states(server_id, version.version_id)
        timeline.append(_version_row(version, status_counts(states.values()), snapshot))
    unreadable, unread = (profile.parse_errors, sorted(profile.unread)) if profile else ([], [])
    return {
        **_server_row(snapshot), "newest": snapshot.newest.version_id, "timeline": timeline,
        "source": wording.one_line(snapshot.record.source_path, 300) if snapshot.record.source_path else "",
        "rows": [_tool_row(snapshot, tool) for tool in snapshot.tools()],
        "startup": sidebyside.sides(profile.startup)[:MAX_ROWS] if profile else [],
        "unreadable": [wording.one_line(error) for error in unreadable[:MAX_ROWS]], "more_unreadable": max(0, len(unreadable) - MAX_ROWS),
        "unread": [wording.one_line(name, 400, emoji=False) for name in unread[:MAX_ROWS]], "more_unread": max(0, len(unread) - MAX_ROWS),
    }


def _version_row(version: VersionRecord, counts: dict[str, int], snapshot: Snapshot) -> dict:
    newest = version.version_id == snapshot.newest.version_id
    if snapshot.denied_whole(version.version_id):
        counts = dict.fromkeys(counts, 0)
    words = {"approved": "approved", "carried": "carried over", "stopped": "waiting" if newest else "never decided", "denied": "denied"}
    state = "waiting" if counts["stopped"] and newest else next((key for key in ("approved", "carried") if counts[key]), "none")
    return {
        "version": version.version_id, "found_at": version.created_at, "newest": newest, "state": state, "shown": version.version_id == snapshot.record.version_id,
        "summary": ", ".join(f"{counts[key]} {words[key]}" for key in STATUSES if counts[key]) or ("Denied as a whole" if snapshot.denied_whole(version.version_id) else "No tools"),
    }


def _tool_row(snapshot: Snapshot, tool: str) -> dict:
    profile = snapshot.tool_profile(tool)
    paths = sidebyside.sides(profile.paths) if profile else []
    checks, not_followed = (profile.checks, profile.not_followed) if profile else ([], [])
    return {
        "id": tool, "label": wording.name(tool), "note": wording.name_note(tool), "group": snapshot.group(tool), "status_label": status_label(snapshot, tool), "claims": claims(profile),
        "targets": sidebyside.widest(profile.paths) if profile else [], "unknown_calls": sum(not path["known"] for path in paths),
        "paths": paths[:MAX_SHORT], "more_paths": max(0, len(paths) - MAX_SHORT),
        "checks": [wording.check(identity) for identity in checks[:MAX_SHORT]], "more_checks": max(0, len(checks) - MAX_SHORT),
        "followed": bool(profile and profile.followed), "not_followed": [wording.not_followed(text) for text in not_followed[:MAX_SHORT]],
        "description": wording.visible(snapshot.definition(tool).get("description") or "", 600), "decision": decision(snapshot, tool),
    }


def status_label(snapshot: Snapshot, tool: str) -> str:
    state = snapshot.state(tool)
    if snapshot.off:
        return "Off, the whole server is denied"
    if state.status == "carried" and state.approved_version is not None:
        return f"Carried over from version {state.approved_version}"
    return wording.STATUSES[state.status]


def claims(profile: ToolProfile | None) -> list[dict]:
    """Only hints that promise something. For every other hint MCP already assumes the worst."""
    rows = []
    for hint, (promise, text) in wording.CLAIMS.items():
        if profile and profile.declared.annotations.get(hint) is promise:
            result = profile.annotation_check.get(hint, "unverifiable")
            rows.append({"hint": hint, "text": text, "result": result, "result_label": wording.CLAIM_RESULTS[result]})
    return rows


def decision(snapshot: Snapshot, tool: str, version_id: int | None = None) -> dict | None:
    """The last decision about a tool, in any version or in one."""
    found = snapshot.last_decision(tool, version_id)
    return found and {
        "decision": found.decision, "label": wording.STATUSES[found.decision], "version": found.version_id, "at": found.decided_at,
        "by": wording.name(found.decided_by), "reason": wording.one_line(found.reason, 500),
    }
