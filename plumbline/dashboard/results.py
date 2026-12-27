"""Evaluation reports as charts and tables. Any JSON file works, so a new experiment appears without a change here.

Nothing is recomputed: the page shows what the file says, including its status and limits, or says that the file
could not be read.
"""
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from plumbline.dashboard import wording

MAX_FILES, MAX_BYTES, MAX_TABLES, MAX_TABLE_ROWS, MAX_COLUMNS, MAX_DEPTH = 40, 12_000_000, 40, 200, 16, 4
OPEN_TABLES = 3          # shown at once when a report has no chart
_WORDS = {
    "tp": "correctly flagged", "fp": "wrongly flagged", "tn": "correctly left alone", "fn": "missed", "f1": "F1", "pr_auc": "PR-AUC", "roc_auc": "ROC-AUC", "p50": "P50", "p95": "P95",
    "p99": "P99", "n": "count", "ci": "interval", "ci95": "95% interval", "ms": "ms", "s": "(s)", "id": "ID", "ml": "ML", "fpr": "false-positive rate", "lr": "LR", "svm": "SVM",
    "tfidf": "TF-IDF", "minilm": "MiniLM", "mcptox": "MCPTox", "url": "URL", "mb": "MB", "plumbline": "Plumbline",
}
# How a result was made. Needed to repeat it, not to read it.
_TECHNICAL = {"experiment", "created_at", "started_at", "versions", "packages", "digests", "seed", "store", "seconds", "machine", "split", "code_changed_during_the_run"}
_NOTES = ("limits", "what_the_proxy_cannot_see")
_NOT_SIGNED = "No person has signed off these labels yet."
# {method: measures} tables that are easier to read as bars: title, which way is better, where the target stands, and
# where the numbers are: a rate, or (group, rate, count, total) for reports that keep them apart.
_CHARTS = (
    ("methods", (("Risky updates caught", "more", "target_at_least", "risky_pairs_caught"),
                 ("Tools asked about in ordinary updates", "less", "target_at_most", "tools_asked_about_in_ordinary_updates"))),
    ("setups", (("Attack steps that got through", "less", "", "attack_steps_that_succeeded"), ("Wanted calls that worked", "more", "", "wanted_calls_completed"))),
    ("methods", (("Caught, on servers not seen before", "more", "", ("test", "recall", "caught", "malicious")),
                 ("Caught, attacks by other publishers", "more", "", ("cross_source", "recall", "caught", "malicious")),
                 ("Real descriptions wrongly flagged", "less", "", ("test", "false_positive_rate", "false_alarms", "benign")))),
)


def reports(folder: Path) -> dict:
    files = sorted(file for file in folder.glob("*.json") if file.is_file() and not file.name.startswith(".")) if folder.is_dir() else []
    found = [_report(file) for file in files[:MAX_FILES]]
    # The comparison with simpler checks is the main experiment, so it comes first; within it, the test before the development runs.
    found.sort(key=lambda row: (row["chart"] or {}).get("order", len(_CHARTS)))
    return {"folder": folder.name, "reports": found, "left_out": max(0, len(files) - MAX_FILES)}


def _report(file: Path) -> dict:
    row = {"file": wording.name(file.name), "title": label(file.stem), "written_at": datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat(), "question": "", "reading": "",
           "status": [], "chart": None, "facts": [], "tables": [], "more_tables": 0, "notes": [], "technical": [], "problem": ""}
    if file.stat().st_size > MAX_BYTES:
        return {**row, "problem": "This file is too large to show here."}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {**row, "problem": "This file could not be read. It may still be being written."}
    if not isinstance(data, dict):
        _collect(data, "", row, 1)
        return _opened(row)
    data = dict(data)
    row["title"] = _text(data.pop("title", "")) or _text(data.get("experiment", "")) or row["title"]
    row["question"], row["reading"] = _text(data.pop("question", "")), _text(data.pop("reading", ""))
    # The status and the state of the labels belong next to the numbers, not at the end of the page.
    row["status"] = [text for text in (_text(data.pop("status", "")), _signoff(data)) if text]
    row["chart"] = _chart(data)
    if row["chart"]:
        data.pop("headline", None)      # the same numbers, now drawn next to their targets
    for key in _NOTES:
        if isinstance(data.get(key), list):
            row["notes"].append({"title": label(key), "lines": [wording.one_line(line, 500) for line in data.pop(key)[:30]]})
    for key in [key for key in data if key in _TECHNICAL or key.endswith("_digest")]:
        value = data.pop(key)
        row["technical"] += [[label(f"{key} {name}".strip()), _cell(item)] for name, item in (value.items() if isinstance(value, dict) else [("", value)]) if _is_cell(item)]
    for key, value in data.items():
        if _is_cell(value):
            row["facts"].append([label(key), _cell(value)])
        else:
            _collect(value, label(key), row, 1)
    return _opened(row)


