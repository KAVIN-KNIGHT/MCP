"""E9, the main experiment: are risky updates found, and how many tools does a person have to look at again?

Follows docs_src/evaluation_protocol.md. Neither Plumbline nor a simpler check sees a label: a pair is scanned and
compared first, and its label is used only to count afterwards.

LIMITS: the code is read, never run, so a label from an advisory or a specification is not confirmed here.
"""
import ast
import concurrent.futures as cf
import json
import multiprocessing
import os
import time
from collections.abc import Callable, Iterable
from multiprocessing.connection import wait
from dataclasses import dataclass
from pathlib import Path

from plumbline.common.schemas import CapabilityProfile, Finding, UpdateDiffReport, VersionPair, now
from plumbline.evalkit import metrics as m
from plumbline.evalkit.results import NO_SIGNOFF, REPORTS, digests, header, outcome_digest, read_json, write_json

QUESTION = ("When an MCP server is updated and its tool definitions stay the same, does Plumbline find the tools that can now do more, "
            "lost a safety check or can no longer be checked, while asking about fewer tools than simpler checks?")
RISKY_GROUPS = {"team_risky": "caught_written_pairs", "security_fix_reversed": "caught_real_fixes", "published_edit": "caught_published_edits"}
MAIN = "main"
TARGETS = {"risky_pairs_caught": 0.60, "tools_asked_about": 0.25}
PAIR_SECONDS = 150          # both scans and the comparison of one pair; the slowest development pair took 60 on a busy computer

PLUMBLINE = "plumbline"
METHOD_NAMES = {PLUMBLINE: "Plumbline", "definition": "Tool definitions", "operation_type": "Operation types", "source_hash": "Source hash", "text_drift": "Text drift", "reachable_code": "Any change in reachable code", "code_or_settings": "Any change in reachable code or settings"}
PATHS, CHECKS, BOTH, BOTH_STRICT = "argument_paths_only", "checks_only", "both", "both_without_lost_evidence_and_not_followed"
UNSURE = {"EVIDENCE_LOST", "NOT_FOLLOWED"}
CHECK_CODES = {"CHECK_REMOVED", "CHECK_CHANGED", "CHECK_ADDED"}
PATH_CODES = {"NEW_REACH", "NEW_OPERATION", "NEW_TARGET", "NEW_UNKNOWN_CALL", "CALL_CHANGED"}
VARIANTS = {
    PATHS: "Only findings that name an argument or an operation.",
    CHECKS: "Only the comparison of checks and settings in reachable code. It is repeated without argument paths, because a check "
            "that is lost on an argument's way is otherwise reported once, as an argument finding.",
    BOTH: "Both comparisons, with the rules for lost evidence and for code that could not be followed.",
    BOTH_STRICT: "Both comparisons without those two rules.",
}


@dataclass(frozen=True)
class Parts:
    """What is measured. Tests put small stand-ins here."""
    scan: Callable[[dict[str, str], str], tuple]                # files, server id -> (scan report, profile, tool definitions)
    baseline: Callable[[CapabilityProfile, list[dict]], object]
    compare: Callable[[object, CapabilityProfile, list[dict]], UpdateDiffReport]
    simpler: dict[str, Callable[..., set[str]]]


def real_parts() -> Parts:
    from plumbline.static.scanner import scan_files
    from plumbline.update.baselines import BASELINES
    from plumbline.update.compare import Baseline, compare_versions
    return Parts(scan=scan_files, baseline=lambda profile, manifest: Baseline(1, profile, manifest), compare=compare_versions, simpler=BASELINES)


# ---------------------------------------------------------------- one pair

def about_an_argument(finding: Finding) -> bool:
    """Findings of the precise comparison name an argument or an operation; the broad one can name neither."""
    return finding.argument is not None or finding.operation is not None


def keep(variant: str, finding: Finding) -> bool:
    precise = finding.code in PATH_CODES | CHECK_CODES and about_an_argument(finding)
    broad = finding.code in CHECK_CODES | {"NEW_TARGET"} and not about_an_argument(finding)
    return {PATHS: precise, CHECKS: broad, BOTH_STRICT: precise or broad, BOTH: precise or broad or finding.code in UNSURE}[variant]


def regraded(report: UpdateDiffReport, variant: str) -> set[str]:
    """Tools that still need a decision when only some findings are kept."""
    return {tool.tool for tool in report.tools if any(finding.grade != "COSMETIC" and keep(variant, finding) for finding in tool.findings)}


