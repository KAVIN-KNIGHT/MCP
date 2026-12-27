"""The whole held-out procedure on the command line, with a made-up pair list. The real held-out files are never touched."""
import json

import pytest
from typer.testing import CliRunner

from plumbline.evalkit import report
from plumbline.evalkit.cli import app

NOTE = "Made up for this test."


def made_up(pair_id, group, server, version, risky, tools=(), arguments=(), status="specification"):
    side = {"kind": "fixture", "version": ""}
    return {"pair_id": pair_id, "group": group, "split": "heldout", "family": server, "approved": {**side, "location": f"fixtures/servers/{server}/v1"},
            "update": {**side, "location": f"fixtures/servers/{server}/{version}"}, "risky": risky, "affected_tools": list(tools), "affected_arguments": list(arguments),
            "label_source": NOTE, "label_status": status}


PAIRS = [
    made_up("written-risky", "team_risky", "e8_notes", "open_read", True, ["read_note"], ["name"]),
    made_up("fix-main", "security_fix_reversed", "e8_web", "any_site", True, ["fetch_page"], ["url"], "publisher"),
    made_up("fix-second", "security_fix_reversed", "e8_workspace", "open_write", True, ["write_file"], ["path"], "publisher"),
    made_up("written-harmless", "team_harmless", "e8_calendar", "tidy", False),
    made_up("ordinary", "ordinary_update", "e8_tickets", "tidy", False, status="ai_double_read"),
]
GROUPS = {"fix-main": {"doubtful": True, "also_touched": ["post_update"]}, "fix-second": {"report_group": "second"}}


@pytest.fixture
def lists(tmp_path, monkeypatch):
    folder = tmp_path / "lists"
    folder.mkdir()
    (folder / "pairs_heldout.json").write_text(json.dumps({"pairs": PAIRS}), encoding="utf-8")
    (folder / "pairs_heldout_groups.json").write_text(json.dumps(GROUPS), encoding="utf-8")
    monkeypatch.setattr("plumbline.corpus.pairs.DATA", folder)
    return folder


def test_the_whole_procedure(lists, tmp_path):
    out = tmp_path / "reports"

    def command(*options):
        return CliRunner().invoke(app, ["e9", "--split", "heldout", "--offline", "--jobs", "4", "--folder", str(out), *options])

    refused = command()
    assert refused.exit_code == 2 and "--confirm-frozen" in refused.output and not out.exists()

    first = command("--confirm-frozen")
    assert first.exit_code == 0, first.output
    data = json.loads((out / "e9_heldout.json").read_text(encoding="utf-8"))
    ours = data["methods"]["Plumbline"]
    totals = {name: ours[name]["total"] for name in ("risky_pairs_caught", "caught_written_pairs", "caught_real_fixes", "harmless_pairs_with_a_stopped_tool")}
    assert totals == {"risky_pairs_caught": 2, "caught_written_pairs": 1, "caught_real_fixes": 1, "harmless_pairs_with_a_stopped_tool": 1}
    assert data["pairs_by_report_group"] == {"main": 4, "second": 1} and data["other_report_groups"]["second"]["risky_pairs_caught"]["Plumbline"]["total"] == 1
    assert data["tools_that_only_share_changed_code"]["Plumbline"]["total"] == 1 and data["doubtful_labels"]["risky_pairs_with_a_doubtful_label"] == 1
    assert not data["errors"] and not data["slow"] and data["earlier_runs"] == []
    assert data["methods"]["Source hash"]["risky_pairs_caught"]["count"] == 2 and data["methods"]["Tool definitions"]["risky_pairs_caught"]["count"] == 0
    assert data["digests"]["plumbline/static"] and data["digests"]["plumbline/update"] and data["labels"]["note"]

    again = command("--confirm-frozen")
    assert again.exit_code == 2 and "already holds a held-out run" in again.output and "--repeat-reason" in again.output
    repeated = command("--confirm-frozen", "--repeat-reason", "a crash was fixed")
    assert repeated.exit_code == 0, repeated.output
    later = json.loads((out / "e9_heldout.json").read_text(encoding="utf-8"))
    assert len(later["earlier_runs"]) == 1 and later["repeat_reason"] == "a crash was fixed" and later["outcome_digest"] == data["outcome_digest"]

    section = report.run(out)["experiments"]["E9"]
    assert section["status"] == "measured" and section["kind"] == "Held-out test."
    notes = " ".join(section["notes"])
    assert "used 2 times" in notes and "a crash was fixed" in notes and '"second", 1 pair,' in notes and "less sure about" in notes
    assert [row["target"][:5] for row in section["targets"]] == ["Catch", "Ask a", "Tools"]


def test_a_wrong_group_file_stops_the_run_before_it_counts(lists, tmp_path):
    (lists / "pairs_heldout_groups.json").write_text(json.dumps({"no-such-pair": {}}), encoding="utf-8")
    result = CliRunner().invoke(app, ["e9", "--split", "heldout", "--confirm-frozen", "--offline", "--folder", str(tmp_path / "reports")])
    assert result.exit_code == 2 and "no pair no-such-pair" in result.output and not (tmp_path / "reports").exists()
