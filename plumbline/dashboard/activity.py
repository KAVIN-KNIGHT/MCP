"""Calls that went through the proxy: events, sessions, filters and the time added."""
import json
from collections import Counter

from pydantic import ValidationError

from plumbline.common.schemas import AuditEvent
from plumbline.dashboard import wording
from plumbline.dashboard.snapshot import Records

MAX_EVENTS = 2_000       # newest events that filters and timings look at
FILTERS = ("server", "tool", "decision", "reason", "session")
_BINS = (0, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100)


def activity(records: Records, filters: dict[str, str], limit: int = 100) -> dict:
    """Every number on the page describes the same filtered events."""
    recent = _read(records.list_events(MAX_EVENTS))
    wanted = {key: filters[key] for key in FILTERS if filters.get(key)}
    chosen = [(number, event) for number, event in recent if _matches(event, wanted)]
    calls = [event for _, event in chosen if event.method == "tools/call"]
    found = Counter(event.decision for event in calls)
    return {
        "events": [_event(number, event) for number, event in chosen[:limit]], "matching": len(chosen), "looked_at": len(recent), "at_limit": len(recent) >= MAX_EVENTS,
        "sessions": [_session(row) for row in records.sessions(50) if wanted.get("server") in (None, row["server_id"])],
        "options": _options([event for _, event in recent], wanted), "filters": wanted,
        "calls": {"total": len(calls), "allowed": found["ALLOW"], "stopped": found["BLOCK"], "held": found["REVIEW"]}, "latency": _latency(calls),
    }


def _read(rows: list[dict]) -> list[tuple[int, AuditEvent]]:
    """Newest first, numbered from the oldest, so an event keeps its number when newer ones arrive."""
    events = []
    for place, row in enumerate(rows):
        try:
            events.append((len(rows) - place, AuditEvent.model_validate(row)))
        except ValidationError:
            continue
    return events


def _matches(event: AuditEvent, wanted: dict[str, str]) -> bool:
    fields = {"server": event.server_id, "tool": event.tool, "decision": event.decision, "session": event.session_id}
    return all(value in map(wording.reason_code, event.reasons) if key == "reason" else fields[key] == value for key, value in wanted.items())


def _event(number: int, event: AuditEvent) -> dict:
    return {
        "key": f"{event.ts} {number}", "at": event.ts, "server_label": wording.name(event.server_id), "version": event.version_id,
        "tool_label": wording.name(event.tool) if event.tool else "", "what": wording.method(event.method),
        "decision": event.decision, "decision_label": wording.decision(event.method, event.decision), "outcome": wording.OUTCOMES.get(event.approval_outcome, ""),
        "unasked": event.auto_allowed and not event.approval_outcome, "waited": bool(event.approval_outcome), "reasons": [wording.reason(text) for text in event.reasons[:8]], "ms": round(event.latency_ms, 3),
        "details": [[wording.name(key), _detail(value)] for key, value in list(event.args_summary.items())[:20]],
    }


def _detail(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return wording.reason_title(text) if wording.is_code(text) else wording.one_line(text, 120)


def _session(row: dict) -> dict:
    return {
        "id": row["session_id"], "server_label": wording.name(row["server_id"]), "started": row["started_at"], "ended": row["last_event_at"],
        "calls": row["calls"], "allowed": row["allowed"], "stopped": row["stopped"],
    }


def _options(events: list[AuditEvent], wanted: dict[str, str]) -> dict[str, list[dict]]:
    """Filter choices that occur in the events. A chosen value stays in its list even when no event has it any more."""
    here = [event for event in events if wanted.get("server") in (None, event.server_id)]
    servers = {event.server_id for event in events} | {wanted.get("server", "")}
    tools = {event.tool for event in here if event.tool} | {wanted.get("tool", "")}
    reasons = {wording.reason_code(text) for event in here for text in event.reasons} | {wanted.get("reason", "")}
    return {
        "server": [{"value": item, "label": wording.name(item)} for item in sorted(servers) if item],
        "tool": [{"value": item, "label": wording.name(item)} for item in sorted(tools) if item][:1_000],
        "decision": [{"value": key, "label": label} for key, label in wording.DECISIONS.items()],
        "reason": sorted(({"value": item, "label": wording.one_line(wording.reason_title(item), 80)} for item in reasons if item), key=lambda item: item["label"])[:500],
    }


def _latency(calls: list[AuditEvent]) -> dict:
    """Time the proxy added per call. Calls that waited for a person are left out: that wait is not overhead. 0 means not measured."""
    values = sorted(event.latency_ms for event in calls if not event.approval_outcome and event.latency_ms > 0)
    if not values:
        return {"count": 0}
    bins = [{"from": low, "to": high, "count": sum(low <= value < (high or float("inf")) for value in values)} for low, high in zip(_BINS, (*_BINS[1:], None))]
    return {"count": len(values), "waited": sum(bool(event.approval_outcome) for event in calls), "median": round(_rank(values, 50), 3), "p95": round(_rank(values, 95), 3), "bins": bins}


def _rank(values: list[float], percent: int) -> float:
    """Nearest-rank percentile of sorted values: an actual measurement, never a value in between."""
    return values[max(0, -(-percent * len(values) // 100) - 1)]
