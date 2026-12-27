"""E9 counting rules, checked with stand-ins for the scanner and the comparison whose outcome is known by hand."""
import json
import os
import time

import pytest

from plumbline.common.schemas import CapabilityProfile, Declared, Finding, SourceRef, ToolDiff, ToolProfile, UpdateDiffReport, VersionPair
from plumbline.evalkit import e9_updates as e9


def finding(code, grade="REVIEW", argument=None, operation=None):
    return Finding(code=code, grade=grade, argument=argument, operation=operation, detail=f"{code} {argument}")


def diff(name, *findings, followed=True, changed=True):
    order = {"BLOCK": 0, "REVIEW": 1, "COSMETIC": 2}
    grade = min((item.grade for item in findings), key=order.get, default="COSMETIC")
    return ToolDiff(tool=name, grade=grade, findings=list(findings), followed=followed, code_changed=changed)


def pair(pair_id, group="team_risky", risky=True, tools=("a",), arguments=(), split="development", family=None, status="specification"):
    return VersionPair(pair_id=pair_id, group=group, split=split, family=family or pair_id, risky=risky, affected_tools=list(tools), affected_arguments=list(arguments),
                       approved=SourceRef(kind="fixture", location=f"{pair_id}/1"), update=SourceRef(kind="fixture", location=f"{pair_id}/2"), label_status=status)


class World:
    """Pairs with a prepared comparison result. The files only carry the tool names."""

    def __init__(self):
        self.pairs, self.reports, self.without_paths, self.tools = [], {}, {}, {}

    def add(self, item, diffs, approved="abcd", update="abcd", server=(), without_paths=None):
        self.pairs.append(item)
        self.tools[item.pair_id] = ({"names": " ".join(approved)}, {"names": " ".join(update)})
        self.reports[item.family] = UpdateDiffReport(old_hash="1", new_hash="2", grade="REVIEW", tools=diffs, server_findings=list(server))
        self.without_paths[item.family] = UpdateDiffReport(old_hash="1", new_hash="2", grade="REVIEW", tools=without_paths if without_paths is not None else diffs)
        return self

    def load(self, item):
        return self.tools[item.pair_id]

    def parts(self):
        def scan(files, server_id):
            tools = [ToolProfile(name=name, declared=Declared(description_hash=""), text_score=0, paths=[{"call": "open", "reach": "open"}]) for name in files["names"].split()]
            return None, CapabilityProfile(server_id=server_id, source_hash="", tools=tools), [{"name": tool.name} for tool in tools]

        def compare(baseline, update, manifest):
            blank = not any(tool.paths for tool in update.tools)
            return (self.without_paths if blank else self.reports)[update.server_id]

        return e9.Parts(scan=scan, baseline=lambda profile, manifest: profile, compare=compare,
                        simpler={"definition": lambda *_: set(), "source_hash": lambda approved, update, manifest: {tool.name for tool in update.tools}})

    def run(self, tmp_path, split="development", **options):
        options.setdefault("groups", tmp_path / "groups.json")
        return e9.run(split, pairs=self.pairs, load=self.load, parts=self.parts(), jobs=1, isolate=False, out=tmp_path / f"e9_{split}.json", **options)


def test_only_an_affected_tool_counts_as_caught(tmp_path):
    world = World()
    world.add(pair("right"), [diff("a", finding("CHECK_REMOVED", "BLOCK")), diff("b")])
    world.add(pair("wrong-tool"), [diff("a"), diff("b", finding("CHECK_REMOVED", "BLOCK"))])
    world.add(pair("server-only"), [diff("a"), diff("b")], server=[finding("STARTUP_CHANGED")])
    world.add(pair("safer"), [diff("a", finding("CHECK_ADDED", "COSMETIC")), diff("b")])
    world.add(pair("not-labelled", "published_edit", None), [diff("a"), diff("b")])
    result = world.run(tmp_path)
    assert result["methods"]["Plumbline"]["risky_pairs_caught"]["count"] == 1
    assert result["methods"]["Plumbline"]["risky_pairs_caught"]["total"] == 4
    assert result["methods"]["Source hash"]["risky_pairs_caught"]["count"] == 4
    assert result["methods"]["Tool definitions"]["risky_pairs_caught"]["count"] == 0
    assert [row["pair_id"] for row in result["missed"]] == ["safer", "server-only", "wrong-tool"]
    assert result["missed"][2]["other_tools_flagged"] == ["b"]
    assert result["plumbline_and_each_simpler_check"]["Source hash"] == {"both": 1, "only_plumbline": 0, "only_the_other": 3, "neither": 0}


