"""Scanner against labels, with a stand-in scanner whose findings are known."""
import json

import pytest

from plumbline.common.schemas import CapabilityProfile, Declared, Observed, Sink, ToolProfile
from plumbline.evalkit import static_eval as se


def tool(name, sinks=(), paths=(), followed=True):
    return ToolProfile(name=name, declared=Declared(description_hash=""), text_score=0, followed=followed,
                       observed=Observed(sinks=[Sink(kind=kind, file="s.py", line=1) for kind in sinks]), paths=[dict(zip(("argument", "operation", "call", "reach"), path)) for path in paths])


SCANS = {
    "one": [tool("read", ["fs_read"], [("name", "fs_read", "open", "limited"), ("name", "fs_read", "open", "open")]), tool("write", ["fs_read"])],
    "two": [tool("run", ["exec", "network_read"], [("cmd", "exec", "run", "fixed")], followed=False), tool("quiet", followed=False)],
}


def scan(files, server_id):
    SCANS["calls"] = SCANS.get("calls", 0) + 1
    if files["s.py"] == "broken":
        raise SyntaxError("cannot read")
    return None, CapabilityProfile(server_id=server_id, source_hash="", tools=SCANS[files["s.py"]]), []


def label(tool_id, server, name, operations, arguments=None, read_only=None):
    return {"tool_id": tool_id, "files": {"s.py": server}, "tool": name, "operations": operations, "arguments": arguments or {}, "read_only": read_only, "label_status": "ai_double_read"}


def test_by_hand(tmp_path):
    SCANS.pop("calls", None)
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps([
        label("a", "one", "read", ["fs_read"], {"name": {"operation": "fs_read", "reach": "open"}}, True),          # all right
        label("b", "one", "write", ["fs_read", "fs_write"], {"to": {"operation": "fs_write", "reach": "open"}}, False),     # a write was missed
        label("c", "two", "run", ["exec"], {"cmd": {"operation": "exec", "reach": "limited"}}, False),              # one extra, reach too narrow
        label("d", "two", "gone", ["fs_delete"], None, False),                                                     # not found
        label("e", "broken", "x", ["exec"], None, None),                                                           # scan fails
        label("f", "two", "quiet", [], None, True),                                                                # not followed: no statement
    ]), encoding="utf-8")
    result = se.run(labels, out=tmp_path / "static.json", scan=scan)
    assert SCANS["calls"] == 3                  # one scan per server, not per tool
    assert result["tools_not_found"]["count"] == 1 and result["scans_that_failed"]["count"] == 1
    assert (result["tools_not_followed"]["count"], result["tools_not_followed"]["total"]) == (2, 4)
    kinds = result["operations"]
    assert (kinds["fs_read"]["precision"], kinds["fs_read"]["recall"]) == (1.0, 1.0)
    assert (kinds["fs_write"]["precision"], kinds["fs_write"]["recall"]) == (None, 0.0)
    assert (kinds["exec"]["tp"], kinds["exec"]["fn"], kinds["network_read"]["fp"]) == (1, 1, 1)
    assert (kinds["all_kinds"]["tp"], kinds["all_kinds"]["fp"], kinds["all_kinds"]["fn"]) == (3, 1, 3)
    reach = result["reach"]
    assert (reach["exact"]["count"], reach["exact"]["total"]) == (1, 3)
    assert reach["argument_not_reported"]["count"] == 1 and reach["reported_narrower_than_the_label"]["count"] == 1
    assert result["reach_label_and_scan"]["limited"]["fixed"] == 1
    claim = result["read_only"]
    assert (claim["agrees"]["count"], claim["agrees"]["total"]) == (2, 3)
    assert claim["said_read_only_but_label_says_it_changes_things"]["count"] == 1       # "write" looked read-only
    assert [row["tool_id"] for row in result["tools_with_a_difference"]] == ["b", "c", "d", "e"]
    assert result["labels"]["note"]


def test_undecided_operations_count_neither_way(tmp_path):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps([
        label("a", "two", "run", ["exec"]) | {"undecided": ["network_read"]},       # reported by the scan
        label("b", "one", "read", ["fs_read"]) | {"undecided": ["fs_write"]},       # not reported by the scan
    ]), encoding="utf-8")
    result = se.run(labels, out=tmp_path / "static.json", scan=scan)
    assert [(row["missed_operations"], row["extra_operations"]) for row in result["every_tool"]] == [([], []), ([], [])]
    assert {key: result["operations"]["network_read"][key] for key in ("tp", "fp", "fn", "tn")} == {"tp": 0, "fp": 0, "fn": 0, "tn": 1}


@pytest.mark.parametrize("change, message", [
    ({"operations": ["exec"], "undecided": ["exec"]}, "both labelled and undecided"),
    ({"operations": ["teleport"]}, "teleport"), ({"arguments": {"a": {"operation": "exec", "reach": "wide"}}}, "wide"), ({"tool_id": "same"}, "twice")])
def test_label_file_is_checked(tmp_path, change, message):
    path = tmp_path / "labels.json"
    path.write_text(json.dumps([label("same", "one", "read", []), {**label("other", "one", "read", []), **change}]), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        se.read_labels(path)
