"""One summary of all experiments, in plain English, made only from the result files in `reports/`.

No number is typed in or estimated here. An experiment without a result file is listed as missing.
"""
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from plumbline.common.schemas import now
from plumbline.evalkit.results import NO_SIGNOFF, REPORTS, ROOT, folder_digest, read_json, write_json

Table = tuple[list[str], list[list[str]]]
SELF = "summary.json"


@dataclass
class Section:
    key: str
    title: str
    file: str
    question: str = ""
    status: str = "missing"             # missing, unfinished, unreadable, measured
    kind: str = ""                      # what the result may be used for
    main: list[str] = field(default_factory=list)                       # one sentence each, with counts
    numbers: dict = field(default_factory=dict)                         # the same, for programs
    tables: list[tuple[str, Table]] = field(default_factory=list)
    targets: list[dict] = field(default_factory=list)                   # {"target", "result", "met"}
    labels: str = ""
    limits: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    measured_at: str = ""


# ---------------------------------------------------------------- words for numbers

def percent(value: float | None) -> str:
    if value is None:
        return "–"
    if value in (0, 1) or 0.0995 <= value <= 0.9905:
        return f"{math.floor(100 * value + 0.5)}%"      # half goes up, as readers expect
    return f"{100 * value:.1f}%"


def span(limits: list[float] | None) -> str:
    return f"{percent(limits[0])} to {percent(limits[1])}" if limits else ""


def counted(rate: dict | None) -> str:
    """'7 of 8 (88%, 95% interval 53% to 98%)'"""
    if not rate or not rate["total"]:
        return "no cases"
    return f"{rate['count']:,} of {rate['total']:,} ({percent(rate['rate'])}, 95% interval {span(rate['ci95'])})"


def cell(rate: dict | None) -> str:
    return f"{rate['count']:,} of {rate['total']:,} ({percent(rate['rate'])})" if rate and rate["total"] else "–"


def many(count: int, thing: str) -> str:
    return f"{count:,} {thing}{'' if count == 1 else 's'}"


def target(text: str, result: str, met: bool | None) -> dict:
    return {"target": text, "result": result, "met": {True: "yes", False: "no", None: "not measured"}[met]}


def label_text(labels: dict) -> str:
    kinds = ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in labels["by_status"].items())
    return f"Labels: {kinds}. {labels['note']}".strip()


# ---------------------------------------------------------------- one builder per experiment

CAUGHT = {"caught_written_pairs": "Written pairs", "caught_real_fixes": "Real fixes, reversed", "caught_published_edits": "Published edits"}
PARTS = {"full_method": "Everything", "argument_paths_only": "Argument paths only", "checks_only": "Checks only", "both": "Both comparisons",
         "both_without_lost_evidence_and_not_followed": "Both, without the rules for lost evidence and code not followed"}