def without_paths(profile: CapabilityProfile) -> CapabilityProfile:
    return profile.model_copy(update={"tools": [tool.model_copy(update={"paths": []}) for tool in profile.tools]})


def evaluate(pair: VersionPair, approved_files: dict[str, str], update_files: dict[str, str], parts: Parts, seen: Callable[[list[str]], None] = lambda names: None) -> dict:
    """Everything that is reported about one pair. Its label is read by `labelled` only, after all decisions are made.

    `seen` is told the approved tools as soon as they are known, in case the rest does not finish.
    """
    clock = time.perf_counter
    start = clock()
    _, approved, approved_tools = parts.scan(approved_files, pair.family)
    middle = clock()
    seen([tool.name for tool in approved.tools])
    _, update, update_tools = parts.scan(update_files, pair.family)
    scanned = clock()
    baseline = parts.baseline(approved, approved_tools)
    report = parts.compare(baseline, update, update_tools)
    compared = clock()

    before, after = {tool.name for tool in approved.tools}, {tool.name for tool in update.tools}
    broad = parts.compare(parts.baseline(without_paths(approved), approved_tools), without_paths(update), update_tools)
    asked = {PLUMBLINE: set(report.asks_about()), **{name: set(check(baseline, update, update_tools)) for name, check in parts.simpler.items()}}
    variants = {name: regraded(broad if name == CHECKS else report, name) for name in VARIANTS}
    common = [tool for tool in report.tools if tool.tool in before & after]
    changed = [tool for tool in common if tool.code_changed]
    row = {
        "pair_id": pair.pair_id, "group": pair.group, "family": pair.family, "approved_version": pair.approved.version, "update_version": pair.update.version,
        "tools_in_both": len(before & after), "tools_only_in_update": sorted(after - before), "tools_only_in_approved": sorted(before - after),
        "definitions_changed": sorted(tool.tool for tool in common if tool.definition_changed),
        "code_changed": len(changed), "changed_not_followed": sorted(tool.tool for tool in changed if not tool.followed),
        "asked_because_not_followed": sorted(tool.tool for tool in common if any(finding.code == "NOT_FOLLOWED" and finding.grade != "COSMETIC" for finding in tool.findings)),
        "blocked": sorted(tool.tool for tool in report.tools if tool.grade == "BLOCK"),
        "for_review": sorted(tool.tool for tool in report.tools if tool.grade == "REVIEW"),
        "server_level": sorted({finding.code for finding in report.server_findings if finding.grade != "COSMETIC"}),
        "asked_about": {name: sorted(tools) for name, tools in asked.items()},
        "variants": {name: sorted(tools) for name, tools in variants.items()},
        "findings": grouped_findings(report),
        "timing_s": {"scan_approved": round(middle - start, 4), "scan_update": round(scanned - middle, 4), "compare": round(compared - scanned, 4)},
    }
    return row | labelled(pair, report, {**asked, **variants})


def labelled(pair: VersionPair, report: UpdateDiffReport, flagged: dict[str, set[str]]) -> dict:
    affected, arguments = set(pair.affected_tools), set(pair.affected_arguments)
    # A risky pair whose label names no tool cannot be scored: the protocol asks for the right tool, not for any alarm.
    scored = pair.risky is True and bool(affected)
    named = {finding.argument for tool in report.tools if tool.tool in affected for finding in tool.findings if finding.grade != "COSMETIC"} & arguments
    caught_by = {name: bool(tools & affected) for name, tools in flagged.items()} if scored else None
    return {
        "risky": pair.risky, "change_type": pair.change_type, "label_status": pair.label_status, "human_signoff": pair.human_signoff,
        "affected_tools": sorted(affected), "affected_arguments": sorted(arguments),
        "affected_tools_not_found": sorted(affected - {tool.tool for tool in report.tools}), "caught_by": caught_by,
        "argument_named": bool(named) if scored and caught_by[PLUMBLINE] and arguments else None, "arguments_named": sorted(named) if scored else [],
    }


def grouped_findings(report: UpdateDiffReport) -> list[dict]:
    """Equal findings of several tools are written once, so a server with 400 tools stays readable."""
    found: dict[tuple, set[str]] = {}
    for tool in report.tools:
        for finding in tool.findings:
            found.setdefault((finding.grade, finding.code, finding.argument, finding.operation, finding.detail), set()).add(tool.tool)
    rows = [dict(zip(("grade", "code", "argument", "operation", "detail"), key)) | {"tools": sorted(tools)} for key, tools in found.items()]
    return sorted(rows, key=lambda row: ({"BLOCK": 0, "REVIEW": 1}.get(row["grade"], 2), row["code"], row["argument"] or "", row["operation"] or "", row["detail"]))