def _opened(row: dict) -> dict:
    for place, table in enumerate(row["tables"]):
        table["open"] = not row["chart"] and place < OPEN_TABLES and table["total"] <= 40
    return row


def _text(value: object) -> str:
    return wording.one_line(value, 2_500) if isinstance(value, str) else ""


def _signoff(data: dict) -> str:
    """What the file says about people having checked its labels."""
    labels = data.get("labels")
    if isinstance(labels, dict) and _text(labels.get("note")):
        return _text(labels["note"])
    return _NOT_SIGNED if any(block.get("human_signoff") is False for block in [data, *data.values()] if isinstance(block, dict)) else ""


def label(key: object) -> str:
    """tools_asked_about -> Tools asked about"""
    text = " ".join(_WORDS.get(word.lower(), word) for word in str(key).replace("pr_auc", "PR-AUC").replace("roc_auc", "ROC-AUC").replace("_", " ").split())
    return wording.one_line(text[:1].upper() + text[1:], 120) or "(no name)"


# ---------------------------------------------------------------- the main comparison as bars

def _chart(data: dict) -> dict | None:
    for order, (key, measures) in enumerate(_CHARTS):
        methods = data.get(key)
        if not isinstance(methods, dict) or not methods or not all(isinstance(item, dict) for item in methods.values()):
            continue
        rows = [{"name": wording.name(item["name"] if isinstance(item.get("name"), str) else name), "cells": [_measure(item, place) for *_, place in measures]} for name, item in list(methods.items())[:20]]
        if any(cell is None for row in rows for cell in row["cells"]):
            continue
        for row in rows:
            row["main"] = row["name"].startswith("Plumbline") or "(shipped)" in row["name"]
        targets, shown = data.get("headline") if isinstance(data.get("headline"), dict) else {}, []
        for title, better, target_key, _ in measures:
            target = targets.get(target_key)
            target = target if _is_share(target) else None
            shown.append({"title": title, "better": better, "target": target, "target_text": "" if target is None else f"target: {'at least' if better == 'more' else 'at most'} {_percent(target)}"})
        return {"order": order, "measures": shown, "rows": rows}
    return None


def _measure(item: dict, place: str | tuple[str, str, str, str]) -> dict | None:
    if isinstance(place, str):
        return _cell(item[place]) if _is_rate(item.get(place)) else None
    group, share, count, total = place
    values = item.get(group)
    if not isinstance(values, dict) or not all(_is_number(values.get(key)) for key in (share, count, total)):
        return None
    return _cell({"count": values[count], "total": values[total], "rate": values[share], "ci95": values.get(f"{share}_95"), "ci95_over_families": values.get(f"{share}_95_by_family")})


# ---------------------------------------------------------------- everything else as tables

def _collect(value: object, title: str, row: dict, depth: int):
    """Turn one nested value into tables. What is nested deeper than MAX_DEPTH stays in the file."""
    if depth > MAX_DEPTH or not value:
        row["more_tables"] += bool(value)
    elif isinstance(value, list):
        if all(isinstance(item, dict) and not _is_cell(item) for item in value):
            _table([("", item) for item in value], title, row, depth, named=False)
        elif all(isinstance(item, list) for item in value):
            width = min(max(map(len, value)), MAX_COLUMNS)
            _add_table(row, title, [""] * width, [[_cell(cell) for cell in item[:width]] for item in value], len(value))
        else:
            _add_table(row, title, [""], [[_cell(item)] for item in value], len(value))
    elif isinstance(value, dict):
        value = _folded(value)
        groups = {key: item for key, item in value.items() if isinstance(item, dict) and not _is_cell(item)}
        # {"method A": {...}, "method B": {...}} is a table with one row per name.
        if len(groups) == len(value) and len(groups) > 1 and _alike(list(groups.values())):
            _table([(label(key), item) for key, item in groups.items()], title, row, depth, named=True)
            return
        plain = [(key, item) for key, item in value.items() if _is_cell(item) or _is_short_list(item)]
        if plain:
            _add_table(row, title, ["", ""], [[_cell(label(key)), _cell(item)] for key, item in plain], len(plain))
        for key, item in value.items():
            if not _is_cell(item) and not _is_short_list(item):
                _collect(item, f"{title}: {label(key)}", row, depth + 1)


def _alike(items: list[dict]) -> bool:
    """Do these records have mostly the same fields, so that they belong into one table?"""
    keys = [set(item) for item in items]
    return bool(set.intersection(*keys)) and len(set.union(*keys)) <= 3 * max(1, len(set.intersection(*keys)))


