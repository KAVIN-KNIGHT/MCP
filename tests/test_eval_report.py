"""The summary copies numbers and admits what is missing. The command line refuses what must not run."""
import json
import re

import pytest
from typer.testing import CliRunner

from plumbline.evalkit import e9_updates, report
from plumbline.evalkit.cli import app
from plumbline.evalkit.metrics import rate

CORRELATION = {
    "question": "?", "created_at": "2026-12-25T10:00:00+00:00", "added_detections": rate(3, 8), "added_false_alarms": rate(1, 40), "wanted_chains_with_a_false_alarm": rate(1, 9),
    "share_of_questions_that_were_right": rate(3, 4), "added_detections_by_kind": {"exact copy": rate(3, 8)}, "wanted_chains_with_a_false_alarm_by_kind": {"local_work": rate(1, 9)}, "errors": [], "limits": ["Only scripted."]}


def write(folder, name, data):
    (folder / name).write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_an_empty_folder_gives_no_numbers(tmp_path):
    data = report.run(tmp_path)
    assert len(data["missing"]) == len(report.EXPERIMENTS)
    text = (tmp_path / "SUMMARY.md").read_text(encoding="utf-8")
    assert text.count("**Missing.**") == len(report.EXPERIMENTS)
    assert "| E9 | Catch at least 60% of risky held-out updates | – | not measured |" in text
    assert not re.search(r"\d of \d", text)


def test_numbers_come_with_counts_and_intervals(tmp_path):
    write(tmp_path, "e10_correlation.json", CORRELATION)
    data = report.run(tmp_path)
    assert data["experiments"]["E10"]["status"] == "measured"
    text = (tmp_path / "SUMMARY.md").read_text(encoding="utf-8")
    assert "Harmful chains found only with correlation: 3 of 8 (38%, 95% interval 14% to 69%)." in text
    assert "- Only scripted." in text


@pytest.mark.parametrize("content, status", [("{broken", "unreadable"), ({"experiment": "E10"}, "unreadable"), ({"status": "Held-out run started but not finished."}, "unfinished")])
def test_a_file_that_cannot_be_used_gives_no_numbers(tmp_path, content, status):
    write(tmp_path, "e9_heldout.json", content)
    section = report.run(tmp_path)["experiments"]["E9"]
    assert section["status"] == status and not section["main"] and not section["numbers"]


def test_a_result_of_older_code_is_marked(tmp_path):
    write(tmp_path, "e10_correlation.json", {**CORRELATION, "digests": {"plumbline/evalkit": "sha256:old"}})
    assert not report.run(tmp_path)["experiments"]["E10"]["notes"]
    write(tmp_path, "e10_correlation.json", {**CORRELATION, "digests": {"plumbline/policy": "sha256:old"}})
    assert "before the last change of plumbline/policy" in report.run(tmp_path)["experiments"]["E10"]["notes"][0]


def test_results_of_the_text_models_are_read(tmp_path):
    block = {"malicious": 10, "benign": 1200, "caught": 9, "false_alarms": 2, "precision": 0.8182, "recall": 0.9, "recall_95": [0.6, 0.98], "f1": 0.857, "pr_auc": 0.95}
    write(tmp_path, "e1_e4_text.json", {"experiment": "E1-E4", "methods": {"a": {"name": "Rules", "test": block}}, "reading": "Plain words.", "protocol": {"human_signoff": False}})
    data = report.run(tmp_path)
    assert data["experiments"]["E1 to E4"]["main"] == ["Plain words."] and data["experiments"]["E1 to E4"]["labels"]
    assert "| Rules | 9 of 10 | 2 of 1,200 | 82% | 90% | 60% to 98% | 0.86 | 0.950 |" in (tmp_path / "SUMMARY.md").read_text(encoding="utf-8")


def test_unknown_files_are_named_and_not_used(tmp_path):
    write(tmp_path, "something.json", {"a": 1})
    assert report.run(tmp_path)["files_not_used"] == ["something.json"]
    assert report.run(tmp_path)["files_not_used"] == ["something.json"]       # its own output does not count


def test_heldout_is_refused_on_the_command_line_before_anything_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(e9_updates, "run_all", lambda *_: pytest.fail("pairs were used"))
    monkeypatch.setattr("plumbline.corpus.pairs.load_pairs", lambda *_: pytest.fail("the pair list was read"))
    result = CliRunner().invoke(app, ["e9", "--split", "heldout", "--folder", str(tmp_path)])
    assert result.exit_code == 2 and "--confirm-frozen" in result.output and not list(tmp_path.iterdir())
    assert CliRunner().invoke(app, ["e9", "--split", "test", "--folder", str(tmp_path)]).exit_code == 2


def test_report_command(tmp_path):
    result = CliRunner().invoke(app, ["report", "--folder", str(tmp_path)])
    assert result.exit_code == 0 and "E9: missing" in result.output and (tmp_path / "SUMMARY.md").exists()


def test_percentages_round_as_readers_expect():
    assert [report.percent(value) for value in (0, 1, 0.125, 0.005, 0.9959, 0.0995, None)] == ["0%", "100%", "13%", "0.5%", "99.6%", "10%", "–"]
