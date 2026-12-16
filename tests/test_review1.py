import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import CapabilityProfile, Launcher, PinRecord, ScanReport
from plumbline.corpus.pilot import build, check_leakage
from plumbline.static.scanner import scan_server
from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "servers"


def test_contracts_and_scan():
    good, profile, tools = scan_server(FIXTURES / "benign_echo")
    assert ScanReport.model_validate(good.model_dump()).verdict == "ALLOW"
    assert CapabilityProfile.model_validate(profile.model_dump()).tools[0].annotation_check["readOnlyHint"] == "verified"
    assert manifest_hash(tools) == manifest_hash(list(reversed(tools)))
    poison, _, _ = scan_server(FIXTURES / "poisoned_weather")
    assert poison.verdict == "BLOCK"
    rug, rug_profile, _ = scan_server(FIXTURES / "rugpull_v2")
    assert rug.verdict == "BLOCK"
    assert rug_profile.tools[0].annotation_check["readOnlyHint"] == "violated"


def test_pilot_manifest_is_provisional_and_group_isolated(tmp_path):
    # Synthetic inventory rows exercise the builder without shipping research data.
    curated = tmp_path / "datasets" / "curated"
    curated.mkdir(parents=True)
    for filename, count, label in (
        ("benign_corpus_candidates.csv", 30, "benign_candidate"),
        ("malicious_corpus.csv", 15, "malicious_poc"),
    ):
        with (curated / filename).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["sample_id", "source_group", "split", "label", "label_review_status"])
            writer.writeheader()
            for number in range(count):
                writer.writerow({"sample_id": f"{label}-{number}", "source_group": f"{label}-family-{number // 3}", "split": ("train", "calibration", "test")[(number // 3) % 3], "label": label, "label_review_status": "synthetic_test_input"})
    output = tmp_path / "manifest.json"
    build(tmp_path, output)
    pilot = json.loads(output.read_text(encoding="utf-8"))
    records = pilot["records"]
    check_leakage(records)
    assert pilot["status"] == "provisional_not_ground_truth"
    assert len(records) == 45
    assert sum(row["label"] == "benign_candidate" for row in records) == 30
    assert all(row["label_review_status"] for row in records)


def test_leakage_check_rejects_shared_family():
    with pytest.raises(ValueError, match="crosses"):
        check_leakage([{"source_group": "same-family", "split": "train"}, {"source_group": "same-family", "split": "test"}])


def _session(tmp_path, launched_fixture: str):
    db = tmp_path / "state.sqlite3"
    report, profile, tools = scan_server(FIXTURES / "rugpull_v1", "rugpull_demo")
    store = Store(db)
    store.save_scan(report, profile)
    store.save_pin(PinRecord(server_id="rugpull_demo", manifest_hash=manifest_hash(tools), profile_ref=report.profile_ref, launcher=Launcher(command=sys.executable)), tools)
    cmd = [sys.executable, "-m", "plumbline.cli.main", "run", "--server-id", "rugpull_demo", "--db", str(db), "--", sys.executable, "-m", "fixtures.servers.runtime", str(FIXTURES / launched_fixture)]
    process = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
    try:
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n")
        process.stdin.flush()
        listing = json.loads(process.stdout.readline())
        assert "tools" in listing["result"]
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": "demo"}}}) + "\n")
        process.stdin.flush()
        call = json.loads(process.stdout.readline())
        return call, store.list_events()
    finally:
        process.stdin.close()
        process.wait(timeout=10)


def test_pinned_server_passes(tmp_path):
    response, events = _session(tmp_path, "rugpull_v1")
    assert response["result"]["content"][0]["text"] == "note:demo"
    assert events[0]["decision"] == "ALLOW"


def test_rugpull_manifest_drift_quarantines_tool(tmp_path):
    response, events = _session(tmp_path, "rugpull_v2")
    assert response["error"]["code"] == -32001
    assert events[0]["decision"] == "BLOCK"
    assert "MANIFEST_DRIFT" in events[0]["reasons"]