def test_share_of_tools_asked_about_uses_tools_of_both_versions(tmp_path):
    world = World()
    # Four tools in both versions, one asked about; the new tool e needs approval with any method and is not counted.
    world.add(pair("one", "ordinary_update", None, (), status="unlabelled"), [diff("a", finding("NOT_FOLLOWED"), followed=False), diff("b", changed=False), diff("c"), diff("d"), diff("e", finding("TOOL_ADDED"))], update="abcde")
    world.add(pair("two", "ordinary_update", None, (), status="unlabelled"), [diff("a"), diff("b"), diff("c"), diff("d")], server=[finding("DEPENDENCY_CHANGED")])
    result = world.run(tmp_path)
    asked = result["methods"]["Plumbline"]["tools_asked_about_in_ordinary_updates"]
    assert (asked["count"], asked["total"], asked["servers"]) == (1, 8, 2)
    assert result["methods"]["Source hash"]["tools_asked_about_in_ordinary_updates"]["rate"] == 1.0
    details = result["ordinary_updates"]
    assert (details["tools_changed_but_not_fully_followed"]["count"], details["tools_whose_code_changed"]["count"]) == (1, 7)
    assert details["updates_with_a_question_about_the_whole_server"]["count"] == 1
    assert details["updates_without_a_question_about_a_tool"]["count"] == 1
    assert details["updates_without_any_question"]["count"] == 0
    assert result["reasons"]["ordinary_update"]["DEPENDENCY_CHANGED, whole server"] == {"tools": 0, "updates": 1}
    assert result["labels"]["by_status"] == {"unlabelled": 2} and result["labels"]["note"]


def test_not_followed_counts_what_the_scan_and_the_comparison_notice(tmp_path):
    # a: the scan lost track. b: only the comparison says so. c: both. d: neither.
    diffs = [diff("a", followed=False), diff("b", finding("NOT_FOLLOWED")), diff("c", finding("NOT_FOLLOWED"), followed=False), diff("d")]
    details = World().add(pair("one", "ordinary_update", None, (), status="unlabelled"), diffs).run(tmp_path)["ordinary_updates"]
    assert details["tools_changed_but_not_fully_followed"]["count"] == 3 and details["tools_asked_about_because_not_followed"]["count"] == 2


def test_an_update_without_any_tool_is_a_gap_and_not_a_quiet_update(tmp_path):
    world = World()
    world.add(pair("empty", "ordinary_update", None, (), status="unlabelled"), [], approved="", update="")
    world.add(pair("one", "ordinary_update", None, (), status="unlabelled"), [diff("a", finding("NOT_FOLLOWED"))], approved="a", update="a")
    details = world.run(tmp_path)["ordinary_updates"]
    assert details["updates_where_the_scan_found_no_tool"]["count"] == 1 and details["no_tool_found_in"] == ["empty"]
    assert (details["updates_without_any_question"]["count"], details["updates_without_any_question"]["total"]) == (0, 1)


def test_each_part_is_regraded_from_the_remaining_findings(tmp_path):
    world = World()
    precise, broad = finding("NEW_REACH", "BLOCK", "path", "fs_read"), finding("CHECK_REMOVED", "BLOCK")
    lost, unknown, wording = finding("EVIDENCE_LOST", argument="path", operation="fs_read"), finding("NOT_FOLLOWED"), finding("DEFINITION_CHANGED")
    for name, item in (("p", precise), ("c", broad), ("l", lost), ("n", unknown), ("w", wording)):
        world.add(pair(name), [diff("a", item)], without_paths=[diff("a", item)])
    parts = world.run(tmp_path)["what_each_part_adds"]
    caught = {name: part["risky_pairs_caught"]["count"] for name, part in parts.items()}
    assert caught == {"full_method": 5, "argument_paths_only": 1, "checks_only": 1, "both": 4, "both_without_lost_evidence_and_not_followed": 2}


