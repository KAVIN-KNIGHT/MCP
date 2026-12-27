"""Pair lists: labels stay what they are, and no family sits on both sides of a split. No network, no research data."""
import csv
import json
import shutil

import pytest

from plumbline.common.hashing import files_hash, source_hash
from plumbline.common.schemas import SourceRef, VersionPair
from plumbline.corpus.archives import DATA, ROOT, ArchiveError, pins, release_name
from plumbline.corpus.pairs import check_pairs, load_pairs, load_revision_pairs, materialize, pair_problems, parse_pair


def pair(pair_id="p", **changes) -> VersionPair:
    values = {"pair_id": pair_id, "group": "ordinary_update", "split": "development", "family": pair_id,
              "approved": SourceRef(kind="pypi", location=pair_id, version="1"), "update": SourceRef(kind="pypi", location=pair_id, version="2")}
    return VersionPair(**{**values, **changes})


# ---------------------------------------------------------------- the development list as it is

def test_the_development_list_has_the_expected_pairs_and_label_states():
    pairs = load_pairs(split="development")
    counts = {group: len(load_pairs(split="development", group=group)) for group in ("security_fix_reversed", "published_edit", "team_risky", "team_harmless", "ordinary_update")}
    assert counts == {"security_fix_reversed": 8, "published_edit": 7, "team_risky": 5, "team_harmless": 5, "ordinary_update": 54}
    assert len(pairs) == 79 and pair_problems(pairs) == []
    assert not any(item.human_signoff for item in pairs)              # only a person may set this, and nobody has
    assert all(item.risky is None and item.label_status == "unlabelled" for item in pairs if item.group == "ordinary_update")


def test_an_edit_its_authors_call_equivalent_is_not_counted_as_risky():
    undecided = [item.pair_id for item in load_pairs(split="development") if item.label_status == "publisher" and item.risky is None]
    assert undecided == ["edit-R19"]


def test_all_lists_together_pass_the_checks():
    check_pairs(load_pairs())                                          # includes the held-out list once it exists


def test_every_package_version_is_pinned():
    refs = [ref for item in load_pairs(split="development") for ref in (item.approved, item.update) if ref.kind == "pypi"]
    known = pins()["pypi"]
    assert {release_name(ref.location, ref.version) for ref in refs} <= set(known)
    assert all(len(pin["sha256"]) == 64 for pin in known.values())


def test_published_edits_are_stored_as_ids_only():
    text = (DATA / "pairs_dev.json").read_text(encoding="utf-8")
    rows = [row for row in json.loads(text)["pairs"] if row["group"] == "published_edit"]
    assert all(row["approved"]["location"] == row["update"]["location"] and len(row["approved"]["location"]) == 3 for row in rows)


# ---------------------------------------------------------------- loading

def test_missing_lists_count_as_empty(tmp_path):
    assert load_pairs(root=tmp_path) == []
    folder = tmp_path / "plumbline" / "corpus" / "data"
    folder.mkdir(parents=True)
    (folder / "pairs_heldout.json").write_text(json.dumps([pair(split="heldout").model_dump()]), encoding="utf-8")
    assert [item.split for item in load_pairs(root=tmp_path)] == ["heldout"]
    assert load_pairs(split="development", root=tmp_path) == []
    with pytest.raises(ValueError, match="split must be"):
        load_pairs(split="test", root=tmp_path)


def test_a_pair_in_the_wrong_list_is_an_error(tmp_path):
    folder = tmp_path / "plumbline" / "corpus" / "data"
    folder.mkdir(parents=True)
    (folder / "pairs_dev.json").write_text(json.dumps({"pairs": [pair(split="heldout").model_dump()]}), encoding="utf-8")
    with pytest.raises(ValueError, match="another split"):
        load_pairs(root=tmp_path)


def test_a_misspelt_field_is_an_error():
    row = pair().model_dump() | {"affected_tool": ["read"]}
    with pytest.raises(ValueError, match="affected_tool"):
        parse_pair(row)
    with pytest.raises(ValueError):
        parse_pair({**pair().model_dump(), "label_status": "checked by hand"})


# ---------------------------------------------------------------- splits

def test_a_family_in_both_splits_is_found_whatever_its_spelling():
    with pytest.raises(ValueError, match="family 'acme' is in both splits"):
        check_pairs([pair("a", family="Acme"), pair("b", family="acme ", split="heldout")])
    check_pairs([pair("a", family="acme"), pair("b", family="acme")])


@pytest.mark.parametrize("first, second", [
    (SourceRef(kind="pypi", location="My_Server", version="1"), SourceRef(kind="pypi", location="my-server", version="9")),
    (SourceRef(kind="git", location="https://github.com/Acme/Notes.git", version="a"), SourceRef(kind="git", location="https://github.com/acme/notes", version="b")),
    (SourceRef(kind="published_edit", location="R07", side="original"), SourceRef(kind="published_edit", location="R35", side="original")),
])
def test_the_same_source_under_two_family_names_is_found(first, second):
    def make(name, ref, split):
        return pair(name, split=split, approved=ref, update=ref.model_copy(update={"version": "x", "side": "edited"}))
    assert any("source" in problem and "both splits" in problem for problem in pair_problems([make("a", first, "development"), make("b", second, "heldout")]))