def not_evaluated(pair: VersionPair, problem: str, slow: bool, files: tuple[dict, dict], seen: list[str] | None, simpler: Iterable[str]) -> dict:
    """A pair without a comparison. It counts against Plumbline in both directions, and it is never left out.

    In use, a scan that fails or does not end leaves the whole server stopped: every tool is asked about. No tool got a
    grade, and the protocol does not accept a question about the whole server as finding a risky tool: not caught.
    The source hash needs no scan. The other simpler checks do, so they flag nothing here.
    """
    tools = seen if seen is not None else decorated(files[0])
    asked = {PLUMBLINE: tools, **{name: tools if name == "source_hash" else [] for name in simpler}}
    affected = set(pair.affected_tools)
    scored = pair.risky is True and bool(affected)
    return {
        "pair_id": pair.pair_id, "group": pair.group, "family": pair.family, "approved_version": pair.approved.version, "update_version": pair.update.version,
        "slow" if slow else "error": problem[:600], "tools_in_both": len(tools), "tools_counted_from": "the scan of the approved version" if seen is not None else "decorators in the code",
        "tools_only_in_update": [], "tools_only_in_approved": [], "asked_about": {name: sorted(found) for name, found in asked.items()}, "variants": {name: sorted(tools) for name in VARIANTS},
        "risky": pair.risky, "change_type": pair.change_type, "label_status": pair.label_status, "human_signoff": pair.human_signoff, "affected_tools": sorted(affected),
        "affected_arguments": sorted(pair.affected_arguments), "caught_by": {name: name == "source_hash" for name in (*asked, *VARIANTS)} if scored else None,
    }


def decorated(files: dict[str, str]) -> list[str]:
    """Functions with a decorator that ends in `tool`. A rough count for servers whose scan did not get that far."""
    found = set()
    for path, text in files.items():
        if path.endswith(".py"):
            try:
                nodes = list(ast.walk(ast.parse(text)))
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names = [ast.unparse(item.func if isinstance(item, ast.Call) else item) for item in node.decorator_list]
                    if any(name.rpartition(".")[2] == "tool" for name in names):
                        found.add(node.name)
    return sorted(found)


def finished(row: dict) -> bool:
    return "error" not in row and "slow" not in row


# ---------------------------------------------------------------- report groups

def groups_file(split: str) -> Path:
    from plumbline.corpus.pairs import DATA, LISTS
    return DATA / LISTS[split].replace(".json", "_groups.json")


def read_groups(path: Path, pairs: list[VersionPair]) -> dict[str, dict]:
    """How pairs are reported: {pair id: {"report_group", "also_touched", "doubtful"}}, every field optional.

    Pairs outside the "main" group are evaluated and reported on their own, never in a main number. `also_touched` are
    tools that share the changed code but cannot trigger the problem; stopping one is a needless question.
    """
    if not path.is_file():
        return {}
    entries, known = json.loads(path.read_text(encoding="utf-8")), {pair.pair_id: pair for pair in pairs}
    for pair_id, entry in entries.items():
        if pair_id not in known:
            raise ValueError(f"{path.name}: there is no pair {pair_id}")
        if set(entry) - {"report_group", "also_touched", "doubtful"}:
            raise ValueError(f"{path.name}: {pair_id} has unknown fields {sorted(set(entry) - {'report_group', 'also_touched', 'doubtful'})}")
        both = set(entry.get("also_touched", [])) & set(known[pair_id].affected_tools)
        if both:
            raise ValueError(f"{path.name}: {pair_id} lists {sorted(both)} as affected and as only touched")
    return entries


def with_group(row: dict, entry: dict) -> dict:
    """Add how a finished row is reported. This changes nothing about what was found."""
    touched = set(entry.get("also_touched", []))
    needless = {name: sorted(touched & set(tools)) for name, tools in row.get("asked_about", {}).items()}
    return row | {"report_group": entry.get("report_group", MAIN), "also_touched": sorted(touched), "also_touched_and_stopped": needless, "doubtful_label": bool(entry.get("doubtful"))}


# ---------------------------------------------------------------- all pairs