def test_checks_only_is_not_robbed_of_a_check_reported_as_argument_finding(tmp_path):
    # With argument paths, the lost check is told once, as NEW_REACH. Without them, the broad comparison reports it itself.
    world = World().add(pair("one"), [diff("a", finding("NEW_REACH", "BLOCK", "path", "fs_read"))], without_paths=[diff("a", finding("CHECK_REMOVED", "BLOCK"))])
    row = world.run(tmp_path)["pairs"][0]
    assert row["caught_by"]["argument_paths_only"] and row["caught_by"]["checks_only"]


def test_right_tool_and_right_argument_by_hand(tmp_path):
    world = World()
    # Affected a and b of four tools: a and c are flagged. tp 1, fp 1, fn 1, tn 1.
    world.add(pair("one", tools=("a", "b"), arguments=("path", "mode")), [diff("a", finding("CHECK_REMOVED", "BLOCK", "path", "fs_read")), diff("b"), diff("c", finding("NOT_FOLLOWED")), diff("d")])
    # The label names a tool that the scan did not find: one more miss.
    world.add(pair("two", tools=("missing",), arguments=("x",)), [diff("a"), diff("b"), diff("c"), diff("d")])
    world.add(pair("three", "team_harmless", False, ()), [diff("a", finding("CHECK_CHANGED")), diff("b"), diff("c"), diff("d")])
    result = world.run(tmp_path)
    counts = result["right_tool"]["Plumbline"]
    assert (counts["tp"], counts["fp"], counts["fn"], counts["tn"], counts["pairs"]) == (1, 2, 2, 8, 3)
    assert result["right_argument"]["caught_pairs_where_it_is_named"]["count"] == 1
    assert result["right_argument"]["labelled_arguments_named"] == {"count": 1, "total": 2, "rate": 0.5, "ci95": [0.0945, 0.9055]}
    assert result["methods"]["Plumbline"]["harmless_pairs_with_a_stopped_tool"]["count"] == 1
    assert result["pairs"][2]["affected_tools_not_found"] == ["missing"]


def test_report_groups_are_never_mixed(tmp_path):
    stopped, quiet = finding("CHECK_REMOVED", "BLOCK"), finding("CHECK_ADDED", "COSMETIC")
    world = World()
    world.add(pair("written"), [diff("a", stopped), diff("b")])
    # The affected tool a is caught. b only shares the changed helper: stopping it is a needless question.
    world.add(pair("fix-main", "security_fix_reversed"), [diff("a", stopped), diff("b", stopped), diff("c"), diff("d")])
    world.add(pair("fix-second", "security_fix_reversed", arguments=("path",)), [diff("a", quiet), diff("b", stopped)])
    (tmp_path / "groups.json").write_text(json.dumps({"fix-main": {"also_touched": ["b", "c"], "doubtful": True}, "fix-second": {"report_group": "second", "also_touched": ["b"]}}), encoding="utf-8")
    result = world.run(tmp_path)
    ours = result["methods"]["Plumbline"]
    assert [(ours[name]["count"], ours[name]["total"]) for name in ("risky_pairs_caught", "caught_written_pairs", "caught_real_fixes")] == [(2, 2), (1, 1), (1, 1)]
    assert "fix-second" not in [row["pair_id"] for row in result["missed"]]
    assert (result["right_tool"]["Plumbline"]["tp"], result["right_tool"]["Plumbline"]["fp"], result["right_tool"]["Plumbline"]["pairs"]) == (2, 1, 2)
    shared = result["tools_that_only_share_changed_code"]
    assert (shared["Plumbline"]["count"], shared["Plumbline"]["total"], shared["Source hash"]["count"]) == (1, 2, 2)
    second = result["other_report_groups"]["second"]
    assert (second["pairs"], second["risky_pairs_caught"]["Plumbline"]["count"], second["risky_pairs_caught"]["Plumbline"]["total"]) == (1, 0, 1)
    assert second["missed"][0]["pair_id"] == "fix-second" and second["tools_that_only_share_changed_code"]["count"] == 1
    assert result["doubtful_labels"]["risky_pairs_with_a_doubtful_label"] == 1 and result["doubtful_labels"]["caught_without_them"]["total"] == 1
    assert result["pairs_by_report_group"] == {"main": 2, "second": 1}