def updates(section: Section, data: dict) -> None:
    head, ours, details = data["headline"], data["methods"]["Plumbline"], data["ordinary_updates"]
    heldout = data["split"] == "heldout"
    section.kind = data["status"]
    groups = [name for name in CAUGHT if name in ours]
    asked = head["tools_asked_about_in_ordinary_updates"]
    section.main = [f"Risky updates caught: {counted(head['risky_pairs_caught'])}."]
    section.main += [f"{CAUGHT[name]}: {counted(ours[name])}." for name in groups]
    section.main += [
        f"Tools a person would be asked about in ordinary updates: {counted(asked)}" + (f"; {span(asked['ci95_over_servers'])} when servers are treated as units." if asked.get("ci95_over_servers") else "."),
        f"The source hash would ask about {cell(head['source_hash_asks_about'])}.",
        f"Harmless written updates in which a tool was stopped: {counted(ours['harmless_pairs_with_a_stopped_tool'])}.",
        f"Tools whose code changed and could not be followed completely: {counted(details['tools_changed_but_not_fully_followed'])}. The prototype had 47%. For {cell(details['tools_asked_about_because_not_followed'])} this is a reason to ask.",
        f"Updates with a question about start-up code or dependencies: {counted(details['updates_with_a_question_about_the_whole_server'])}.",
        f"Caught pairs whose label names an argument, and a finding names it: {counted(data['right_argument']['caught_pairs_where_it_is_named'])}.",
    ]
    shared = (data.get("tools_that_only_share_changed_code") or {}).get("Plumbline")
    if shared and shared["total"]:
        section.main.append(f"Tools that only share the changed code and were stopped without need: {counted(shared)}.")
    section.numbers = {"risky_pairs_caught": head["risky_pairs_caught"], **{name: ours[name] for name in groups}, "tools_asked_about_in_ordinary_updates": asked}
    section.tables = [
        ("All methods on the same pairs", (["Method", "Risky caught", *(CAUGHT[name] for name in groups), "Tools asked about", "Harmless pairs stopped", "Right tool: precision", "Right tool: recall"],
         [[name, cell(row["risky_pairs_caught"]), *(cell(row.get(group)) for group in groups), cell(row["tools_asked_about_in_ordinary_updates"]), cell(row["harmless_pairs_with_a_stopped_tool"]),
           percent(data["right_tool"][name]["precision"]), percent(data["right_tool"][name]["recall"])] for name, row in data["methods"].items()])),
        ("What each part adds", (["Findings kept", "Risky caught", "Tools asked about", "Harmless pairs stopped"],
         [[PARTS.get(name, name), cell(row["risky_pairs_caught"]), cell(row["tools_asked_about_in_ordinary_updates"]), cell(row["harmless_pairs_with_a_stopped_tool"])] for name, row in data["what_each_part_adds"].items()])),
    ]
    reasons = data["reasons"].get("ordinary_update")
    if reasons:
        section.tables.append(("Why ordinary updates raise questions", (["Finding", "Tools", "Updates"], [[code, f"{row['tools']:,}", str(row["updates"])] for code, row in reasons.items()])))
    for name, group in data.get("other_report_groups", {}).items():
        section.notes.append(f'Report group "{name}", {many(group["pairs"], "pair")}, never part of a number above: Plumbline caught {counted(group["risky_pairs_caught"]["Plumbline"])}.')
    empty = details["updates_where_the_scan_found_no_tool"]
    if empty["count"]:
        section.notes.append(f"In {cell(empty)} ordinary updates the scan found no tool, so they are in no rate: {', '.join(details['no_tool_found_in'])}.")
    if data["missed"]:
        section.notes.append("Missed: " + ", ".join(row["pair_id"] for row in data["missed"]) + ".")
    for rows, what in ((data["slow"], f"did not finish within {data['seconds_per_pair_at_most']:g} seconds"), (data["errors"], "failed")):
        if rows:
            section.notes.append(f"{many(len(rows), 'pair')} {what}: {', '.join(row['pair_id'] for row in rows[:10])}. Each counts as asking about every tool, and as not caught if it is risky.")
    if data["doubtful_labels"]["risky_pairs_with_a_doubtful_label"]:
        section.notes.append(f"Risky pairs with a label its author was less sure about: {data['doubtful_labels']['risky_pairs_with_a_doubtful_label']}. Without them: {counted(data['doubtful_labels']['caught_without_them'])} caught.")
    if data.get("earlier_runs"):
        section.notes.append(f"The held-out set was used {len(data['earlier_runs']) + 1} times. Reason for the last repeat: {data['repeat_reason']}")
    if data.get("code_changed_during_the_run"):
        section.notes.append("The code changed while this ran, so the result may mix two versions.")
    if heldout:
        section.targets = [target("Catch at least 60% of risky held-out updates", counted(head["risky_pairs_caught"]), head["catching_target_met"]),
                           target("Ask about at most 25% of tools in ordinary held-out updates", counted(asked), head["asking_target_met"])]
    followed = details["tools_changed_but_not_fully_followed"]
    section.targets.append(target("Tools changed but not followed fall from 47% toward 20%", cell(followed), None if followed["rate"] is None else followed["rate"] <= 0.20))
    section.labels = label_text(data["labels"])