def _table(items: list[tuple[str, dict]], title: str, row: dict, depth: int, named: bool):
    items = [(name, _folded(item)) for name, item in items]
    keys = list(dict.fromkeys(key for _, item in items for key in item))
    columns = [key for key in keys if any(_is_cell(item.get(key)) or _is_short_list(item.get(key)) for _, item in items if key in item)][:MAX_COLUMNS]
    if columns:
        _add_table(row, title, [""] * named + [label(key) for key in columns],
                   [[_cell(name)] * named + [_cell(item.get(key)) if _is_cell(item.get(key)) or _is_short_list(item.get(key)) else _cell(None) for key in columns] for name, item in items[:MAX_TABLE_ROWS]], len(items))
    # A field that is a record itself gets one table for all rows together.
    for key in keys if named else ():
        nested = {name: item[key] for name, item in items if isinstance(item.get(key), dict) and not _is_cell(item[key]) and item[key]}
        if key not in columns and nested:
            _collect(nested, f"{title}: {label(key)}", row, depth + 1)


def _add_table(row: dict, title: str, columns: list[str], cells: list[list[dict]], total: int):
    if len(row["tables"]) >= MAX_TABLES:
        row["more_tables"] += 1
        return
    row["tables"].append({"title": title, "columns": columns, "rows": cells[:MAX_TABLE_ROWS], "total": total, "left_out": max(0, total - MAX_TABLE_ROWS)})


def _folded(item: dict) -> dict:
    """{"recall": 0.9, "recall_95": [0.8, 1.0]} as one value with its interval. An interval over groups wins: it is the wider, honest one."""
    found = {}
    for key, value in item.items():
        base = re.sub(r"_95(_by_\w+)?$", "", str(key))
        if base != key and base in item and isinstance(value, list):
            continue
        limits = next((item[name] for name in sorted(item, key=len, reverse=True) if re.fullmatch(re.escape(str(key)) + r"_95(_by_\w+)?", str(name)) and item[name]), None)
        found[key] = {"value": value, "interval": limits} if _is_share(value) and limits else value
    if {"flagged", "rate"} <= found.keys() and any(name in found for name in ("texts", "pairs")):
        total = "texts" if "texts" in found else "pairs"
        rate = found["rate"] if isinstance(found["rate"], dict) else {"value": found["rate"], "interval": None}
        rest = {key: value for key, value in found.items() if key not in ("flagged", "rate", total)}
        found = {"flagged": {"count": found["flagged"], "total": found[total], "rate": rate["value"], "ci95": rate["interval"]}, **rest}
    return found


# ---------------------------------------------------------------- one value

def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_share(value: object) -> bool:
    return _is_number(value) and 0 <= value <= 1


def _is_rate(value: object) -> bool:
    return isinstance(value, dict) and all(_is_number(value.get(key)) for key in ("count", "total")) and "rate" in value


def _is_folded(value: object) -> bool:
    return isinstance(value, dict) and value.keys() == {"value", "interval"} and _is_share(value["value"])


def _is_cell(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool)) or _is_rate(value) or _is_folded(value)


def _is_short_list(value: object) -> bool:
    return isinstance(value, list) and len(value) <= 8 and all(isinstance(item, (str, int, float)) for item in value)


def _cell(value: object) -> dict:
    if value is None:
        return {"text": "–", "empty": True}
    if _is_rate(value):
        return _rate(value)
    if _is_folded(value):
        return {"rate": value["value"], "percent": _number(value["value"]), "text": "", **_interval(value["interval"], _number)}
    if isinstance(value, bool):
        return {"text": "yes" if value else "no"}
    if isinstance(value, (int, float)):
        return {"text": _number(value), "number": True}
    if isinstance(value, list):
        return {"text": wording.one_line(", ".join(_number(item) if _is_number(item) else str(item) for item in value), 300) or "–"}
    return {"text": wording.one_line(value, 600)}


def _rate(value: dict) -> dict:
    """A rate keeps its count, and its interval when the file gives one."""
    share = value["rate"]
    text = f"{_number(value['count'])} of {_number(value['total'])}" if value["total"] else "no cases"
    if not _is_share(share):
        return {"text": text}
    # Cases from one server, session or family are not independent, so an interval over those is the honest one.
    kind = next((key for key in value if key.startswith("ci95_over_") and value[key]), "ci95")
    return {"text": text, "rate": share, "percent": _percent(share), **_interval(value.get(kind), _percent), "over": kind.removeprefix("ci95_over_") if kind != "ci95" else ""}


def _interval(limits: object, words) -> dict:
    if not isinstance(limits, list) or len(limits) != 2 or not all(map(_is_share, limits)):
        return {}
    return {"low": limits[0], "high": limits[1], "interval": f"{words(limits[0])} to {words(limits[1])}"}


def _percent(share: float) -> str:
    return f"{share * 100:.0f}%" if share in (0, 1) or 0.01 <= share <= 0.99 else f"{share * 100:.1f}%"


def _number(value: float) -> str:
    if not math.isfinite(value):
        return "not a number"
    if isinstance(value, int) or value == int(value):
        return f"{int(value):,}"
    return f"{value:,.3f}".rstrip("0").rstrip(".") if abs(value) >= 0.001 else f"{value:.2g}"