def over_servers(rows: Iterable[dict], count: Callable[[dict], int]) -> dict:
    """A share of the tools in both versions. The second interval treats the tools of one server as related."""
    groups: dict[str, tuple[int, int]] = {}
    for row in rows:
        part, whole = groups.get(row["family"], (0, 0))
        groups[row["family"]] = part + count(row), whole + row["tools_in_both"]
    result = m.rate(sum(part for part, _ in groups.values()), sum(whole for _, whole in groups.values()))
    return result | {"ci95_over_servers": m.bootstrap_groups(groups, m.pooled_ratio), "servers": len(groups)}


def questions(row: dict, method: str, where: str = "asked_about") -> int:
    """Tools of both versions that a method asks about. A tool that is new has to be approved with any method."""
    return len(set(row[where][method]) - set(row["tools_only_in_update"]))


def right_tool(rows: Iterable[dict], method: str) -> dict:
    """Precision and recall over tools. Pairs without a label, or whose label names no tool, are left out."""
    groups: dict[str, m.Confusion] = {}
    pairs = 0
    for row in rows:
        if row["risky"] is None or (row["risky"] and not row["affected_tools"]):
            continue
        pairs += 1
        new, flagged = set(row["tools_only_in_update"]), set(row["asked_about"][method])
        # Without a comparison every tool is asked about, but that is no finding about the right one.
        flagged = flagged if finished(row) else flagged - set(row["affected_tools"])
        present = set(row["affected_tools"]) - set(row.get("affected_tools_not_found", ())) - set(row["tools_only_in_approved"])
        tp, fp = len(present & flagged), len(flagged - present - new)
        tools = row["tools_in_both"] + len(present & new)       # a new tool counts only when the label names it
        # An affected tool that the scan did not find is a miss.
        counts = m.Confusion(tp, fp, tools - len(present) - fp, len(row["affected_tools"]) - tp)
        groups[row["family"]] = groups.get(row["family"], m.Confusion()) + counts
    pooled = {name: m.bootstrap_groups(groups, lambda parts, name=name: getattr(sum(parts, m.Confusion()), name)) for name in ("precision", "recall")}
    return sum(groups.values(), m.Confusion()).as_dict() | {f"{name}_ci95_over_servers": interval for name, interval in pooled.items()} | {"pairs": pairs}


def caught(rows: Iterable[dict], method: str) -> dict:
    """Risky pairs where a tool that the label names needs a decision. A pair that failed is a miss."""
    rows = [row for row in rows if row["risky"] is True and row["affected_tools"]]
    return m.rate(sum(bool(row.get("caught_by") and row["caught_by"][method]) for row in rows), len(rows))


def summarise(rows: list[dict]) -> dict:
    """The main numbers, and every other report group on its own."""
    main = [row for row in rows if row["report_group"] == MAIN]
    done = [row for row in main if finished(row)]
    by_group = {group: [row for row in main if row["group"] == group] for group in (*RISKY_GROUPS, "team_harmless", "ordinary_update")}
    ordinary, harmless = by_group["ordinary_update"], by_group["team_harmless"]
    risky = [row for group in RISKY_GROUPS for row in by_group[group]]
    names = {name: METHOD_NAMES.get(name, name) for name in (main[0]["asked_about"] if main else METHOD_NAMES)}

    def measures(method: str, where: str) -> dict:
        return {
            "risky_pairs_caught": caught(risky, method),
            **{shown: caught(by_group[group], method) for group, shown in RISKY_GROUPS.items() if by_group[group]},
            "tools_asked_about_in_ordinary_updates": over_servers(ordinary, lambda row: questions(row, method, where)),
            "harmless_pairs_with_a_stopped_tool": m.rate(sum(bool(row[where][method]) for row in harmless), len(harmless)),
        }

    others = {name: [row for row in rows if row["report_group"] == name] for name in dict.fromkeys(row["report_group"] for row in rows) if name != MAIN}
    return {
        "methods": {shown: measures(name, "asked_about") for name, shown in names.items()},
        "right_tool": {shown: right_tool([row for row in main if row["group"] != "ordinary_update"], name) for name, shown in names.items()},
        "what_each_part_adds": {"full_method": measures(PLUMBLINE, "asked_about"), **{name: measures(name, "variants") for name in VARIANTS}},
        "variants_explained": VARIANTS,
        "right_argument": right_argument(done),
        "tools_that_only_share_changed_code": {shown: only_touched(done, name) for name, shown in names.items()} if any(row["also_touched"] for row in done) else None,
        "doubtful_labels": doubtful(risky),
        "ordinary_updates": ordinary_details(ordinary),
        "reasons": {group: reasons([row for row in members if finished(row)]) for group, members in by_group.items() if members},
        "plumbline_and_each_simpler_check": {shown: head_to_head(risky, name) for name, shown in names.items() if name != PLUMBLINE},
        "missed": missed(risky),
        "other_report_groups": {name: other_group(members, names) for name, members in others.items()},
        "timing": timing(done),
    }


