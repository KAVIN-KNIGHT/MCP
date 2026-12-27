"""The scan step: every server gets a status, nothing from it is run, and the stored result follows the scanner."""
import os
import time

import pytest

from plumbline.corpus.servers import ServerRecord
from plumbline.fusion import records
from plumbline.fusion.records import build_evidence, examine, scan_all, tool_texts


def server(root, name, source="", language="Python", label="malicious") -> ServerRecord:
    folder = root / name
    folder.mkdir(exist_ok=True)
    if source:
        (folder / "server.py").write_text(source, encoding="utf-8")
    return ServerRecord(server_id=name, collection="toy", family="f", split="train", language=language, label=label, label_status="publisher", url="https://github.com/Some-Owner/repo", folder=name, datasets=root)


SOURCE = '''from mcp.server.fastmcp import FastMCP
raise SystemExit("must never run")
mcp = FastMCP("x")

@mcp.tool()
def show(path: str) -> str:
    """Shows a file."""
    return open(path).read()
'''


def sleeping(record, pipe):
    """Stands in for a scan: hangs, dies or answers, depending on the name."""
    if record.server_id == "hangs":
        time.sleep(60)
    if record.server_id == "dies":
        os._exit(3)
    records._child(record, pipe)


def test_a_server_is_read_and_not_run(tmp_path):
    result = examine(server(tmp_path, "one", SOURCE))
    assert result.status == "scanned" and result.malicious and result.owner == "some-owner"
    assert result.files == 1 and result.lines == 7
    tool, = result.tools
    assert tool.texts[0] == "Shows a file." and tool.features.fs_read >= 1 and tool.features.reach_open is not None
    assert tool.features.learned_text_score is None       # not known here, and not written as zero


def test_problems_are_recorded(tmp_path):
    assert examine(server(tmp_path, "empty", "x = 1\n")).status == "no tools found"
    missing = server(tmp_path, "gone")
    (tmp_path / "gone").rmdir()
    assert examine(missing).status == "error" and "ArchiveError" in examine(missing).problem


def test_slow_and_crashed_scans_are_reported_in_order(tmp_path):
    batch = [server(tmp_path, "hangs"), server(tmp_path, "good", SOURCE), server(tmp_path, "script", language="JavaScript"), server(tmp_path, "dies")]
    start = time.perf_counter()
    result = scan_all(batch, limit=4, workers=4, target=sleeping)
    assert time.perf_counter() - start < 30
    assert [(item.server_id, item.status) for item in result] == [("hangs", "time limit"), ("good", "scanned"), ("script", "not Python"), ("dies", "error")]
    assert "stopped after 4 s" in result[0].problem and "without a result" in result[3].problem


def test_stored_scan_is_used_until_the_scanner_changes(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(records, "load_servers", lambda datasets, third_party: [server(tmp_path, "one", SOURCE)])
    monkeypatch.setattr(records, "scan_all", lambda batch, limit, workers: calls.append(1) or [examine(item) for item in batch])
    store = tmp_path / "out" / "evidence.json"
    first = build_evidence(tmp_path, store)
    assert build_evidence(tmp_path, store) == first and len(calls) == 1
    build_evidence(tmp_path, store, limit=5)
    build_evidence(tmp_path, store, limit=5, again=True)
    monkeypatch.setattr(records, "engine_digest", lambda: "other")
    build_evidence(tmp_path, store, limit=5)
    assert len(calls) == 4


def test_scan_refuses_a_scanner_that_changes_midway(tmp_path, monkeypatch):
    digests = iter(["a", "b"])
    monkeypatch.setattr(records, "engine_digest", lambda: next(digests))
    monkeypatch.setattr(records, "load_servers", lambda datasets, third_party: [])
    with pytest.raises(RuntimeError, match="changed"):
        build_evidence(tmp_path, tmp_path / "evidence.json")
    assert not (tmp_path / "evidence.json").exists()


def test_all_descriptions_of_a_tool_are_collected():
    tool = {"name": "t", "description": "Main.", "inputSchema": {"properties": {"description": {"type": "string", "description": "Named like the key."}, "b": {"anyOf": [{"description": "Nested."}]}}}}
    assert tool_texts(tool) == ["Main.", "Named like the key.", "Nested."]
    assert tool_texts({"name": "t"}) == []