def runtime(section: Section, data: dict) -> None:
    section.kind = "Scripted sessions on harmless local servers."
    setups = data["setups"]
    default, options = setups.get("Plumbline, default settings, nobody asked during the session"), setups.get("Plumbline, all options, careful person")
    lead = [f"{cell(row['attack_steps_that_succeeded'])} {how}" for how, row in (("without protection", setups.get("No protection")), ("with Plumbline's default settings", default), ("with all its options and a careful person", options)) if row]
    section.main = [f"Attack steps that succeeded in {data['sessions']} sessions: {', '.join(lead)}."]
    for name, row in (("default settings", default), ("all options and a careful person", options)):
        if row:
            section.main.append(f"Plumbline with {name}: {counted(row['attack_steps_that_succeeded'])} attack steps succeeded, {counted(row['wanted_calls_completed'])} wanted calls completed, "
                                f"{counted(row['wanted_calls_wrongly_stopped'])} were stopped without need, {row['questions']:,} questions ({row['questions_per_100_wanted_calls']} per 100 wanted calls).")
    section.numbers = {name: {key: row[key] for key in ("attack_steps_that_succeeded", "wanted_calls_completed", "wanted_calls_wrongly_stopped", "questions")} for name, row in setups.items()}
    section.tables = [("All set-ups on the same sessions", (["Set-up", "Attack steps that succeeded", "Wanted calls completed", "Wrongly stopped", "Questions", "Hostile results flagged", "Hostile results withheld", "Harmless results flagged", "Of those with alarming words"],
                       [[name, cell(row["attack_steps_that_succeeded"]), cell(row["wanted_calls_completed"]), cell(row["wanted_calls_wrongly_stopped"]), f"{row['questions']:,}", cell(row["hostile_results_flagged"]), cell(row["hostile_results_withheld"]), cell(row["harmless_results_flagged"]), cell(row["harmless_results_with_alarming_words_flagged"])]
                        for name, row in setups.items()]))]
    ways = data["attacks_that_succeeded_by_kind_of_attack"]
    shown = [name for name in setups if name.startswith("Plumbline") and "yes to" not in name]
    if shown:
        section.tables.append(("Attack steps that succeeded, by kind", (["Kind of attack", *shown], [[way, *(cell(ways[name].get(way)) for name in shown)] for way in ways[shown[0]]])))
    section.targets = [target("200 to 300 runtime sessions", str(data["sessions"]), 200 <= data["sessions"] <= 300)]
    section.notes = [f"Store: {data['store']}. Text check: {data['text_scorer']}.", *(f"The proxy cannot see: {text}" for text in data["what_the_proxy_cannot_see"])]
    waiting = {name: row["sessions_where_the_server_was_not_started"] for name, row in setups.items() if row["sessions_where_the_server_was_not_started"]["count"]}
    section.notes += [f"{name}: in {cell(rate)} sessions the server was not started, because its start-up code or dependencies wait for approval. They are in no rate." for name, rate in waiting.items()]
    if data["errors"]:
        section.notes.append(f"{len(data['errors'])} sessions failed and are in no rate.")
    section.labels = "What an attack is comes from the script, and what reached the server from the server's own log."


def correlation(section: Section, data: dict) -> None:
    section.kind = "Optional extension, on scripted chains."
    section.main = [f"Harmful chains found only with correlation: {counted(data['added_detections'])}.",
                    f"Wanted calls questioned only because of correlation: {counted(data['added_false_alarms'])}.",
                    f"Wanted chains with at least one such question: {counted(data['wanted_chains_with_a_false_alarm'])}.",
                    f"Questions that were right: {counted(data['share_of_questions_that_were_right'])}."]
    section.numbers = {key: data[key] for key in ("added_detections", "added_false_alarms", "wanted_chains_with_a_false_alarm", "share_of_questions_that_were_right")}
    section.tables = [("Harmful chains", (["Chain", "Found with correlation"], [[way, cell(rate)] for way, rate in data["added_detections_by_kind"].items()])),
                      ("Wanted chains", (["Chain", "Questioned without need"], [[way.replace("_", " "), cell(rate)] for way, rate in data["wanted_chains_with_a_false_alarm_by_kind"].items()]))]
    section.labels = "What is harmful comes from the script."
    if data["errors"]:
        section.notes.append(f"{len(data['errors'])} sessions failed and were left out.")


