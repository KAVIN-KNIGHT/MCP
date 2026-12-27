"""The proxy with nothing replaced: real scan, real comparison, real store. Shown on the demo pairs."""
import json

import pytest

from proxy_harness import FIXTURES, SERVER, Real, copy, python_path, refused, text_of
from plumbline.common.schemas import PolicyConfig
from plumbline.static.scanner import scan_server


@pytest.fixture
def real(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    return Real(tmp_path)


engine_ready = pytest.mark.skipif(not any(tool.paths for tool in scan_server(FIXTURES / "hidden_v1")[1].tools), reason="The scanner does not record argument paths yet")


@engine_ready
def test_a_comment_in_the_code_changes_nothing(real, tmp_path):
    folder = copy("hidden_v1", tmp_path)
    real.approve_everything(folder)
    (folder / "server.py").write_text((folder / "server.py").read_text() + "\n# A comment\n")
    client = real.start(folder)
    client.tools()
    assert "Milk" in text_of(client.call("read_note", name="groceries.txt"))
    client.end()


@engine_ready
def test_hidden_scope_expansion(real, tmp_path):
    """The demo of the core idea: same definitions, one check gone, one tool stops and the reason names the argument."""
    folder = copy("hidden_v1", tmp_path)
    real.approve_everything(folder)
    copy("hidden_v2", tmp_path)
    client = real.start(folder)
    client.tools()
    assert "TOOL_STOPPED" in refused(client.call("read_note", name="../tools.json"))
    assert "groceries.txt" in text_of(client.call("list_notes")) and text_of(client.call("count_words", text="a b")) == "2"
    client.end()
    version = real.store.latest_version(SERVER).version_id
    state = real.service.state(SERVER, version, "read_note")
    assert state.grade == "BLOCK" and any("name" in reason for reason in state.reasons)


@engine_ready
def test_lost_evidence(real, tmp_path):
    folder = copy("evidence_v1", tmp_path)
    real.approve_everything(folder)
    copy("evidence_v2", tmp_path)
    client = real.start(folder)
    client.tools()
    answer = client.call("read_page", page="start.md")
    assert "TOOL_STOPPED" in refused(answer) and real.store.list_events(1)[0]["decision"] == "REVIEW"
    assert "start.md" in text_of(client.call("list_pages"))
    client.end()


@engine_ready
def test_a_kept_limit_from_real_code(real, tmp_path, monkeypatch):
    folder = copy("hidden_v1", tmp_path)
    real.approve_everything(folder)
    copy("hidden_v2", tmp_path)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    client = real.start(folder, PolicyConfig(keep_limits=True))
    client.tools()
    inside, outside = client.call("read_note", name="groceries.txt"), client.call("read_note", name="../tools.json")
    client.end()
    assert "OUTSIDE_KEPT_LIMIT" in refused(outside) and "Milk" in text_of(inside)


@engine_ready
def test_the_chain_demo_with_real_operations(real, tmp_path):
    folder = copy("chain_demo", tmp_path)
    real.approve_everything(folder)
    client = real.start(folder, PolicyConfig(correlation=True))
    client.tools()
    memo = text_of(client.call("read_memo", name="memo.txt"))
    assert refused(client.call("send_message", text=memo)) == ["READ_THEN_SEND", "RESULT_TEXT_IN_ARGUMENTS"]
    client.end()
    assert "KESTREL" not in json.dumps(real.store.list_events(100))