def other_group(rows: list[dict], names: dict[str, str]) -> dict:
    done = [row for row in rows if finished(row)]
    return {
        "pairs": len(rows), "note": "Reported on its own. In no main number.",
        "risky_pairs_caught": {shown: caught(rows, name) for name, shown in names.items()}, "right_tool": right_tool(rows, PLUMBLINE), "right_argument": right_argument(done),
        "tools_that_only_share_changed_code": only_touched(done, PLUMBLINE), "reasons": reasons(done),
        "missed": missed(rows),
    }


def only_touched(rows: list[dict], method: str) -> dict:
    """Tools that reach the changed code but cannot trigger the problem: how many are stopped without need."""
    return m.rate(sum(len(row["also_touched_and_stopped"].get(method, [])) for row in rows), sum(len(row["also_touched"]) for row in rows))


def doubtful(risky: list[dict]) -> dict:
    sure = [row for row in risky if not row["doubtful_label"]]
    return {"risky_pairs_with_a_doubtful_label": len(risky) - len(sure), "caught_without_them": caught(sure, PLUMBLINE)}


def missed(rows: list[dict]) -> list[dict]:
    """The scored pairs behind the gap between `caught` and all. An unlabelled pair cannot be missed."""
    kept = ("pair_id", "group", "change_type", "affected_tools", "affected_tools_not_found", "error", "slow")
    return [{key: row.get(key) for key in kept} | {"other_tools_flagged": row.get("asked_about", {}).get(PLUMBLINE, [])[:10]}
            for row in rows if row["risky"] is True and row["affected_tools"] and not (row.get("caught_by") and row["caught_by"][PLUMBLINE])]


def right_argument(rows: list[dict]) -> dict:
    """Among caught pairs whose label names an argument, how often a finding on an affected tool names it."""
    asked = [row for row in rows if row["argument_named"] is not None]
    return {"caught_pairs_where_it_is_named": m.rate(sum(row["argument_named"] for row in asked), len(asked)),
            "labelled_arguments_named": m.rate(sum(len(row["arguments_named"]) for row in asked), sum(len(row["affected_arguments"]) for row in asked))}


def ordinary_details(rows: list[dict]) -> dict:
    """Ordinary updates in more detail, split by what an AI reading of them said when there is one.

    An update in which the scan finds no tool raises no question about one. That is a gap in the scan and not a quiet
    update, so it is counted here and left out of the rates over updates.
    """
    updates, empty = len(rows), [row["pair_id"] for row in rows if finished(row) and not row["tools_in_both"]]
    unfinished = [row["pair_id"] for row in rows if not finished(row)]
    rows = [row for row in rows if finished(row) and row["tools_in_both"]]
    asked = [questions(row, PLUMBLINE) for row in rows]
    details = {
        "updates": updates, "updates_where_the_scan_found_no_tool": m.rate(len(empty), updates), "no_tool_found_in": empty,
        "updates_that_were_not_evaluated": m.rate(len(unfinished), updates), "note": "The lines below are about the updates that were evaluated and have tools.", "tools_in_both_versions": sum(row["tools_in_both"] for row in rows),
        "tools_whose_code_changed": over_servers(rows, lambda row: row["code_changed"]),
        # The scan can lose track of a whole tool, or the comparison of one target in it. Each notices cases the other does not.
        "tools_changed_but_not_fully_followed": over_servers(rows, lambda row: len({*row["changed_not_followed"], *row["asked_because_not_followed"]})),
        "tools_asked_about_because_not_followed": over_servers(rows, lambda row: len(row["asked_because_not_followed"])),
        "updates_without_a_question_about_a_tool": m.rate(asked.count(0), len(rows)),
        "updates_with_a_question_about_the_whole_server": m.rate(sum(bool(row["server_level"]) for row in rows), len(rows)),
        "updates_without_any_question": m.rate(sum(not count and not row["server_level"] for count, row in zip(asked, rows)), len(rows)),
        "tools_asked_about_per_update": m.summary(asked, 2),
    }
    for name, value in (("read_as_risky", True), ("read_as_harmless", False)):
        part = [row for row in rows if row["risky"] is value]
        if part:
            details[name] = {"updates": len(part), "tools_asked_about": over_servers(part, lambda row: questions(row, PLUMBLINE)),
                             "updates_with_a_stopped_tool": m.rate(sum(bool(row["asked_about"][PLUMBLINE]) for row in part), len(part)),
                             **({"caught": caught(part, PLUMBLINE)} if value else {})}
    return details


