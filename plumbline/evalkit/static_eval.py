"""Does the scanner see what a reader of the same code sees? Compares scans with labelled tools.

Input is a JSON list, or {"tools": [...]}, of records like

    {"tool_id": "...", "files": {"server.py": "..."}, "tool": "read_note", "operations": ["fs_read"],
     "arguments": {"name": {"operation": "fs_read", "reach": "limited"}}, "read_only": true, "label_status": "..."}

A tool that the scanner does not find counts as a miss for everything its label says. Operations listed under
`undecided` could not be settled from the code; they count neither for nor against the scanner.
"""
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import get_args

from plumbline.common.schemas import Reach, SinkKind, ToolProfile
from plumbline.evalkit import metrics as m
from plumbline.evalkit.results import NO_SIGNOFF, REPORTS, digests, header, outcome_digest, write_json

QUESTION = "Do the operations, the reach of arguments and the read-only claim that a scan reports agree with a careful reading of the code?"
KINDS: tuple[str, ...] = get_args(SinkKind)
REACHES: tuple[str, ...] = get_args(Reach)
CHANGES_THINGS = {"fs_write", "fs_delete", "exec", "network_write"}
NOT_REPORTED = "not reported"
WIDTH = {"fixed": 0, "limited": 1, "unknown": 2, "open": 3}
NEEDED = {"tool_id", "files", "tool", "operations"}


def read_labels(path: Path) -> list[dict]:
    content = json.loads(path.read_text(encoding="utf-8"))
    records = content["tools"] if isinstance(content, dict) else content
    seen = set()
    for record in records:
        if NEEDED - record.keys():
            raise ValueError(f"{record.get('tool_id', '?')}: missing {', '.join(sorted(NEEDED - record.keys()))}")
        if set(record["operations"]) & set(record.get("undecided") or []):
            raise ValueError(f"{record['tool_id']}: an operation is both labelled and undecided")
        wrong = (set(record["operations"]) | set(record.get("undecided") or [])) - set(KINDS) | {item["reach"] for _, item in labelled_arguments(record)} - set(REACHES)
        if wrong:
            raise ValueError(f"{record['tool_id']}: unknown operation or reach {', '.join(sorted(wrong))}")
        if record["tool_id"] in seen:
            raise ValueError(f"{record['tool_id']} is listed twice")
        seen.add(record["tool_id"])
    return records


def labelled_arguments(record: dict) -> list[tuple[str, dict]]:
    """(argument, {operation, reach}). One argument may reach several operations."""
    return [(name, item) for name, value in (record.get("arguments") or {}).items() for item in (value if isinstance(value, list) else [value])]


def operations(tool: ToolProfile) -> set[str]:
    return {sink.kind for sink in tool.observed.sinks} | {path.operation for path in tool.paths if path.operation}


def reported_reach(tool: ToolProfile, argument: str, operation: str) -> str:
    found = [path.reach for path in tool.paths if path.argument == argument and path.operation == operation]
    return max(found, key=WIDTH.__getitem__, default=NOT_REPORTED)


def says_read_only(tool: ToolProfile) -> bool | None:
    """None: some code could not be followed, so the scan does not claim that the tool only reads."""
    if operations(tool) & CHANGES_THINGS:
        return False
    return True if tool.followed and not tool.observed.unresolved_calls else None


def compare(record: dict, scan: Callable[[dict[str, str], str], tuple]) -> dict:
    row = {"tool_id": record["tool_id"], "tool": record["tool"], "label_status": record.get("label_status", "unlabelled"), "human_signoff": bool(record.get("human_signoff"))}
    wanted, undecided = set(record["operations"]), set(record.get("undecided") or [])
    try:
        tool = scan(record["files"], record["tool_id"])[1].tool(record["tool"])
        problem = "" if tool else "tool not found"
    except Exception as error:
        tool, problem = None, f"{type(error).__name__}: {error}"[:300]
    seen = operations(tool) - undecided if tool else set()
    arguments = [{"argument": name, "operation": item["operation"], "label": item["reach"], "scan": reported_reach(tool, name, item["operation"]) if tool else NOT_REPORTED}
                 for name, item in labelled_arguments(record)]
    return row | {"problem": problem, "followed": tool.followed if tool else None, "operations": sorted(wanted), "undecided": sorted(undecided), "missed_operations": sorted(wanted - seen), "extra_operations": sorted(seen - wanted),
                  "arguments": arguments, "read_only": record.get("read_only"), "scan_says_read_only": says_read_only(tool) if tool else None}


