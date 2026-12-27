"""The corpus command line, without network and without research data."""
import json

import pytest
from typer.testing import CliRunner

from plumbline.corpus import cli
from plumbline.corpus.archives import ArchiveError

run = CliRunner().invoke


@pytest.fixture(autouse=True)
def no_research_data(tmp_path, monkeypatch):
    monkeypatch.setenv("PLUMBLINE_DATASETS", str(tmp_path / "none"))
    monkeypatch.setenv("PLUMBLINE_CACHE", str(tmp_path / "cache"))


def test_summary_reports_the_label_states():
    result = run(cli.app, ["summary", "--split", "development"])
    assert result.exit_code == 0 and "79 pairs. Signed off by a person: 0." in result.output
    row = next(line.split() for line in result.output.splitlines() if "published_edit" in line)
    assert row[2:7] == ["7", "1", "6", "0", "1"]                        # pairs, families, risky, harmless, undecided
    assert "left out" in result.output


def test_check_passes_and_fails_with_the_exit_code(monkeypatch):
    assert run(cli.app, ["check", "--split", "development"]).exit_code == 0
    pairs = cli.load_pairs(split="development")
    monkeypatch.setattr(cli, "load_pairs", lambda split=None: [pairs[0], pairs[0].model_copy(update={"split": "heldout"})])
    result = run(cli.app, ["check"])
    assert result.exit_code == 1 and "both splits" in result.output and "used 2 times" in result.output


def test_show_gives_the_specification_and_a_readable_difference():
    result = run(cli.app, ["show", "team-museum-records", "--offline"])
    assert result.exit_code == 0
    for text in ("Label: risky; specification; no human sign-off", "Affected tools: card_headline, show_card", "Why: ", "-    path = CARDS / f\"{int(number):04d}.txt\"", "+    path = CARDS / number"):
        assert text in result.output
    assert "server.py: changed" not in result.output
    short = run(cli.app, ["show", "team-ticket-desk", "--files-only"])
    assert "usage.py: new file" in short.output and "+++" not in short.output
    assert run(cli.app, ["show", "no-such-pair"]).exit_code == 2


def test_show_does_not_pass_control_characters_to_the_terminal(monkeypatch):
    monkeypatch.setattr(cli, "materialize", lambda *arguments, **options: ({"a.py": "x = 1\n"}, {"a.py": "x = '\x1b[2J\x1b]0;title\x07'\n"}))
    result = run(cli.app, ["show", "team-field-notes"])
    assert "\\x1b[2J" in result.output and "\x1b" not in result.output and "\x07" not in result.output


def test_fetch_reports_what_failed(monkeypatch):
    seen = []

    def materialize(pair):
        seen.append(pair.pair_id)
        if pair.pair_id == "edit-R08":
            raise ArchiveError("the published edit no longer applies")
        return {}, {}

    monkeypatch.setattr(cli, "materialize", materialize)
    result = run(cli.app, ["fetch", "--split", "development"])
    assert result.exit_code == 1 and "FAILED  edit-R08: the published edit no longer applies" in result.output and "68 of 69 pairs" in result.output
    assert len(seen) == 69 and not any(name.startswith(("team-", "revision-")) for name in seen)


def test_the_same_code_in_two_families_is_a_problem(tmp_path, monkeypatch):
    class Server:
        def __init__(self, name, family):
            self.server_id, self.family = name, family

    code = {"a": {"server.py": "x = 1\n"}, "b": {"src/server.py": "x = 1\n", "LICENSE": "text"}, "c": {"server.py": "x = 2\n"}, "d": {}, "e": {}}
    monkeypatch.setattr(cli, "server_files", lambda server: code[server.server_id])
    assert cli._same_code([Server(name, name) for name in code]) == ["a and b have the same code"]
    assert cli._same_code([Server(name, "one") for name in code]) == []


def test_the_pair_list_is_plain_json():
    result = json.loads((cli.ROOT / "plumbline" / "corpus" / "data" / "pairs_dev.json").read_text(encoding="utf-8"))
    assert result["split"] == "development" and "sign-off" in result["note"]
