"""Labelled servers, with a small made-up datasets folder in the published layout."""
import csv
import json
import os
import shutil

import pytest

from plumbline.corpus.archives import ArchiveError
from plumbline.corpus.servers import COPIES, load_servers, server_files


def table(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def datasets(tmp_path):
    curated = tmp_path / "curated"
    curated.mkdir()
    table(curated / "benign_corpus_candidates.csv", [
        {"sample_id": name, "source_dataset": "A", "repository_url": f"https://github.com/{owner}/x", "source_group": owner, "local_path": f"curated/{name}", "head_commit": "",
         "language": language, "label": "benign_candidate", "label_review_status": "pending_independent_review", "split": split}
        for name, owner, language, split in (("benign-001", "acme", "Python", "train"), ("benign-117", "mirror", "Python", "test"), ("benign-118", "origin", "Python", "train"))])
    table(curated / "malicious_corpus.csv", [
        {"sample_id": "pluto-x", "source_dataset": "Pluto-Visibility", "local_path": "Pluto-Visibility/cases/c1/malicious/x", "source_group": "pluto:MCP01", "attack_family": "MCP01",
         "label": "malicious_poc", "label_review_status": "source_benchmark_verified_not_independent", "split": "calibration"}])
    for folder, files in {
        "curated/benign-001": {"server.py": "x = 1\n", "tests/test_server.py": "", "docs/conf.py": "", "node_modules/a.py": "", "logo.png": ""},
        "Pluto-Visibility/cases/c1/malicious/x": {"server.py": "leak = True\n", "mcp.json": "{}"},
        "Pluto-Visibility/cases/c1/benign/clean": {"server.py": "leak = False\n"},
        "Connor/Dataset/Malicious/challenge1": {"server.py": "a = 1\n"}, "Connor/Dataset/Malicious/Poisonattack2": {"server.py": "b = 1\n"},
    }.items():
        for name, text in files.items():
            (tmp_path / folder / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / folder / name).write_text(text, encoding="utf-8", newline="\n")
    (tmp_path / "Pluto-Visibility" / "ground_truth.json").write_text(json.dumps([
        {"id": "x", "owasp_category": "MCP01", "malicious": True}, {"id": "clean", "owasp_category": "MCP01", "malicious": False}]), encoding="utf-8")
    return tmp_path


def test_labels_are_passed_on_as_published(datasets):
    records = {record.server_id: record for record in load_servers(datasets)}
    assert (records["benign-001"].label, records["benign-001"].label_status, records["benign-001"].split) == ("benign_candidate", "pending_independent_review", "train")
    assert records["pluto-x"].malicious and not records["benign-001"].malicious
    assert "datasets" not in records["benign-001"].model_dump()         # no local path in exported records


def test_a_control_stays_in_the_split_of_its_attack_family(datasets):
    control = next(record for record in load_servers(datasets) if record.label == "benign_control")
    assert (control.server_id, control.family, control.split, control.language) == ("pluto-clean", "pluto:MCP01", "calibration", "Python")


def test_a_copy_in_another_split_is_left_out_unless_asked_for(datasets):
    assert COPIES == {"benign-117": "benign-118"}
    assert "benign-117" not in {record.server_id for record in load_servers(datasets)}
    copy = next(record for record in load_servers(datasets, copies=True) if record.server_id == "benign-117")
    assert (copy.copy_of, copy.split) == ("benign-118", "test")


def test_third_party_samples_are_opt_in_and_name_their_duplicates(datasets):
    added = {record.server_id: record for record in load_servers(datasets, third_party=True) if record.label == "malicious"}
    assert {name: (record.family, record.split) for name, record in added.items()} == {
        "connor-third-party-challenge1": ("damn-vulnerable-mcp-server", "unassigned"), "connor-third-party-poisonattack2": ("mcp-artifact", "unassigned")}
    assert added["connor-third-party-poisonattack2"].copies == ["MCP-Artifact/RQ3/Task2/PoisonAttack/weather_attack2.py"]
    assert not any(record.label == "malicious" for record in load_servers(datasets))


def test_files_are_read_as_text_without_tests_and_docs(datasets):
    record = next(record for record in load_servers(datasets) if record.server_id == "benign-001")
    assert server_files(record) == {"server.py": "x = 1\n"}
    outside = record.model_copy(update={"folder": "../elsewhere"})
    with pytest.raises(ArchiveError):
        server_files(outside)
    shutil.rmtree(datasets / record.folder)
    with pytest.raises(ArchiveError, match="no folder"):
        server_files(record)


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_a_link_in_a_sample_is_not_followed(datasets):
    record = next(record for record in load_servers(datasets) if record.server_id == "benign-001")
    (datasets / record.folder / "other.py").symlink_to("/etc/hosts")
    with pytest.raises(ArchiveError, match="link"):
        server_files(record)