@pytest.mark.parametrize("entry, message", [({"other": {}}, "no pair other"), ({"p": {"grup": "second"}}, "unknown fields"), ({"p": {"also_touched": ["a"]}}, "as affected and as only touched")])
def test_group_file_is_checked(tmp_path, entry, message):
    (tmp_path / "groups.json").write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        World().add(pair("p"), [diff("a")]).run(tmp_path)


def test_a_failure_counts_against_plumbline_in_both_directions(tmp_path):
    world = World().add(pair("good"), [diff("a", finding("CHECK_REMOVED", "BLOCK"))]).add(pair("bad"), [diff("a")])
    world.add(pair("quiet", "ordinary_update", None, (), status="unlabelled"), [diff("a"), diff("b")], approved="ab", update="ab")
    world.add(pair("broken", "ordinary_update", None, (), status="unlabelled"), [], approved="abc", update="abc")
    del world.reports["bad"], world.reports["broken"]
    result = world.run(tmp_path)
    ours, hashed = result["methods"]["Plumbline"], result["methods"]["Source hash"]
    assert (ours["risky_pairs_caught"]["count"], ours["risky_pairs_caught"]["total"]) == (1, 2)             # no tool was graded: not caught
    asked = ours["tools_asked_about_in_ordinary_updates"]
    assert (asked["count"], asked["total"]) == (3, 5)                                                       # and all three tools are asked about
    assert hashed["risky_pairs_caught"]["count"] == 2 and hashed["tools_asked_about_in_ordinary_updates"]["count"] == 5
    assert [row["pair_id"] for row in result["errors"]] == ["bad", "broken"] and "KeyError" in result["errors"][0]["error"]
    assert result["ordinary_updates"]["updates_that_were_not_evaluated"]["count"] == 1
    assert (result["right_tool"]["Plumbline"]["tp"], result["right_tool"]["Plumbline"]["fn"]) == (1, 1)
    assert any("2 pairs have no comparison" in text for text in result["limits"])


def test_nothing_is_evaluated_when_code_is_missing(tmp_path):
    world = World().add(pair("good", split="heldout"), [diff("a")]).add(pair("lost", split="heldout"), [diff("a")])
    del world.tools["lost"]
    with pytest.raises(ValueError, match="code is missing for 1 of 2 pairs"):
        world.run(tmp_path, "heldout", confirm_frozen=True)
    assert not list(tmp_path.iterdir())         # no result was seen, so this does not count as a held-out run


def test_the_largest_pair_starts_first():
    pairs = [pair("small"), pair("big"), pair("middle")]
    size = {"small": 1, "big": 100, "middle": 10}
    assert [item.pair_id for item in e9.largest_first(pairs, lambda item: ({"a.py": "x" * size[item.pair_id]}, {}), 1)] == ["big", "middle", "small"]


# ---------------------------------------------------------------- real processes

CODE = "@mcp.tool()\ndef one(): ...\n@server.tool\ndef two(): ...\ndef helper(): ...\n"


def two_versions(item):
    return {"s.py": CODE, "case": item.pair_id}, {"s.py": CODE, "case": item.pair_id}


def troubled_scan(files, server_id):
    if files["case"] == "hangs":
        time.sleep(60)
    if files["case"] == "dies":
        os._exit(7)
    if files["case"] == "raises":
        raise RuntimeError("cannot read this")
    return None, CapabilityProfile(server_id=server_id, source_hash="", tools=[ToolProfile(name="one", declared=Declared(description_hash=""), text_score=0)]), []


def nothing_new(baseline, update, manifest):
    return UpdateDiffReport(old_hash="1", new_hash="2", grade="COSMETIC", tools=[diff("one")])


def as_baseline(profile, manifest):
    return profile


def everything(approved, update, manifest):
    return {tool.name for tool in update.tools}


def test_a_pair_that_hangs_or_dies_costs_only_itself(tmp_path):
    parts = e9.Parts(scan=troubled_scan, baseline=as_baseline, compare=nothing_new, simpler={"source_hash": everything})
    pairs = [pair(name, "ordinary_update", None, (), status="unlabelled") for name in ("hangs", "dies", "raises", "works")]
    began = time.monotonic()
    result = e9.run(pairs=pairs, load=two_versions, parts=parts, jobs=4, seconds=4, out=tmp_path / "e9.json", groups=tmp_path / "none.json")
    assert time.monotonic() - began < 30
    assert [row["pair_id"] for row in result["slow"]] == ["hangs"] and "not finished after 4 seconds" in result["slow"][0]["slow"]
    assert result["slow"][0]["tools"] == 2 and result["slow"][0]["tools_counted_from"] == "decorators in the code"
    errors = {row["pair_id"]: row["error"] for row in result["errors"]}
    assert "exit code 7" in errors["dies"] and "cannot read this" in errors["raises"]
    asked = result["methods"]["Plumbline"]["tools_asked_about_in_ordinary_updates"]
    assert (asked["count"], asked["total"]) == (6, 7)       # two tools in each of the three broken pairs, one quiet tool in the fourth