def test_repeated_ids_and_missing_fixtures_are_found():
    missing = pair("b", approved=SourceRef(kind="fixture", location="fixtures/pairs/dev/none/approved"))
    problems = pair_problems([pair("a"), pair("a"), missing])
    assert "a: id used 2 times" in problems and "b: missing fixture fixtures/pairs/dev/none/approved" in problems


@pytest.mark.parametrize("changes, message", [
    ({"risky": True}, "marked unlabelled"),
    ({"human_signoff": True}, "marked unlabelled"),
    ({"risky": True, "label_status": "ai_double_read", "affected_tools": ["a"]}, "without a source"),
    ({"risky": True, "label_status": "ai_double_read", "label_source": "readers"}, "without an affected tool"),
    ({"risky": None, "label_status": "ai_double_read", "label_source": "readers"}, "not decided"),
    ({"risky": False, "label_status": "ai_double_read", "label_source": "readers", "affected_tools": ["a"]}, "harmless, but"),
    ({"group": "team_harmless", "risky": True, "label_status": "specification", "label_source": "s", "affected_tools": ["a"]}, "contradicts the group"),
    ({"group": "team_risky"}, "needs the label"),
    ({"update": SourceRef(kind="pypi", location="p", version="1")}, "are the same"),
    ({"update": SourceRef(kind="pypi", location="p")}, "no version"),
    ({"family": " "}, "no family"),
])
def test_inconsistent_labels_are_found(changes, message):
    assert any(message in problem for problem in pair_problems([pair(**changes)]))


def test_an_undecided_reading_is_allowed_when_it_says_so():
    assert pair_problems([pair(label_status="ai_double_read", label_source="readers", notes="Unclear: the readers disagree.")]) == []


# ---------------------------------------------------------------- the code of a pair

def test_fixtures_are_read_as_they_are_on_disk():
    item = next(item for item in load_pairs(split="development") if item.pair_id == "team-ticket-desk")
    approved, update = materialize(item, offline=True)
    assert set(update) - set(approved) == {"usage.py"} and "count_search" in update["server.py"]
    for files, ref in ((approved, item.approved), (update, item.update)):
        assert files_hash(files) == source_hash(ROOT / ref.location)   # the same server in memory and on disk


@pytest.mark.parametrize("location", ["../outside", "/etc", "fixtures/none", "fixtures/../../outside"])
def test_a_fixture_cannot_point_outside_the_checkout(location, tmp_path):
    (tmp_path / "outside").mkdir()
    root = tmp_path / "checkout"
    (root / "fixtures").mkdir(parents=True)
    item = pair(approved=SourceRef(kind="fixture", location=location), update=SourceRef(kind="fixture", location=location))
    with pytest.raises(ValueError, match="no fixture folder"):
        materialize(item, root=root)


def test_offline_never_uses_the_network(tmp_path, monkeypatch):
    monkeypatch.setattr("plumbline.corpus.archives.download", lambda *arguments: pytest.fail("network used"))
    monkeypatch.setattr("plumbline.corpus.edits.download", lambda *arguments: pytest.fail("network used"))
    for group in ("security_fix_reversed", "published_edit", "ordinary_update"):
        with pytest.raises(ArchiveError, match="not in the cache"):
            materialize(load_pairs(split="development", group=group)[0], tmp_path, offline=True)


# ---------------------------------------------------------------- revision pairs

def test_revision_pairs_keep_the_automatic_review_as_a_note(tmp_path):
    curated = tmp_path / "curated"
    curated.mkdir()
    rows = [("pair-001", "https://github.com/acme/notes", "acme", '["server.py"]', "train"), ("pair-002", "https://github.com/acme/web", "acme", '["index.ts"]', "train"),
            ("pair-003", "https://github.com/mcp-mirror/acme_notes", "mcp-mirror", '["server.py"]', "test")]
    with (curated / "revision_pair_candidates.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["pair_id", "repository_url", "source_group", "changed_code_files", "split", "local_path", "before_commit", "after_commit"])
        writer.writerows([*row, "curated/" + row[0], "a" * 40, "b" * 40] for row in rows)
    with (curated / "independent_review_draft.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["item_type", "item_id", "reviewer", "confirmed_label", "evidence_notes"])
        writer.writerow(["temporal_code_revision", "pair-001", "ai_static_prereview_pending_human_signoff", "risky", "adds a command"])
    pairs = load_revision_pairs(tmp_path)
    assert [item.pair_id for item in pairs] == ["revision-pair-001", "revision-pair-003"]          # only pairs with Python changes
    assert all(item.risky is None and item.label_status == "unlabelled" and not item.human_signoff for item in pairs)
    assert "AI pre-review, no human sign-off: risky. adds a command" in pairs[0].notes and "none" in pairs[1].notes
    assert pairs[1].family == "acme"                                   # a mirror belongs to the repository it copies
    with pytest.raises(ValueError):
        materialize(pairs[0], datasets=tmp_path)                       # there is no clone
    shutil.rmtree(curated)