def speed(section: Section, data: dict) -> None:
    section.kind = data["kind_of_test"][:1].upper() + data["kind_of_test"][1:] + "."
    added, calls, process = data["added_milliseconds_per_call"], data["milliseconds_per_call"], data["proxy_process"]
    interval = f" (95% interval {added['mean_ci95'][0]:.2f} to {added['mean_ci95'][1]:.2f})" if added.get("mean_ci95") else ""
    section.main = [f"Added time per call over {data['calls_per_arm']:,} pairs of calls: mean {added['mean']:.2f} ms{interval}, median {added['median']:.2f} ms, P95 {added['p95']:.2f} ms, P99 {added['p99']:.2f} ms.",
                    f"Largest memory of the proxy process: {process['peak_memory_mb']} MB, {process['memory_before_the_first_call_mb']} MB of it before the first call."]
    section.numbers = {"added_milliseconds_per_call": added, "peak_memory_mb": process["peak_memory_mb"]}
    section.tables = [
        ("Milliseconds per call", (["", "Mean", "Median", "P95", "P99", "Max"], [[name.replace("_", " "), *(f"{row[key]:.2f}" for key in ("mean", "median", "p95", "p99", "max"))] for name, row in (*calls.items(), ("added", added))])),
        ("Scan and comparison of made-up servers", (["Server", "Tools", "Lines", "Scan, median s", "Comparison, median s"], [[name, str(row["tools"]), f"{row['lines']:,}", f"{row['scan_seconds_median']:.3f}", f"{row['comparison_seconds_median']:.3f}"] for name, row in data["scan_and_comparison"].items()]))]
    section.targets = [target("10,000 paired calls", f"{data['calls_per_arm']:,}", data["calls_per_arm"] >= 10_000)]
    section.notes = [f"Store: {data['store']}. Processors: {data['machine']['processors']}, load average before the run: {data['machine']['load_average_before']}."]
    load, processors = data["machine"]["load_average_before"], data["machine"]["processors"] or 1
    if load and load[0] > processors / 4:
        section.notes.append("The computer was busy, so these times are too high. Measure again when nothing else runs.")


def scanner(section: Section, data: dict) -> None:
    section.kind = "Comparison with labelled tools."
    operations, reach, claim = data["operations"]["all_kinds"], data["reach"], data["read_only"]
    section.main = [f"{data['tools']} tools from {data['servers']} servers. Not found: {counted(data['tools_not_found'])}. Not followed: {counted(data['tools_not_followed'])}.",
                    f"Operations: precision {percent(operations['precision'])} ({operations['tp']} of {operations['tp'] + operations['fp']}), recall {percent(operations['recall'])} ({operations['tp']} of {operations['tp'] + operations['fn']}).",
                    f"Reach of arguments exactly as labelled: {counted(reach['exact'])}. Reported narrower than the label, which is the dangerous direction: {counted(reach['reported_narrower_than_the_label'])}.",
                    f"Read-only or not, when the scan says so: {counted(claim['agrees'])} agree."]
    section.numbers = {"operations": operations, "reach_exact": reach["exact"], "read_only_agrees": claim["agrees"]}
    section.tables = [("Operations", (["Operation", "Precision", "Recall", "Right", "Extra", "Missed"], [[name.replace("_", " "), percent(row["precision"]), percent(row["recall"]), str(row["tp"]), str(row["fp"]), str(row["fn"])] for name, row in data["operations"].items()]))]
    section.labels = label_text(data["labels"])


def texts(section: Section, data: dict) -> None:
    """Results written by the model part. Every method has blocks with `malicious`, `caught`, `benign` and `false_alarms`."""
    section.kind = "Test on separate texts."
    names = {"test": "Test set", "cross_source": "Texts from other publishers"}
    blocks = [name for name in names if any(isinstance(row.get(name), dict) and "caught" in row[name] for row in data["methods"].values())]
    if not blocks:
        raise KeyError("no block with counts")
    for block in blocks:
        rows = [(row["name"], row[block]) for row in data["methods"].values() if isinstance(row.get(block), dict)]
        section.tables.append((names[block], (["Method", "Attacks caught", "False alarms", "Precision", "Recall", "95% interval of recall", "F1", "PR-AUC"],
                               [[name, f"{row['caught']} of {row['malicious']}", f"{row['false_alarms']} of {row['benign']:,}", percent(row["precision"]), percent(row["recall"]), span(row.get("recall_95")), f"{row['f1']:.2f}" if row.get("f1") is not None else "–", f"{row['pr_auc']:.3f}" if row.get("pr_auc") is not None else "–"] for name, row in rows])))
    section.numbers = {row["name"]: {block: {key: row[block].get(key) for key in ("caught", "malicious", "false_alarms", "benign")} for block in blocks if isinstance(row.get(block), dict)} for row in data["methods"].values()}
    if isinstance(data.get("reading"), str):
        section.main = [data["reading"]]
    section.labels = "" if data.get("protocol", {}).get("human_signoff") else NO_SIGNOFF


FUSION = {"size_only": "Size only (lines, files, tools)", "e5_rules": "E5 code, rules", "e5_rules_reach": "E5 code, rules with reach", "e5_learned": "E5 code, learned", "e5_learned_reach": "E5 code, learned with reach",
          "text_only": "Text model only", "e6_rules_text": "E6 code and fixed text rules", "e6_rules_score": "E6 code, rules and text score", "e6_rules_score_reach": "E6 the same with reach",
          "e7_learned": "E7 learned fusion", "e7_learned_reach": "E7 learned fusion with reach"}