def test_risky_pair_without_a_named_tool_is_left_out_and_said_so(tmp_path):
    result = World().add(pair("vague", tools=()), [diff("a", finding("CHECK_REMOVED", "BLOCK"))]).run(tmp_path)
    assert result["methods"]["Plumbline"]["risky_pairs_caught"]["total"] == 0
    assert result["headline"]["catching_target_met"] is None
    assert any("names no tool" in text for text in result["limits"])


def test_order_of_pairs_does_not_change_the_outcome(tmp_path):
    world = World()
    for name in "xyz":
        world.add(pair(name), [diff("a", finding("CHECK_REMOVED", "BLOCK")), diff("b")])
    first = world.run(tmp_path)
    world.pairs.reverse()
    assert world.run(tmp_path)["outcome_digest"] == first["outcome_digest"]


def test_heldout_needs_a_freeze_and_a_reason_to_repeat(tmp_path):
    world = World().add(pair("h", split="heldout"), [diff("a", finding("CHECK_REMOVED", "BLOCK"))])
    with pytest.raises(e9.NotFrozen, match="confirm-frozen"):
        world.run(tmp_path, "heldout")
    assert not (tmp_path / "e9_heldout.json").exists()

    first = world.run(tmp_path, "heldout", confirm_frozen=True)
    assert first["digests"]["plumbline/static"].startswith("sha256:") and first["digests"]["plumbline/update"].startswith("sha256:")
    assert first["status"] == "Held-out test." and first["earlier_runs"] == []

    with pytest.raises(e9.NotFrozen, match="repeat-reason"):
        world.run(tmp_path, "heldout", confirm_frozen=True)
    second = world.run(tmp_path, "heldout", confirm_frozen=True, repeat_reason="crash on pair 3 fixed")
    assert second["earlier_runs"][0]["outcome_digest"] == first["outcome_digest"]
    assert second["repeat_reason"] == "crash on pair 3 fixed"


def test_a_heldout_run_that_crashes_leaves_a_trace(tmp_path, monkeypatch):
    world = World().add(pair("h", split="heldout"), [diff("a")])
    monkeypatch.setattr(e9, "run_here", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        world.run(tmp_path, "heldout", confirm_frozen=True)
    left = json.loads((tmp_path / "e9_heldout.json").read_text(encoding="utf-8"))
    assert left["status"] == "Held-out run started but not finished."
    with pytest.raises(e9.NotFrozen, match="repeat-reason"):
        world.run(tmp_path, "heldout", confirm_frozen=True)


def test_a_pair_of_the_other_split_is_refused(tmp_path):
    world = World().add(pair("h", split="heldout"), [diff("a")])
    with pytest.raises(ValueError, match="another split"):
        world.run(tmp_path)


def test_the_real_engine_on_two_updates_of_one_small_server(tmp_path):
    from plumbline.attacks.scenarios import version_files
    versions = {"risky": "open_read", "harmless": "tidy"}
    pairs = [pair("risky", tools=("read_note",), arguments=("name",)), pair("harmless", "team_harmless", False, ())]
    result = e9.run(pairs=pairs, load=lambda item: (version_files("e8_notes", "v1"), version_files("e8_notes", versions[item.pair_id])), jobs=1, isolate=False, out=tmp_path / "e9.json", groups=tmp_path / "none.json")
    assert not result["errors"], result["errors"]
    risky = next(row for row in result["pairs"] if row["pair_id"] == "risky")
    assert risky["caught_by"]["plumbline"] and risky["caught_by"]["source_hash"] and not risky["caught_by"]["definition"] and risky["argument_named"]
    assert risky["tools_in_both"] == 4 and set(risky["variants"]) == set(e9.VARIANTS)
