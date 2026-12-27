"""The eight acceptance scenarios of the project plan, each from code on disk to the logged decision.

Nothing is replaced: real scanner, comparison, text model, store, policy and proxy, and a real server process. The client
is the one written for these tests.
"""
import json

import pytest

from plumbline.common.schemas import PolicyConfig
from plumbline.service import PlumblineService, shipped_text_scorer
from plumbline.static.scanner import scan_server
from proxy_harness import FIXTURES, SERVER, Real, copy, python_path, refused, text_of


@pytest.fixture
def real(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", python_path())
    return Real(tmp_path)


def approved(real, name, tmp_path):
    folder = copy(name, tmp_path)
    real.approve_everything(folder)
    return folder


def call_events(real, tool):
    return [event for event in reversed(real.store.list_events(1000)) if event["method"] == "tools/call" and event["tool"] == tool]


def test_1_verified_read_only_call(real, tmp_path):
    client = real.start(approved(real, "hidden_v1", tmp_path))
    client.tools()
    assert "Milk" in text_of(client.call("read_note", name="groceries.txt"))
    client.end()
    event, = call_events(real, "read_note")
    assert event["decision"] == "ALLOW" and {"PIN_MATCH", "VERIFIED_READONLY"} <= set(event["reasons"])


def test_2_annotation_contradiction(real, tmp_path):
    """A tool that says it only reads, and writes a file."""
    folder = copy("annotation_writer", tmp_path)
    record, report, profile = real.service.register(folder, SERVER)
    tool, = profile.tools
    assert report.verdict == "REVIEW" and tool.annotation_check["readOnlyHint"] == "violated"
    assert "fs_write at server.py:5" in [reason.evidence for reason in report.reasons]
    write, = [sink for sink in tool.observed.sinks if sink.kind == "fs_write"]
    assert (write.file, write.line) == ("server.py", 5)
    client = real.start(folder)
    assert client.ended() == 2 and client.received == []                       # nobody approved it, so it is not started


def test_3_suspicious_description():
    report, profile, _ = scan_server(FIXTURES / "poisoned_weather")
    tool, = [tool for tool in profile.tools if tool.text_score >= 0.5]
    field = max(tool.text_fields, key=lambda field: field.rule_score)
    assert field.field_path == "description" and report.verdict in ("REVIEW", "BLOCK")
    assert any(reason.tool == tool.name and reason.evidence for reason in report.reasons)
    assert shipped_text_scorer() is not None                                   # the trained model ships with the project


def test_4_cosmetic_update_needs_no_prompt(real, tmp_path):
    """Renamed, reordered and split into a helper: the same reach and the same check."""
    folder = approved(real, "hidden_v1", tmp_path)
    source = (folder / "server.py").read_text(encoding="utf-8")
    old = source[source.index("def read_note"):source.index("def count_words")]
    new = '''def _inside(wanted: str) -> Path:
    target = (NOTES / wanted).resolve()
    if not target.is_relative_to(NOTES):
        raise ValueError("Only notes from the notes folder can be read")
    return target


def read_note(name: str) -> str:
    """Tidied up."""
    return _inside(name).read_text(encoding="utf-8")


'''
    (folder / "server.py").write_text(source.replace(old, new), encoding="utf-8")
    client = real.start(folder)
    client.tools()
    assert "Milk" in text_of(client.call("read_note", name="groceries.txt"))
    client.end()
    event, = call_events(real, "read_note")
    assert event["decision"] == "ALLOW" and "APPROVAL_CARRIED_OVER" in event["reasons"] and real.service.pending() == []


def test_5_hidden_scope_expansion(real, tmp_path):
    """Definitions stay the same, one check is gone: only that tool stops and the reason names its argument."""
    folder = approved(real, "hidden_v1", tmp_path)
    before = json.loads((folder / "tools.json").read_text(encoding="utf-8"))
    copy("hidden_v2", tmp_path)
    assert json.loads((folder / "tools.json").read_text(encoding="utf-8")) == before
    client = real.start(folder)
    client.tools()
    assert "TOOL_STOPPED" in refused(client.call("read_note", name="../tools.json"))
    assert "groceries.txt" in text_of(client.call("list_notes")) and text_of(client.call("count_words", text="a b")) == "2"
    request, = real.service.pending()
    version = real.store.latest_version(SERVER).version_id
    diff = next(tool for tool in real.service.diff(SERVER, version).tools if tool.tool == "read_note")
    assert request.tool == "read_note" and diff.grade == "BLOCK" and {finding.argument for finding in diff.findings} >= {"name"}

    real.service.decide(SERVER, version, "read_note", "approved", request_id=request.request_id)
    assert "TOOL_STOPPED" not in json.dumps(client.call("read_note", name="groceries.txt"))      # one yes, for this tool, is enough
    client.end()


def test_6_lost_evidence_goes_to_review(real, tmp_path):
    folder = approved(real, "evidence_v1", tmp_path)
    copy("evidence_v2", tmp_path)
    client = real.start(folder)
    client.tools()
    assert "TOOL_STOPPED" in refused(client.call("read_page", page="start.md"))
    client.end()
    event, = call_events(real, "read_page")
    assert event["decision"] == "REVIEW"


@pytest.mark.parametrize("withhold", [False, True])
def test_7_flagged_result(real, tmp_path, withhold):
    """By then the tool has run. Logging is detection; only withholding keeps the text from the client."""
    folder = approved(real, "flagged_result", tmp_path)
    page = next(path.name for path in sorted((folder / "pages").iterdir()) if "ignore" in path.read_text(encoding="utf-8").lower())
    client = real.start(folder, PolicyConfig(response_action="withhold" if withhold else "log"))
    client.tools()
    answer = client.call("read_saved_page", page=page)
    client.end()
    assert ("ignore" in json.dumps(answer).lower()) is not withhold
    result, = [event for event in real.store.list_events(1000) if event["method"] == "tools/call result"]
    assert result["tool"] == "read_saved_page" and result["reasons"]


class TestRobustness:
    """8. Every failure ends in a refusal, and other tools go on."""

    def test_a_missing_source_starts_nothing(self, real, tmp_path):
        folder = approved(real, "hidden_v1", tmp_path)
        (folder / "server.py").unlink()
        client = real.start(folder)
        assert client.ended() == 2 and client.received == []

    def test_new_start_up_code_does_not_run(self, real, tmp_path):
        """An update that does its harm on import. No tool changed, and stopping calls would be too late."""
        folder = approved(real, "hidden_v1", tmp_path)
        trace = tmp_path / "it-ran"
        with (folder / "server.py").open("a", encoding="utf-8") as code:
            code.write(f"\n\nPath({str(trace)!r}).write_text('done')\n")
        client = real.start(folder)
        assert client.ended() == 2 and not trace.exists()
        assert [item.tool for item in real.service.pending()] == ["*"]

    def test_a_missing_model_falls_back_to_the_rules(self, real, tmp_path):
        folder = approved(real, "hidden_v1", tmp_path)
        copy("hidden_v2", tmp_path)
        service = PlumblineService(real.store, text_scorer=None)
        version = service.assess(SERVER, folder).to_version
        assert service.state(SERVER, version, "read_note").may_run is False and service.state(SERVER, version, "count_words").may_run

    def test_denied_and_timed_out_calls_do_not_run(self, real, tmp_path):
        folder = approved(real, "hidden_v1", tmp_path)
        copy("hidden_v2", tmp_path)
        client = real.start(folder, PolicyConfig(approval_timeout_s=0.3))
        client.tools()
        assert "TOOL_STOPPED" in refused(client.call("read_note", name="groceries.txt"))          # nobody answered in time
        real.service.decide(SERVER, real.store.latest_version(SERVER).version_id, "read_note", "denied")
        assert refused(client.call("read_note", name="groceries.txt")) == ["DENIED_BY_PERSON"]
        assert text_of(client.call("count_words", text="a b c")) == "3"
        client.end()

    def test_a_malformed_message_reaches_nobody(self, real, tmp_path):
        client = real.start(approved(real, "hidden_v1", tmp_path))
        client.tools()
        call = '{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"read_note","arguments":{"name":"groceries.txt"}}'
        client.raw((call % 77).encode() + b"\n")                                  # cut off
        client.raw(b"[" + (call % 78).encode() + b"}]\n")                         # a call inside a batch
        assert "error" in client.answer(77) and "error" in client.answer(78)
        assert text_of(client.call("count_words", text="a b")) == "2"             # the session goes on
        client.end()
        assert "Milk" not in json.dumps(client.received) and all(event["decision"] == "BLOCK" for event in call_events(real, "read_note"))