def reasons(rows: list[dict]) -> dict:
    """How many tools, and in how many updates, each kind of finding asks about."""
    tools: dict[str, set[tuple]] = {}
    updates: dict[str, set[str]] = {}
    for row in rows:
        for finding in row["findings"]:
            if finding["grade"] != "COSMETIC":
                tools.setdefault(finding["code"], set()).update((row["pair_id"], tool) for tool in finding["tools"])
                updates.setdefault(finding["code"], set()).add(row["pair_id"])
        for code in row["server_level"]:
            updates.setdefault(f"{code}, whole server", set()).add(row["pair_id"])
    order = sorted(updates, key=lambda code: (-len(tools.get(code, ())), code))
    return {code: {"tools": len(tools.get(code, ())), "updates": len(updates[code])} for code in order}


def head_to_head(rows: list[dict], other: str) -> dict:
    """The same risky pairs seen by both methods."""
    results = [(row["caught_by"][PLUMBLINE], row["caught_by"][other]) for row in rows if row.get("caught_by")]
    return {"both": results.count((True, True)), "only_plumbline": results.count((True, False)), "only_the_other": results.count((False, True)), "neither": results.count((False, False))}


def timing(rows: list[dict]) -> dict:
    scans = [row["timing_s"][side] for row in rows for side in ("scan_approved", "scan_update")]
    return {"scan_one_version_s": m.summary(scans, 3), "compare_two_versions_s": m.summary([row["timing_s"]["compare"] for row in rows], 3)}


def labels(pairs: list[VersionPair]) -> dict:
    counts: dict[str, int] = {}
    for pair in pairs:
        counts[pair.label_status] = counts.get(pair.label_status, 0) + 1
    signed = sum(pair.human_signoff for pair in pairs)
    return {"by_status": counts, "signed_off_by_a_person": m.rate(signed, len(pairs)), "note": "" if pairs and signed == len(pairs) else NO_SIGNOFF}


# ---------------------------------------------------------------- the experiment

class NotFrozen(ValueError):
    """The held-out set may be used only once the rules are frozen."""


def default_path(split: str, folder: Path = REPORTS) -> Path:
    return folder / f"e9_{split}.json"


def check_heldout(confirm_frozen: bool, out: Path, repeat_reason: str) -> list[dict]:
    """Earlier held-out runs. A second run needs a reason, because looking twice at a test set weakens it."""
    if not confirm_frozen:
        raise NotFrozen("The held-out pairs are used once, after plumbline/static and plumbline/update are frozen. Add --confirm-frozen if they are.")
    earlier = read_json(out)
    if earlier is None and out.exists():
        raise NotFrozen(f"{out.name} exists but cannot be read. Move it away first, so that an earlier held-out run is not lost.")
    if earlier is None:
        return []
    if not repeat_reason.strip():
        raise NotFrozen(f"{out.name} already holds a held-out run started at {earlier.get('started_at', 'an unknown time')}. Give --repeat-reason to run again; the reason becomes part of the result.")
    return [*earlier.get("earlier_runs", []), {key: earlier.get(key) for key in ("started_at", "status", "digests", "outcome_digest", "repeat_reason", "headline")}]