def summarise(rows: list[dict]) -> dict:
    found = [row for row in rows if not row["problem"]]

    def confusion(kinds: tuple[str, ...], group: list[dict]) -> m.Confusion:
        total = m.Confusion()
        for row in group:
            for kind in kinds:
                if kind in row["undecided"]:
                    continue
                label, scan = kind in row["operations"], (kind in row["operations"] and kind not in row["missed_operations"]) or kind in row["extra_operations"]
                total += m.Confusion.of([label], [scan])
        return total

    arguments = [argument for row in rows for argument in row["arguments"]]
    exact = sum(argument["label"] == argument["scan"] for argument in arguments)
    reported = [argument for argument in arguments if argument["scan"] != NOT_REPORTED]
    judged = [row for row in rows if row["read_only"] is not None]
    decided = [row for row in judged if row["scan_says_read_only"] is not None]
    return {
        "tools": len(rows),
        "tools_not_found": m.rate(sum(row["problem"] == "tool not found" for row in rows), len(rows)),
        "scans_that_failed": m.rate(sum(row["problem"] not in ("", "tool not found") for row in rows), len(rows)),
        "tools_not_followed": m.rate(sum(row["followed"] is False for row in found), len(found)),
        "operations": {**{kind: confusion((kind,), rows).as_dict() for kind in KINDS}, "all_kinds": confusion(KINDS, rows).as_dict(), "all_kinds_in_tools_that_were_found": confusion(KINDS, found).as_dict()},
        "reach": {
            "exact": m.rate(exact, len(arguments)), "exact_when_reported": m.rate(exact, len(reported)),
            "argument_not_reported": m.rate(len(arguments) - len(reported), len(arguments)),
            # The dangerous direction: the scan says the code limits something that the caller decides.
            "reported_narrower_than_the_label": m.rate(sum(WIDTH[argument["scan"]] < WIDTH[argument["label"]] for argument in reported), len(reported)),
        },
        "reach_label_and_scan": {label: {scan: Counter(argument["scan"] for argument in arguments if argument["label"] == label)[scan] for scan in (*REACHES, NOT_REPORTED)} for label in REACHES},
        "read_only": {
            "agrees": m.rate(sum(row["scan_says_read_only"] == row["read_only"] for row in decided), len(decided)),
            "no_statement": m.rate(len(judged) - len(decided), len(judged)),
            "said_read_only_but_label_says_it_changes_things": m.rate(sum(row["scan_says_read_only"] is True and not row["read_only"] for row in judged), sum(not row["read_only"] for row in judged)),
        },
        "tools_with_a_difference": [row for row in rows if row["problem"] or row["missed_operations"] or row["extra_operations"] or any(argument["label"] != argument["scan"] for argument in row["arguments"])
                                    or (row["read_only"] is not None and row["scan_says_read_only"] is not None and row["read_only"] != row["scan_says_read_only"])],
    }


def run(labels: Path, *, out: Path | None = None, scan: Callable | None = None) -> dict:
    if scan is None:
        from plumbline.static.scanner import scan_files as scan
    records = read_labels(labels)
    if not records:
        raise ValueError(f"{labels} holds no labelled tools")
    known: dict[str, tuple] = {}

    def once(files: dict[str, str], server_id: str) -> tuple:
        """Tools of one server share their files, so scan them once."""
        key = outcome_digest(files)
        if key not in known:
            known[key] = scan(files, server_id)
        return known[key]

    rows = [compare(record, once) for record in records]
    signed = sum(row["human_signoff"] for row in rows)
    payload = {
        **header("static", "Scanner compared with labelled tools", QUESTION), "digests": digests("static"),
        "labels": {"by_status": dict(Counter(row["label_status"] for row in rows)), "signed_off_by_a_person": m.rate(signed, len(rows)), "note": "" if signed == len(rows) else NO_SIGNOFF},
        **summarise(rows), "servers": len(known), "outcome_digest": outcome_digest(rows),
        "limits": ["Labels come from reading code, not from running it, and may be wrong themselves.", "The tools were chosen for this check. They are not a random sample of MCP servers."],
        "every_tool": rows,
    }
    write_json(out or REPORTS / "static_eval.json", payload)
    return payload