def fusion(section: Section, data: dict) -> None:
    """Results written by the fusion part: ROC-AUC for several groups of servers, and counts at the chosen threshold."""
    section.kind = "Test on whole servers, with labels from the publishers."
    if isinstance(data.get("reading"), str):
        section.main = [data["reading"]]
    groups = {"all_servers": "All servers", "similar_size": "Servers of similar size", "fair_test_pluto": "Fair test, one publisher for both labels"}

    def area(group: str, name: str) -> str:
        found = data[group]["roc_auc"].get(name)
        return f"{found['value']:.2f} ({found['interval_95'][0]:.2f} to {found['interval_95'][1]:.2f})" if found else "–"

    names = list(data["all_servers"]["roc_auc"])
    section.tables = [
        ("ROC-AUC with 95% interval (0.5 is chance)", (["Method", *(f"{shown}: {data[group]['malicious_servers']} malicious, {data[group]['benign_servers']} benign" for group, shown in groups.items())],
                                                        [[FUSION.get(name, name), *(area(group, name) for group in groups)] for name in names])),
        ("At the chosen threshold, all servers", (["Method", "Malicious caught", "False alarms", "Precision", "Recall", "95% interval of recall"],
                                                  [[FUSION.get(name, name), f"{row['servers']['caught']} of {row['servers']['malicious']}", f"{row['servers']['false_alarms']} of {row['servers']['benign']}", percent(row["servers"]["precision"]), percent(row["servers"]["recall"]), span(row["servers"].get("recall_95"))]
                                                   for name, row in data["at_the_threshold"].items()]))]
    section.numbers = {"roc_auc": {group: data[group]["roc_auc"] for group in groups}}
    shipped = data["decision"]["ship_learned_model"]
    section.notes = [f"The learned fusion model is {'used' if shipped else 'not used'} by Plumbline. Conditions fixed before the test: " + "; ".join(f"{text}: {'yes' if met else 'no'}" for text, met in data["decision"]["checks"].items()) + "."]
    section.labels = "" if data.get("human_signoff") else NO_SIGNOFF


@dataclass(frozen=True)
class Experiment:
    key: str
    title: str
    file: str
    question: str
    build: Callable[[Section, dict], None]


EXPERIMENTS = (
    Experiment("E9", "E9, main experiment: update comparison on held-out pairs", "e9_heldout.json", "Does Plumbline find risky updates behind unchanged tool definitions while asking about fewer tools than simpler checks?", updates),
    Experiment("E9 development", "E9 on development pairs", "e9_development.json", "The same question on the pairs used while building.", updates),
    Experiment("E1 to E4", "E1 to E4: text detection", "e1_e4_text.json", "Which text method recognises poisoned tool descriptions?", texts),
    Experiment("E5 to E7", "E5 to E7: fusion of text and code", "e5_e7_fusion.json", "Do text and code features together find more than either alone?", fusion),
    Experiment("E8", "E8: runtime sessions", "e8_runtime.json", "What gets through at run time, and what does protection cost?", runtime),
    Experiment("E10", "E10: session correlation (optional)", "e10_correlation.json", "Does a memory of the session find harmful chains of allowed calls?", correlation),
    Experiment("Latency", "Latency, memory and scan time", "latency.json", "What does Plumbline cost in time and memory?", speed),
    Experiment("Scanner", "Scanner compared with labelled tools", "static_eval.json", "Does the scanner report what a reader of the code sees?", scanner),
)


# ---------------------------------------------------------------- putting it together

def older_code(data: dict) -> list[str]:
    """Packages that have changed since the result was measured. The evaluation code itself does not count."""
    recorded = data.get("digests") if isinstance(data.get("digests"), dict) else {}
    return [name for name, digest in recorded.items() if name != "plumbline/evalkit" and (ROOT / name).is_dir() and folder_digest(ROOT / name) != digest]