def run(split: str = "development", *, confirm_frozen: bool = False, repeat_reason: str = "", out: Path | None = None, cache_dir: Path | None = None,
        offline: bool = False, jobs: int | None = None, group: str | None = None, pairs: list[VersionPair] | None = None,
        load: Callable[[VersionPair], tuple[dict, dict]] | None = None, parts: Parts | None = None, groups: Path | None = None,
        seconds: float = PAIR_SECONDS, isolate: bool = True) -> dict:
    """Run one split and write the result. `pairs`, `load`, `parts`, `groups` and `isolate` are changed only by tests."""
    if split not in ("development", "heldout"):
        raise ValueError("split must be development or heldout")
    out = out or default_path(split)
    earlier = check_heldout(confirm_frozen, out, repeat_reason) if split == "heldout" else []
    first = {**header("E9", f"E9 update comparison, {split} pairs", QUESTION), "split": split, "started_at": now(),
             "digests": digests("static", "update", "common", "evalkit")}
    if pairs is None:
        from plumbline.corpus.pairs import load_pairs
        pairs = load_pairs(split, group)
    if not pairs:
        raise ValueError(f"There are no {split} pairs yet")
    if any(pair.split != split for pair in pairs):
        raise ValueError(f"A pair of another split is in the {split} list")

    reported = read_groups(groups or groups_file(split), load_all(pairs, split, group))
    load, jobs = load or Loader(cache_dir, offline), jobs or max(1, min(8, (os.cpu_count() or 2) - 2))
    order = largest_first(pairs, load, jobs)
    if split == "heldout":
        first |= {"confirmed_frozen": True, "repeat_reason": repeat_reason, "earlier_runs": earlier}
        # Written before the first pair is evaluated, so a run that crashes cannot be forgotten.
        write_json(out, {**first, "status": "Held-out run started but not finished."})
    rows = sorted((with_group(row, reported.get(row["pair_id"], {})) for row in (run_all(order, load, parts, jobs, seconds) if isolate else run_here(order, load, parts))), key=lambda row: row["pair_id"])
    changed = [name for name, digest in digests("static", "update").items() if first["digests"][name] != digest]
    if changed and split == "heldout":
        raise RuntimeError(f"{' and '.join(changed)} changed while the experiment was running, so the result would mix two versions. Run it again.")
    result = summarise(rows)
    payload = {
        **first, "created_at": now(),
        "status": "Held-out test." if split == "heldout" else "Development pairs. The rules were adjusted while looking at them, so these numbers show progress and are not a test.",
        "code_changed_during_the_run": changed, "outcome_digest": outcome_digest([{key: value for key, value in row.items() if key != "timing_s"} for row in rows]),
        "headline": headline(result), "pairs_by_report_group": {name: sum(row["report_group"] == name for row in rows) for name in dict.fromkeys(row["report_group"] for row in rows)}, "pairs_by_group": {name: sum(pair.group == name for pair in pairs) for name in dict.fromkeys(pair.group for pair in pairs)},
        "servers": len({pair.family for pair in pairs}), "labels": labels(pairs), "errors": [{"pair_id": row["pair_id"], "error": row["error"]} for row in rows if "error" in row],
        "seconds_per_pair_at_most": seconds, "slow": [{"pair_id": row["pair_id"], "slow": row["slow"], "tools": row["tools_in_both"], "tools_counted_from": row["tools_counted_from"]} for row in rows if "slow" in row],
        **result, "limits": limits(rows), "pairs": rows,
    }
    write_json(out, payload)
    return payload


def headline(result: dict) -> dict:
    """The two main measures next to the targets of the plan."""
    ours, hashed = result["methods"].get("Plumbline", {}), result["methods"].get("Source hash", {})
    risky, asked = ours["risky_pairs_caught"], ours["tools_asked_about_in_ordinary_updates"]
    return {
        "risky_pairs_caught": risky, **{shown: ours[shown] for shown in RISKY_GROUPS.values() if shown in ours}, "target_at_least": TARGETS["risky_pairs_caught"], "catching_target_met": None if risky["rate"] is None else risky["rate"] >= TARGETS["risky_pairs_caught"],
        "tools_asked_about_in_ordinary_updates": asked, "target_at_most": TARGETS["tools_asked_about"], "asking_target_met": None if asked["rate"] is None else asked["rate"] <= TARGETS["tools_asked_about"],
        "source_hash_asks_about": hashed.get("tools_asked_about_in_ordinary_updates"),
    }


def limits(rows: list[dict]) -> list[str]:
    unnamed = sum(row["risky"] is True and not row["affected_tools"] for row in rows)
    failed = sum(not finished(row) for row in rows)
    texts = [
        "The code of each version is read, not run. A tool that is not flagged is not proven safe.",
        "Pairs that were written for this test show whether a kind of change is found, not how common it is.",
        "New or changed texts were judged with the fixed rules, without the trained text model.",
        "Questions about start-up code and dependencies are counted per update, not per tool.",
    ]
    if unnamed:
        texts.append(f"{unnamed} risky pairs have a label that names no tool. They are not scored.")
    if failed:
        texts.append(f"{failed} pairs have no comparison because the scan failed or took more than {PAIR_SECONDS} seconds. Every tool of such a pair counts as asked about, because the whole server stays stopped, "
                     "and a risky one counts as not caught, because no tool was graded. How long a scan takes depends on the machine.")
    return texts