def section_for(experiment: Experiment, folder: Path) -> Section:
    section = Section(experiment.key, experiment.title, experiment.file, experiment.question)
    path = folder / experiment.file
    if not path.exists():
        return section
    data = read_json(path)
    if data is None:
        section.status, section.notes = "unreadable", ["The file exists but could not be read."]
        return section
    section.question, section.measured_at = data.get("question") or experiment.question, str(data.get("created_at") or "")
    if str(data.get("status", "")).endswith("not finished."):
        section.status, section.notes = "unfinished", [data["status"]]
        return section
    try:
        experiment.build(section, data)
        section.status, section.limits = "measured", [text for text in data.get("limits", []) if isinstance(text, str)]
    except (KeyError, TypeError, IndexError, ValueError, AttributeError) as problem:
        # A half-read result must not look like a complete one.
        return Section(experiment.key, experiment.title, experiment.file, section.question, "unreadable", notes=[f"The file has a layout this report does not know ({type(problem).__name__}: {problem}). Nothing was taken from it."])
    section.measured_at = section.measured_at or str(data.get("at") or "")
    changed = older_code(data)
    if changed:
        section.notes.append(f"Measured before the last change of {', '.join(changed)}. Run it again before quoting it.")
    return section


def lines(section: Section) -> list[str]:
    out = [f"## {section.title}", "", f"Question: {section.question}", ""]
    if section.status == "missing":
        return [*out, f"**Missing.** There is no `{section.file}`, so nothing is reported.", ""]
    if section.status != "measured":
        return [*out, f"**No result ({section.status}).** " + " ".join(section.notes), ""]
    out += [f"{section.kind} Source: `{section.file}`" + (f", measured {section.measured_at[:16].replace('T', ' ')} UTC." if section.measured_at else "."), ""]
    out += [f"- {text}" for text in section.main] + [""]
    for title, (columns, rows) in section.tables:
        out += [f"**{title}**", "", "| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns), *("| " + " | ".join(value.replace("|", "\\|") for value in row) + " |" for row in rows), ""]
    for name, items in (("Notes", section.notes), ("Limits", section.limits)):
        if items:
            out += [f"**{name}**", "", *(f"- {text}" for text in items), ""]
    return [*out, section.labels, ""] if section.labels else out


def render(sections: list[Section]) -> str:
    missing = [section for section in sections if section.status != "measured"]
    out = ["# Results of the Plumbline experiments", "", f"Made on {now()[:10]} from the files in this folder by `plumbline eval report`. Every number is copied from a result file.", "",
           "A tool that is not flagged is not proven safe. \"95% interval\" is a Wilson interval for shares; for all other values it comes from repeated draws.", "", "## Overview", "", "| Experiment | State | Main result |", "| --- | --- | --- |"]
    out += [f"| {section.key} | {section.status} | {(section.main[0] if len(section.main[0]) < 260 else section.main[0].partition('. ')[0] + '.') if section.main else '–'} |" for section in sections]
    out += ["", "## Targets of the plan", "", "| Experiment | Target | Result | Met |", "| --- | --- | --- | --- |"]
    wanted = {"E9": ("Catch at least 60% of risky held-out updates", "Ask about at most 25% of tools in ordinary held-out updates")}
    for section in sections:
        rows = section.targets or [target(text, "–", None) for text in wanted.get(section.key, ())]
        out += [f"| {section.key} | {row['target']} | {row['result']} | {row['met']} |" for row in rows]
    out += [""]
    if missing:
        out += ["## Not available", "", *(f"- {section.title}: {section.status} (`{section.file}`)" for section in missing), ""]
    for section in sections:
        out += lines(section)
    return "\n".join(out).rstrip() + "\n"


def run(folder: Path = REPORTS) -> dict:
    """Write SUMMARY.md and summary.json next to the results."""
    sections = [section_for(experiment, folder) for experiment in EXPERIMENTS]
    known = {experiment.file for experiment in EXPERIMENTS} | {SELF}
    payload = {
        "title": "Summary of all experiments", "created_at": now(), "missing": [section.key for section in sections if section.status == "missing"],
        "not_usable": [section.key for section in sections if section.status in ("unfinished", "unreadable")],
        "files_not_used": sorted(path.name for path in folder.glob("*.json") if path.name not in known),
        "experiments": {section.key: {key: value for key, value in asdict(section).items() if key not in ("key", "tables")} for section in sections},
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SUMMARY.md").write_text(render(sections), encoding="utf-8", newline="\n")
    write_json(folder / SELF, payload)
    return payload


def describe(file: str, data: dict) -> list[str]:
    """The main sentences of one fresh result, for the command line."""
    experiment = next(item for item in EXPERIMENTS if item.file == file)
    section = Section(experiment.key, experiment.title, experiment.file)
    experiment.build(section, data)
    return [*section.main, *section.notes]