@dataclass(frozen=True)
class Loader:
    """Reads both versions of a pair as text. A class, so that worker processes can receive it."""
    cache_dir: Path | None = None
    offline: bool = False

    def __call__(self, pair: VersionPair) -> tuple[dict[str, str], dict[str, str]]:
        from plumbline.corpus.pairs import materialize
        return materialize(pair, self.cache_dir, offline=self.offline)


def load_all(pairs: list[VersionPair], split: str, group: str | None) -> list[VersionPair]:
    """All pairs of the split, so that running one group does not make the entries of the others look wrong."""
    if group is None:
        return pairs
    from plumbline.corpus.pairs import load_pairs
    return load_pairs(split)


# ---------------------------------------------------------------- running it

def size_of(pair: VersionPair, load: Callable) -> tuple[int, str]:
    try:
        return sum(len(text) for files in load(pair) for text in files.values()), ""
    except Exception as error:
        return 0, f"{pair.pair_id}: {type(error).__name__}: {error}"[:300]


def largest_first(pairs: list[VersionPair], load: Callable, jobs: int) -> list[VersionPair]:
    """The order to run in. Also makes sure that all code is at hand before anything is evaluated."""
    if isinstance(load, Loader) and jobs > 1:
        with cf.ProcessPoolExecutor(jobs) as pool:
            sizes = list(pool.map(size_of, pairs, [load] * len(pairs), chunksize=4))
    else:
        sizes = [size_of(pair, load) for pair in pairs]
    problems = [problem for _, problem in sizes if problem]
    if problems:
        raise ValueError(f"Nothing was evaluated, because code is missing for {len(problems)} of {len(pairs)} pairs. {' | '.join(problems[:5])}")
    return [pair for _, pair in sorted(zip(sizes, pairs), key=lambda item: (-item[0][0], item[1].pair_id))]


def run_here(pairs: list[VersionPair], load: Callable, parts: Parts | None) -> list[dict]:
    """The same without processes and without a time limit."""
    rows, parts = [], parts or real_parts()
    for pair in pairs:
        files, seen = load(pair), []
        try:
            rows.append(evaluate(pair, *files, parts, seen=seen.append))
        except Exception as error:
            rows.append(not_evaluated(pair, f"{type(error).__name__}: {error}", False, files, seen[0] if seen else None, parts.simpler))
    return rows


def in_own_process(pair: VersionPair, load: Callable, parts: Parts | None, answer) -> None:
    """Runs in a child process. Sends the approved tools as soon as they are known, then the row or the error."""
    try:
        answer.send(("row", evaluate(pair, *load(pair), parts or real_parts(), seen=lambda names: answer.send(("seen", names)))))
    except BaseException as error:
        answer.send(("error", f"{type(error).__name__}: {error}"))


@dataclass
class _Running:
    pair: VersionPair
    process: multiprocessing.process.BaseProcess
    answer: object
    end: float
    seen: list[str] | None = None


def run_all(pairs: list[VersionPair], load: Callable, parts: Parts | None, jobs: int, seconds: float = PAIR_SECONDS) -> list[dict]:
    """One process per pair, so a pair that hangs or needs too much memory cannot take others with it."""
    context, waiting, running, rows = multiprocessing.get_context("spawn"), list(reversed(pairs)), [], []
    simpler = list((parts or real_parts()).simpler)

    def close(item: _Running, row: dict | None, problem: str = "", slow: bool = False) -> None:
        item.process.kill()
        item.process.join()
        item.answer.close()
        running.remove(item)
        rows.append(row or not_evaluated(item.pair, problem, slow, load(item.pair), item.seen, simpler))

    try:
        while waiting or running:
            while waiting and len(running) < jobs:
                pair = waiting.pop()
                answer, theirs = context.Pipe(duplex=False)
                process = context.Process(target=in_own_process, args=(pair, load, parts, theirs), daemon=True)
                process.start()
                theirs.close()
                running.append(_Running(pair, process, answer, time.monotonic() + seconds))
            ready = wait([item.answer for item in running], timeout=max(0.0, min(item.end for item in running) - time.monotonic()))
            for item in list(running):
                if item.answer in ready:
                    try:
                        kind, content = item.answer.recv()
                    except EOFError:
                        item.process.join(5)
                        close(item, None, f"The process ended without an answer, exit code {item.process.exitcode}")
                        continue
                    if kind == "seen":
                        item.seen = content
                    else:
                        close(item, content if kind == "row" else None, content if kind == "error" else "")
                elif time.monotonic() >= item.end:
                    close(item, None, f"not finished after {seconds:g} seconds", slow=True)
    finally:
        for item in running:
            item.process.kill()
            item.process.join()
    return rows
