"""The store: one set of tests for every implementation, then what only a file on disk has to prove."""
import gc
import inspect
import json
import multiprocessing
import os
import sqlite3
import stat
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

import pytest

from plumbline.common.hashing import manifest_hash, text_hash
from plumbline.common.schemas import (
    ArgumentPath, AuditEvent, CapabilityProfile, Declared, Finding, Launcher, PinRecord, Reason, ScanReport, ToolApproval, ToolProfile,
    UpdateDiffReport,
)
from plumbline.store import schema
from plumbline.store.db import Store
from plumbline.store.errors import AlreadyDecided, InvalidInput, PlumblineError, QuestionArrived, StoreError, UnknownRequest, UnknownVersion
from plumbline.store.interface import Storage, StoredComparison
from plumbline.store.ledger import WHOLE_SERVER, Ledger
from plumbline.store.memory import MemoryStore
from plumbline.store.redact import without_secrets


def manifest(*names, text="Reads a note"):
    return [{"name": name, "description": f"{text}: {name}", "inputSchema": {"type": "object"}} for name in names]


def scan(server="demo", source="sha256:1", names=("read", "write"), verdict="ALLOW", text="Reads a note", **profile):
    """A stored scan: report, profile and definitions that belong together."""
    tools = [ToolProfile(name=tool["name"], text_score=0, declared=Declared(description_hash=text_hash(tool["description"]))) for tool in manifest(*names, text=text)]
    report = ScanReport(server_id=server, verdict=verdict, score=0, profile_ref=f"profiles/{server}.json", reasons=[Reason(code="X", tool=name, evidence="line 1") for name in names])
    return report, CapabilityProfile(server_id=server, source_hash=source, tools=tools, **profile), manifest(*names, text=text)


def comparison(detail="first", **basis):
    finding = Finding(code="STARTUP_CHANGED", grade="REVIEW", detail=detail)
    return StoredComparison(UpdateDiffReport(old_hash="a", new_hash="b", grade="REVIEW", server_findings=[finding]), basis, {1: [finding]})


class TestStorage:
    """What the service, proxy, dashboard and command line rely on. A new implementation only has to be added to the fixture."""

    @pytest.fixture(params=["memory", "sqlite", "sqlite in memory"])
    def store(self, request, tmp_path):
        store = {"memory": MemoryStore, "sqlite": lambda: Store(tmp_path / "new" / "state.sqlite3"), "sqlite in memory": lambda: Store(":memory:")}[request.param]()
        yield store
        store.close()

    def test_has_every_method_of_the_interface(self, store):
        for name, method in inspect.getmembers(Storage, inspect.isfunction):
            if not name.startswith("_"):
                assert list(inspect.signature(getattr(type(store), name)).parameters) == list(inspect.signature(method).parameters), name

    # ------------------------------------------------------------ versions

    def test_versions_are_kept_and_the_same_source_is_one_version(self, store):
        first = store.add_version(*scan(source="sha256:1"), "/srv/v1")
        second = store.add_version(*scan(source="sha256:2", names=("read",), verdict="BLOCK"), "/srv/v2")
        again = store.add_version(*scan(source="sha256:1"), "/somewhere/else")
        other = store.add_version(*scan(server="other", source="sha256:1"))
        assert [first.version_id, second.version_id, again.version_id, other.version_id] == [1, 2, 1, 1]
        assert again == first and first.source_path == "/srv/v1" and other.source_path is None
        assert store.versions("demo") == [first, second] and store.servers() == ["demo", "other"]
        assert (first.verdict, second.verdict) == ("ALLOW", "BLOCK") and first.manifest_hash == manifest_hash(manifest("read", "write"))
        assert [tool.name for tool in store.profile("demo", 1).tools] == ["read", "write"] and store.manifest("demo", 2) == manifest("read")
        assert store.report("demo", 2).verdict == "BLOCK" and store.version_for_source("demo", "sha256:2") == second
        # Scanned last, although it is not the highest number.
        assert store.latest_version("demo") == first

    def test_unknown_records_are_none_or_empty(self, store):
        assert store.version("demo", 1) is store.latest_version("demo") is store.version_for_source("demo", "x") is store.profile("demo", 1) is None
        assert store.report("demo", 1) is store.manifest("demo", 1) is store.served_manifest("demo", 1) is store.comparison("demo", 1) is store.get_pin("demo") is None
        assert store.versions("demo") == store.decisions("demo") == store.analyses("demo", 1) == store.requests() == store.servers() == store.sessions() == []
        assert store.request(1) is None and store.close_request(1, "expired") is False

    def test_a_newer_analyser_adds_a_scan_and_keeps_the_old_one(self, store):
        store.add_version(*scan(analysis_version="v2", startup_digest="old"))
        record = store.add_version(*scan(analysis_version="v3", startup_digest="new", verdict="REVIEW"))
        store.add_version(*scan(analysis_version="v3", startup_digest="ignored"))
        assert record.version_id == 1 and record.verdict == "REVIEW" and store.analyses("demo", 1) == ["v3", "v2"]
        assert store.profile("demo", 1).startup_digest == "new" and store.profile("demo", 1, "v2").startup_digest == "old"
        assert store.report("demo", 1, "v2").verdict == "ALLOW" and store.profile("demo", 1, "v9") is None

    def test_text_from_a_server_comes_back_unchanged(self, store):
        name, text = "réad\x1b[31m\u202e", "zero\x00byte \U0001f9ea '; DROP TABLE plumbline_versions; --"
        store.add_version(*scan(names=(name,), text=text))
        store.add_decisions("demo", 1, [name], "approved", reason=text)
        assert store.profile("demo", 1).tools[0].name == name and store.manifest("demo", 1) == manifest(name, text=text)
        assert store.decisions("demo")[0].reason == text and store.servers() == ["demo"]

    def test_records_are_copies(self, store):
        store.add_version(*scan())
        store.version("demo", 1).verdict = "BLOCK"
        store.manifest("demo", 1).clear()
        store.profile("demo", 1).tools.clear()
        assert store.version("demo", 1).verdict == "ALLOW" and store.manifest("demo", 1) and store.profile("demo", 1).tools

    def test_served_definitions_are_kept_beside_the_scanned_ones(self, store):
        store.add_version(*scan())
        assert store.served_manifest("demo", 1) is None
        store.save_served_manifest("demo", 1, manifest("read", text="As served"))
        store.save_served_manifest("demo", 1, manifest("read", text="Served later"))
        assert store.served_manifest("demo", 1) == manifest("read", text="Served later") and store.manifest("demo", 1) == manifest("read", "write")
        with pytest.raises(UnknownVersion):
            store.save_served_manifest("demo", 2, [])

    # ------------------------------------------------------------ decisions and requests

    def test_decisions_are_appended_in_order(self, store):
        store.add_version(*scan())
        store.add_version(*scan(source="sha256:2"))
        store.add_decisions("demo", 1, ["read", "write"], "approved", by="asha", reason="looked at it")
        store.add_decisions("demo", 1, ["read"], "denied", by="ben")
        store.add_decisions("demo", 2, ["read"], "approved", at="2026-01-02T03:04:05+00:00")
        assert [(item.tool, item.version_id, item.decision, item.decided_by, item.reason) for item in store.decisions("demo")] == [
            ("read", 1, "approved", "asha", "looked at it"), ("write", 1, "approved", "asha", "looked at it"), ("read", 1, "denied", "ben", ""), ("read", 2, "approved", "user", "")]
        assert store.decisions("demo", 2)[0].decided_at == "2026-01-02T03:04:05+00:00" and len(store.decisions("demo", 1)) == 3
        assert store.ledger("demo").approvals("read") == {2: 3} and store.ledger("demo").newest_approved() == 2

    def test_nothing_is_recorded_for_an_unknown_version(self, store):
        store.add_version(*scan())
        for call in (lambda: store.add_decisions("demo", 7, ["read"], "approved"), lambda: store.open_request("demo", 7, "read", "REVIEW", []), lambda: store.save_comparison("demo", 7, comparison())):
            with pytest.raises(UnknownVersion, match="has no version 7"):
                call()
        assert store.decisions("demo") == [] and store.requests() == []

    def test_one_pending_request_per_tool_and_version(self, store):
        store.add_version(*scan())
        first = store.open_request("demo", 1, "read", "BLOCK", ["CHECK_REMOVED: gone"])
        assert store.open_request("demo", 1, "read", "REVIEW", ["something else"]) == first
        write = store.open_request("demo", 1, "write", "REVIEW", [], was_stopped=False)
        assert store.requests("demo") == [first, write] and store.requests("other") == [] and store.requests(was_stopped=False) == [write]
        assert store.close_request(first.request_id, "expired") and not store.close_request(first.request_id, "approved", by="late")
        assert store.request(first.request_id).status == "expired" and store.requests() == [write]
        assert store.open_request("demo", 1, "read", "BLOCK", []).request_id not in (first.request_id, write.request_id)
        assert len(store.requests(status=None)) == 3

    def test_a_decision_closes_its_request_and_only_that(self, store):
        store.add_version(*scan())
        store.add_version(*scan(source="sha256:2"))
        read, write = (store.open_request("demo", 1, tool, "REVIEW", []) for tool in ("read", "write"))
        newer = store.open_request("demo", 2, "read", "REVIEW", [])
        store.add_decisions("demo", 1, ["read"], "denied", by="asha")
        closed = store.request(read.request_id)
        assert (closed.status, closed.decided_by) == ("denied", "asha") and closed.decided_at
        assert store.requests() == [write, newer]

    def test_a_late_decision_on_a_closed_request_records_nothing(self, store):
        store.add_version(*scan())
        request = store.open_request("demo", 1, "read", "REVIEW", [])
        store.add_decisions("demo", 1, ["read"], "approved", by="asha", request_id=request.request_id)
        with pytest.raises(AlreadyDecided, match="already approved by asha"):
            store.add_decisions("demo", 1, ["read"], "denied", by="ben", request_id=request.request_id)
        with pytest.raises(UnknownRequest):
            store.add_decisions("demo", 1, ["read"], "denied", request_id=99)
        assert [item.decided_by for item in store.decisions("demo")] == ["asha"] and store.request(request.request_id).status == "approved"

    def test_questions_about_one_tool_stand_side_by_side(self, store):
        store.add_version(*scan())
        tool = store.open_request("demo", 1, "read", "REVIEW", ["stopped"])
        first, second = (store.open_request("demo", 1, "read", "REVIEW", [subject], was_stopped=False, kind="call", subject=subject) for subject in ("c1", "c2"))
        definition = store.open_request("demo", 1, "read", "REVIEW", [], was_stopped=False, kind="definition", subject="d1")
        assert len({item.request_id for item in (tool, first, second, definition)}) == 4 and (first.kind, first.subject, tool.kind, tool.subject) == ("call", "c1", "tool", "")
        assert store.open_request("demo", 1, "read", "REVIEW", ["other"], kind="call", subject="c1") == first and store.request(definition.request_id) == definition
        with pytest.raises(InvalidInput):
            store.open_request("demo", 1, "read", "REVIEW", [], subject="x" * 201)
        store.add_decisions("demo", 1, ["read"], "approved")
        assert store.requests() == [first, second, definition]
        store.add_decisions("demo", 1, ["read"], "approved", request_id=second.request_id)
        assert store.requests() == [first, definition] and len(store.decisions("demo")) == 1
        with pytest.raises(UnknownRequest):
            store.add_decisions("demo", 1, ["write"], "approved", request_id=first.request_id)
        with pytest.raises(QuestionArrived) as raised:
            store.add_decisions("demo", 1, ["read", "write"], "approved", request_id=first.request_id, seen=set())
        assert raised.value.request_ids == [definition.request_id]
        store.add_decisions("demo", 1, ["read"], "denied")
        assert store.requests() == [] and store.request(first.request_id).status == "denied"

    def test_a_yes_can_be_used_once(self, store):
        store.add_version(*scan())
        ids = []
        for subject in ("c1", "c1", "", "c2"):
            ids.append(store.open_request("demo", 1, "read", "REVIEW", [], kind="call" if subject else "tool", subject=subject).request_id)
            store.add_decisions("demo", 1, ["read"], "approved", request_id=ids[-1])
        denied = store.open_request("demo", 1, "read", "REVIEW", [], kind="call", subject="c3")
        store.close_request(denied.request_id, "denied")
        assert store.answered_yes("demo", 1, "read", "c1").request_id == ids[1]
        assert [found.request_id if found else None for found in (store.use_answer("demo", 1, "read", "c1") for _ in range(3))] == [ids[0], ids[1], None]
        assert store.answered_yes("demo", 1, "read", "c1").request_id == ids[1]         # used or not
        for subject, tool, version in (("", "read", 1), ("c3", "read", 1), ("c2", "write", 1), ("c2", "read", 2)):
            assert store.use_answer("demo", version, tool, subject) is None and store.answered_yes("demo", version, tool, subject) is None

    def test_served_definitions_are_added_one_by_one(self, store):
        store.add_version(*scan())
        read, write = manifest("read", "write", text="As served")
        assert store.add_served_definitions("demo", 1, [read]) == [] and store.add_served_definitions("demo", 1, [write, dict(reversed(read.items()))]) == []
        changed = {**read, "description": "Other"}
        assert store.add_served_definitions("demo", 1, [changed, write]) == ["read"] and store.served_manifest("demo", 1) == [read, write]
        assert store.add_served_definitions("demo", 1, [changed], replace=True) == [] and store.served_manifest("demo", 1) == [changed, write]
        # Python calls these equal, JSON does not.
        assert store.add_served_definitions("demo", 1, [{"name": "n", "x": 1}]) == [] and store.add_served_definitions("demo", 1, [{"name": "n", "x": True}]) == ["n"]
        with pytest.raises(UnknownVersion):
            store.add_served_definitions("demo", 2, [read])

    # ------------------------------------------------------------ comparisons

    def test_the_same_basis_keeps_the_first_comparison(self, store):
        store.add_version(*scan())
        store.save_comparison("demo", 1, comparison("first", tools={"read": 1}))
        store.save_comparison("demo", 1, comparison("second", tools={"read": 1}))
        store.save_comparison("demo", 1, comparison("third", tools={"read": 2}))
        found = store.comparison("demo", 1, {"tools": {"read": 1}})
        assert found.report.server_findings[0].detail == "first" and found.basis == {"tools": {"read": 1}} and found.server_level[1][0].detail == "first"
        assert store.comparison("demo", 1).report.server_findings[0].detail == "third" and store.comparison("demo", 1, {"tools": {}}) is None

    def test_without_a_text_scorer_the_better_informed_comparison_wins(self, store):
        store.add_version(*scan())
        store.save_comparison("demo", 1, comparison("plain", a=1))
        assert store.comparison("demo", 1, {"a": 1}, scorer="model-1") is None
        store.save_comparison("demo", 1, comparison("scored", a=1), scorer="model-1")
        for scorer in ("", "model-1"):
            assert store.comparison("demo", 1, {"a": 1}, scorer=scorer).report.server_findings[0].detail == "scored"

    def test_the_mark_changes_with_everything_a_state_depends_on(self, store):
        marks = [store.state_mark("demo")]
        for change in (lambda: store.add_version(*scan()), lambda: store.add_decisions("demo", 1, ["read"], "approved"), lambda: store.save_comparison("demo", 1, comparison(a=1)),
                       lambda: store.add_version(*scan(analysis_version="v9"))):
            change()
            marks.append(store.state_mark("demo"))
        assert len(set(marks)) == 5
        store.add_version(*scan(server="other"))
        store.add_event(AuditEvent(server_id="demo", method="tools/call", decision="ALLOW"))
        assert store.state_mark("demo") == marks[-1]

    # ------------------------------------------------------------ audit log

    def test_events_newest_first_and_one_row_per_session(self, store):
        def event(number, session, method="tools/call", decision="ALLOW", server="demo"):
            store.add_event(AuditEvent(ts=f"2026-12-25T10:00:0{number}+00:00", server_id=server, session_id=session, method=method, decision=decision, tool="read", reasons=["PIN_MATCH"]))
        event(0, "")
        event(1, "a", method="tools/list")
        event(2, "a")
        event(3, "b", server="other")
        event(4, "a", decision="BLOCK")
        event(5, "a", decision="REVIEW")
        assert [row["ts"][18] for row in store.list_events()] == ["5", "4", "3", "2", "1", "0"] and store.count_events() == 6
        assert [row["ts"][18] for row in store.list_events(2, session_id="a")] == ["5", "4"] and len(store.list_events(server_id="other")) == 1
        assert store.list_events(0) == [] and AuditEvent.model_validate(store.list_events(1)[0]).reasons == ["PIN_MATCH"]
        assert store.sessions() == [
            {"session_id": "a", "server_id": "demo", "started_at": "2026-12-25T10:00:01+00:00", "last_event_at": "2026-12-25T10:00:05+00:00", "calls": 3, "allowed": 1, "stopped": 2, "events": 4},
            {"session_id": "b", "server_id": "other", "started_at": "2026-12-25T10:00:03+00:00", "last_event_at": "2026-12-25T10:00:03+00:00", "calls": 1, "allowed": 1, "stopped": 0, "events": 1}]
        assert [row["session_id"] for row in store.sessions(1)] == ["a"] and [row["session_id"] for row in store.sessions(server_id="other")] == ["b"]

    # ------------------------------------------------------------ credentials

    def test_credentials_quoted_from_code_are_not_stored(self, store):
        token, other = "ghp_" + "a1B2" * 9, "ghp_" + "c3D4" * 9
        report, profile, tools = scan()
        profile.tools[0].constants = {"HEADERS": f"{{'Authorization': 'token {token}'}}", "HOME": "'https://svc:pa55word@api.example.invalid/v1'", "KEY": "'-----BEGIN PRIVATE KEY-----\\nMIIabc\\n-----END PRIVATE KEY-----'"}
        profile.tools[0].paths = [ArgumentPath(call="requests.get", operation="network_read", reach="fixed", target=f"https://api.example.invalid/?key={token}")]
        report.reasons[0].evidence = f"token {token}"
        store.add_version(report, profile, tools)
        store.add_event(AuditEvent(server_id="demo", method="tools/call", decision="ALLOW", args_summary={"error": f"bad token {token}"}))
        kept = store.profile("demo", 1).model_dump_json() + store.report("demo", 1).model_dump_json() + json.dumps(store.list_events())
        assert token not in kept and "pa55word" not in kept and "MIIabc" not in kept and "@api.example.invalid/v1" in kept
        # Exchanging a token is still a visible change.
        profile.source_hash, profile.tools[0].constants["HEADERS"] = "sha256:2", f"{{'Authorization': 'token {other}'}}"
        store.add_version(report, profile, tools)
        assert store.profile("demo", 1).tools[0].constants["HEADERS"] != store.profile("demo", 2).tools[0].constants["HEADERS"]

    def test_the_version_shown_last_is_remembered(self, store):
        assert store.shown_version("demo") is None
        store.add_version(*scan())
        store.add_version(*scan(source="sha256:2"))
        assert store.shown_version("demo") is None
        store.note_shown("demo", 2)
        store.note_shown("demo", 1)
        store.add_version(*scan(source="sha256:3"))
        assert store.shown_version("demo") == 1 and store.shown_version("other") is None
        with pytest.raises(UnknownVersion):
            store.note_shown("demo", 9)

    # ------------------------------------------------------------ Review 1 interface

    def pin(self, tools, **values):
        return PinRecord(server_id="demo", manifest_hash=manifest_hash(tools), profile_ref="profiles/demo.json", launcher=Launcher(command="python", args=["x"]), **values)

    def test_scan_and_pin_the_old_way(self, store):
        report, profile, tools = scan()
        store.save_scan(report, profile)
        assert store.manifest("demo", 1) is None and store.get_profile("demo") == profile and store.get_pin("demo") is None
        pin = self.pin(tools)
        store.save_pin(pin, tools)
        assert store.get_pin("demo") == (pin, tools)            # as stored, without a source
        assert [version.version_id for version in store.versions("demo")] == [1] and store.manifest("demo", 1) == tools and store.version("demo", 1).manifest_hash == pin.manifest_hash
        assert [(item.tool, item.decision) for item in store.decisions("demo")] == [("read", "approved"), ("write", "approved"), (WHOLE_SERVER, "approved")]
        store.add_decisions("demo", 1, ["write"], "denied")
        assert store.get_pin("demo") == (pin, manifest("read"))

    def test_a_pin_never_attaches_to_a_scan_of_something_else(self, store):
        store.save_scan(*scan(source="sha256:2", text="Different text")[:2])
        tools = manifest("read", "write")
        store.save_pin(self.pin(tools), tools)
        assert [version.source_hash for version in store.versions("demo")] == ["sha256:2", f"unknown:{manifest_hash(tools)}"]
        assert store.decisions("demo", 1) == [] and store.profile("demo", 2) is None and store.version("demo", 2).verdict == "REVIEW"
        store.save_pin(self.pin(tools, source_snapshot="sha256:3"), tools)
        assert store.version_for_source("demo", "sha256:3").version_id == 3 and store.get_pin("demo")[0].source_snapshot == "sha256:3"
        with pytest.raises(UnknownVersion):
            store.save_pin(self.pin(tools, version_id=9), tools)

    def test_a_pin_without_tools_still_counts(self, store):
        store.save_pin(self.pin([]), [])
        assert store.get_pin("demo")[1] == [] and store.version("demo", 1).verdict == "REVIEW"

    def test_an_approved_version_can_be_read_as_a_pin(self, store):
        store.add_version(*scan())
        store.add_decisions("demo", 1, ["read"], "approved")
        pin, tools = store.get_pin("demo")
        assert tools == manifest("read") and (pin.version_id, pin.source_snapshot) == (1, "sha256:1") and pin.manifest_hash == manifest_hash(manifest("read", "write"))

    def test_dashboard_snapshot(self, store):
        store.save_scan(*scan(source="sha256:1")[:2])
        store.save_scan(*scan(source="sha256:2", verdict="BLOCK")[:2])
        store.save_scan(*scan(server="other")[:2])
        store.save_pin(self.pin(manifest("read", "write"), source_snapshot="sha256:1"), manifest("read", "write"))
        for _ in range(3):
            store.add_event(AuditEvent(server_id="demo", method="tools/call", decision="ALLOW"))
        snapshot = json.loads(json.dumps(store.dashboard_snapshot()))
        assert [report["server_id"] for report in snapshot["reports"]] == ["demo", "other"] and [pin["server_id"] for pin in snapshot["pins"]] == ["demo"]
        assert len(snapshot["profiles"]) == 2 and snapshot["event_count"] == len(snapshot["events"]) == 3

    def test_shared_between_threads(self, store):
        store.add_version(*scan())
        def work(number):
            store.add_decisions("demo", 1, ["read"], "approved", by=f"thread-{number}")
            store.add_event(AuditEvent(server_id="demo", method="tools/call", decision="ALLOW", session_id="s"))
            return store.open_request("demo", 1, "write", "REVIEW", []).request_id
        with ThreadPoolExecutor(8) as pool:
            assert len(set(pool.map(work, range(80)))) == 1
        assert len({item.decided_by for item in store.decisions("demo")}) == 80 and store.count_events() == 80


# ---------------------------------------------------------------- which decisions count

def ledger(*items):
    return Ledger(ToolApproval(server_id="demo", tool=tool, version_id=version, decision=decision) for tool, version, decision in items)


def test_the_last_decision_counts():
    book = ledger(("read", 1, "approved"), ("read", 2, "approved"), ("read", 1, "denied"), ("write", 3, "denied"))
    assert book.decision("read", 1).decision == "denied" and book.approvals("read") == {2: 1} and book.approvals("write") == {}
    assert book.tools() == ["read", "write"] and book.newest_approved() == 2 and ledger().newest_approved() is None


def test_denying_the_whole_server_covers_every_tool_until_it_is_approved():
    denied = [("read", 1, "approved"), ("write", 2, "approved"), (WHOLE_SERVER, 1, "denied")]
    assert ledger(*denied).decision("read", 1).tool == WHOLE_SERVER and ledger(*denied).newest_approved() == 2
    later = ledger(*denied, ("read", 1, "approved"))
    assert later.approvals("read") == {} and later.decision("new", 1).decision == "denied"
    again = ledger(*denied, (WHOLE_SERVER, 1, "approved"))
    assert again.approvals("read") == {1: 0} and again.decision("new", 1) is None


# ---------------------------------------------------------------- credentials in hostile text

@pytest.mark.parametrize("unit", ["sk-", "sk-ab-", "sk_", "eyJaaaaaaaaaa-", "eyJaaaaaaaaaa.", "://a:", "://a:b", "-----BEGIN PRIVATE KEY", "-----BEGIN A ", "xoxb-", "pypi-", "ghp_", "a:b@", "\\"])
def test_redaction_takes_linear_time(unit):
    """Found in review: many short parts after "sk-" took quadratic time, one second for only 24,000 characters."""
    started = time.perf_counter()
    without_secrets(unit * (300_000 // len(unit)))
    assert time.perf_counter() - started < 2


def test_only_credentials_are_replaced():
    assert without_secrets("sk-learn-compatible-estimators-for-everyone") == "sk-learn-compatible-estimators-for-everyone"
    for secret in ("sk-ant-api03-" + "aB3" * 12, "sk_live_" + "a1B2" * 6, "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3.c2lnbmF0dXJlLXBhcnQ", "AKIA" + "A1" * 8):
        assert without_secrets(f"key '{secret}' end").startswith("key 'secret-removed-") and without_secrets(f"key '{secret}' end").endswith("' end")


# ---------------------------------------------------------------- the file on disk

def test_everything_survives_closing(tmp_path):
    path = tmp_path / "state.sqlite3"
    with Store(path) as store:
        store.add_version(*scan(), "/srv/v1")
        store.add_decisions("demo", 1, ["read"], "approved")
        store.save_comparison("demo", 1, comparison(a=1))
        store.open_request("demo", 1, "write", "BLOCK", ["why"])
    assert os.listdir(tmp_path) == ["state.sqlite3"]            # the write-ahead log was folded in and removed
    again = Store(path)
    assert again.version("demo", 1).source_path == "/srv/v1" and again.requests()[0].reasons == ["why"] and again.comparison("demo", 1, {"a": 1})
    again.close()
    assert again.decisions("demo")[0].tool == "read"            # a closed store opens itself again
    again.close()


def test_a_second_store_sees_changes_at_once(tmp_path):
    with Store(tmp_path / "s.sqlite3") as one, Store(tmp_path / "s.sqlite3") as two:
        one.add_version(*scan())
        before = two.state_mark("demo")
        one.add_decisions("demo", 1, ["read"], "denied")
        assert two.decisions("demo")[0].decision == "denied" and two.state_mark("demo") != before


def test_connections_are_closed(tmp_path):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        gc.collect()
        others = [str(item.message) for item in caught]         # left by earlier tests
        caught.clear()
        for number in range(3):
            Store(tmp_path / f"{number}.sqlite3").add_version(*scan())      # never closed by the caller
        gc.collect()
    assert [str(item.message) for item in caught if item.category is ResourceWarning] == [], others
    assert sorted(os.listdir(tmp_path)) == ["0.sqlite3", "1.sqlite3", "2.sqlite3"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_only_the_owner_can_read_the_file(tmp_path):
    def mode(path):
        return stat.S_IMODE(os.stat(path).st_mode)
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    before = os.umask(0)            # the widest default a user could have
    try:
        with Store(tmp_path / "a" / "b" / "s.sqlite3") as store:
            store.add_version(*scan())
            assert mode(tmp_path / "a" / "b") == 0o700
            assert {name: mode(tmp_path / "a" / "b" / name) for name in os.listdir(tmp_path / "a" / "b")} == dict.fromkeys(("s.sqlite3", "s.sqlite3-wal", "s.sqlite3-shm"), 0o600)
        old = review1_file(shared / "old.sqlite3", scans=[scan("same")])
        assert mode(old) & 0o077
        Store(old).close()
        assert mode(old) == 0o600 and mode(shared) == 0o755     # a folder that was there before is not ours to change
    finally:
        os.umask(before)


@pytest.mark.skipif(os.name != "posix", reason="POSIX links")
def test_a_link_or_a_foreign_file_is_refused(tmp_path, monkeypatch):
    real, link, nowhere = tmp_path / "real.sqlite3", tmp_path / "link.sqlite3", tmp_path / "nowhere.sqlite3"
    Store(real).close()
    link.symlink_to(real)
    nowhere.symlink_to(tmp_path / "missing.sqlite3")
    for path in (link, nowhere):
        with pytest.raises(StoreError, match="symbolic link"):
            Store(path)
    assert not (tmp_path / "missing.sqlite3").exists()
    with pytest.raises(StoreError, match="is not a file"):
        Store(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(real).st_uid + 1)
    with pytest.raises(StoreError, match="another user"):
        Store(real)


def test_a_failed_write_leaves_nothing_behind(tmp_path):
    with Store(tmp_path / "s.sqlite3") as store:
        store.add_version(*scan())
        with pytest.raises(StoreError):
            store.add_decisions("demo", 1, ["read", None], "approved")      # the second row is refused
        with pytest.raises(StoreError):
            store.add_decisions("demo", 1, ["read"], "maybe")
        assert store.decisions("demo") == []
        store.add_decisions("demo", 1, ["read"], "approved")                # and the store still works


def test_a_busy_or_unusable_file_gives_a_clear_error(tmp_path):
    path = tmp_path / "s.sqlite3"
    with Store(path, timeout=0.05) as store:
        store.add_version(*scan())
        other = sqlite3.connect(path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(StoreError, match="kept it busy for too long"):
            store.add_decisions("demo", 1, ["read"], "approved")
        assert store.version("demo", 1)                                     # reading goes on
        other.execute("ROLLBACK")
        other.close()
        store.add_decisions("demo", 1, ["read"], "approved")
    (tmp_path / "text").write_text("this is not a database, but it is long enough to look like a header" * 20)
    with pytest.raises(StoreError, match="Is this a Plumbline database"):
        Store(tmp_path / "text")
    with pytest.raises(StoreError, match="Cannot open"):
        Store(tmp_path / "text" / "below-a-file.sqlite3")
    assert issubclass(StoreError, PlumblineError)


def test_a_file_from_a_newer_version_is_left_alone(tmp_path):
    path = tmp_path / "s.sqlite3"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(StoreError, match="newer Plumbline"):
        Store(path)


# ---------------------------------------------------------------- a database written by the Review 1 code

def review1_file(path, scans=(), pins=(), events=()):
    """The layout and the statements of the Review 1 store, commit 5bee668."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS scan_reports(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS profiles(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS pins(server_id TEXT PRIMARY KEY, payload TEXT NOT NULL, manifest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, server_id TEXT NOT NULL, payload TEXT NOT NULL);
    """)
    for report, profile, _ in scans:
        old = profile.model_dump(include={"server_id", "source_hash", "tools", "analysis_scope"}) | {"schema_version": "1.0", "analysis_version": "python-static-v1"}
        for tool in old["tools"]:
            for added in ("paths", "checks", "reachable", "constants", "texts", "followed", "not_followed", "shared_entry"):
                del tool[added]
        db.execute("INSERT OR REPLACE INTO scan_reports VALUES (?,?)", (report.server_id, json.dumps(report.model_dump() | {"schema_version": "1.0"})))
        db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?)", (report.server_id, json.dumps(old)))
    for server, snapshot, tools in pins:
        pin = {"schema_version": "1.0", "server_id": server, "manifest_hash": manifest_hash(tools), "profile_ref": f"profiles/{server}.json", "launcher": {"command": "python", "args": []},
               "approved_at": "2026-12-20T08:00:00+00:00", "source_snapshot": snapshot}
        db.execute("INSERT OR REPLACE INTO pins VALUES (?,?,?)", (server, json.dumps(pin), json.dumps(tools)))
    for event in events:
        db.execute("INSERT INTO audit_events(ts,server_id,payload) VALUES (?,?,?)", (event["ts"], event["server_id"], json.dumps(event)))
    db.commit()
    db.close()
    return path


def old_event(number, **values):
    return {"schema_version": "1.0", "ts": f"2026-12-20T09:00:0{number}+00:00", "server_id": "same", "method": "tools/call", "tool": "read", "decision": "ALLOW", "auto_allowed": True,
            "reasons": ["PIN_MATCH"], "latency_ms": 0.1, "args_summary": {}, **values}


def test_a_review1_file_is_taken_over_completely(tmp_path):
    path = review1_file(
        tmp_path / "state.sqlite3",
        scans=[scan("same", "sha256:old"), scan("rescanned", "sha256:newer", text="Changed text"), scan("nosource", "sha256:n"), scan("scanned", "sha256:s", verdict="BLOCK")],
        pins=[("same", "sha256:old", manifest("read", "write")), ("rescanned", "sha256:older", manifest("read", "write")), ("nosource", None, manifest("read", "write")), ("pinonly", None, manifest("read"))],
        events=[old_event(number, decision=decision) for number, decision in enumerate(("ALLOW", "BLOCK"))])
    store = Store(path)
    assert store.servers() == ["nosource", "pinonly", "rescanned", "same", "scanned"]
    # Pin and scan of the same code: one approved version that has everything.
    assert [version.source_hash for version in store.versions("same")] == ["sha256:old"] and store.profile("same", 1).analysis_version == "python-static-v1"
    assert store.manifest("same", 1) == manifest("read", "write") and store.get_pin("same")[0].source_snapshot == "sha256:old"
    assert [(item.tool, item.decision, item.decided_at) for item in store.decisions("same")] == [(tool, "approved", "2026-12-20T08:00:00+00:00") for tool in ("read", "write", WHOLE_SERVER)]
    # A scan after the pin overwrote the pinned profile. The approval stays with the pinned code and does not move to the new one.
    assert [version.source_hash for version in store.versions("rescanned")] == ["sha256:older", "sha256:newer"]
    assert store.profile("rescanned", 1) is None and store.decisions("rescanned", 2) == [] and store.latest_version("rescanned").version_id == 2
    # Pins without a source belong to the scan that fits them, or stand alone.
    assert store.decisions("nosource", 1) and len(store.versions("nosource")) == 1 and store.versions("pinonly")[0].source_hash.startswith("unknown:")
    assert store.version("scanned", 1).verdict == "BLOCK" and store.decisions("scanned") == [] and store.get_pin("scanned") is None
    assert [event["decision"] for event in store.list_events()] == ["BLOCK", "ALLOW"] and store.sessions() == []
    store.close()
    again = Store(path)                                         # taken over once, not at every start
    assert again.count_events() == 2 and len(again.decisions("same")) == 3
    again.close()
    db = sqlite3.connect(path)                                  # and the old records are still there
    assert db.execute("SELECT COUNT(*) FROM pins").fetchone() == (4,) and db.execute("SELECT COUNT(*) FROM audit_events").fetchone() == (2,)
    names = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    assert {name for name in names if not name.startswith("plumbline_")} == {"scan_reports", "profiles", "pins", "audit_events"}
    db.close()


def test_a_broken_review1_record_is_skipped_but_not_lost(tmp_path):
    path = review1_file(tmp_path / "s.sqlite3", scans=[scan("good"), scan("bad")], pins=[("bad", None, manifest("read"))])
    db = sqlite3.connect(path)
    db.execute("UPDATE profiles SET payload = '{broken' WHERE server_id = 'bad'")
    db.execute("UPDATE pins SET payload = '{broken' WHERE server_id = 'bad'")
    db.execute("INSERT INTO audit_events(ts,server_id,payload) VALUES ('2026', 'bad', '[]')")
    db.commit()
    db.close()
    with Store(path) as store:
        assert store.servers() == ["good"] and store.count_events() == 1
    db = sqlite3.connect(path)
    assert db.execute("SELECT payload FROM pins").fetchone() == ("{broken",)
    db.close()


def test_a_failed_upgrade_changes_nothing(tmp_path, monkeypatch):
    path = review1_file(tmp_path / "s.sqlite3", scans=[scan("good")], pins=[("good", "sha256:1", manifest("read", "write"))])
    monkeypatch.setattr("plumbline.store.schema._import_server", lambda *_: (_ for _ in ()).throw(RuntimeError("power cut")))
    with pytest.raises(RuntimeError):
        Store(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (0,) and db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'plumbline%'").fetchone() == (0,)
    db.close()
    monkeypatch.undo()
    with Store(path) as store:
        assert store.get_pin("good")[1] == manifest("read", "write")


def test_a_file_with_the_first_layout_is_upgraded(tmp_path, monkeypatch):
    path = tmp_path / "s.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "LAYOUT", 1)
        patch.setattr(schema, "_STEPS", schema._STEPS[:1])
        db = sqlite3.connect(path, isolation_level=None)
        schema.migrate(db)
    db.execute("INSERT INTO plumbline_versions(server_id, version_id, source_hash, manifest_hash, created_at) VALUES ('demo', 1, 'sha256:1', '', '2026')")
    for tool, stopped in (("read", 1), ("write", 0)):
        db.execute("INSERT INTO plumbline_requests(server_id, version_id, tool, grade, reasons, was_stopped, created_at) VALUES ('demo', 1, ?, 'REVIEW', '[]', ?, '2026')", (tool, stopped))
    db.close()
    with Store(path) as store:
        assert [(item.tool, item.kind, item.subject, item.status) for item in store.requests()] == [("read", "tool", "", "pending"), ("write", "call", "", "pending")]
        store.open_request("demo", 1, "read", "REVIEW", [], kind="call", subject="c1")
        assert len(store.requests()) == 3
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (schema.LAYOUT,)
    db.close()


# ---------------------------------------------------------------- several processes

def in_processes(work, *arguments):
    """Run work(number, barrier, queue, *arguments) in separate processes that start at the same moment."""
    context = multiprocessing.get_context("spawn")
    barrier, queue = context.Barrier(len(arguments)), context.Queue()
    processes = [context.Process(target=work, args=(number, barrier, queue, *given)) for number, given in enumerate(arguments)]
    for process in processes:
        process.start()
    answers = [queue.get(timeout=60) for _ in processes]
    for process in processes:
        process.join(timeout=60)
    assert [process.exitcode for process in processes] == [0] * len(processes)
    return answers


def decide_requests(number, barrier, queue, path, decision, requests):
    won = []
    with Store(path) as store:
        barrier.wait(30)
        for request_id, tool in requests:
            try:
                store.add_decisions("demo", 1, [tool], decision, by=f"process-{number}", request_id=request_id)
                won.append(request_id)
            except AlreadyDecided:
                pass
            store.add_decisions("demo", 1, ["shared"], decision, by=f"process-{number}")
            store.add_event(AuditEvent(server_id="demo", method="tools/call", decision="ALLOW"))
    queue.put((decision, won))


def test_two_processes_decide_on_the_same_requests(tmp_path):
    path, tools = tmp_path / "s.sqlite3", [f"tool-{number}" for number in range(60)]
    with Store(path) as store:
        store.add_version(*scan(names=("shared", *tools)))
        requests = [(store.open_request("demo", 1, tool, "REVIEW", []).request_id, tool) for tool in tools]
        (first, won), (second, also) = in_processes(decide_requests, (path, "approved", requests), (path, "denied", requests))
        # Each request has exactly one winner, and the stored outcome and decision are the winner's.
        assert not set(won) & set(also) and {*won, *also} == {number for number, _ in requests}
        winner = dict.fromkeys(won, first) | dict.fromkeys(also, second)
        by_tool = {item.tool: item.decision for item in store.decisions("demo") if item.tool != "shared"}
        assert len([item for item in store.decisions("demo") if item.tool != "shared"]) == 60
        for request_id, tool in requests:
            assert store.request(request_id).status == winner[request_id] == by_tool[tool]
        # Decisions without a request are all kept, and the last one counts.
        shared = [item for item in store.decisions("demo") if item.tool == "shared"]
        assert len(shared) == 120 and store.ledger("demo").decision("shared", 1) == shared[-1] and store.count_events() == 120


def test_a_question_that_arrives_during_a_decision_is_never_answered_unseen(tmp_path):
    """Two connections: one opens questions while the other decides with what it saw. Either the question came first and stops the decision, or it stays open."""
    path = tmp_path / "s.sqlite3"
    with Store(path) as person, Store(path) as proxy:
        person.add_version(*scan())
        for round in range(60):
            seen = {item.request_id for item in person.requests("demo")}
            start = threading.Barrier(2)
            def ask():
                start.wait()
                return proxy.open_request("demo", 1, "read", "REVIEW", [], kind="definition", subject=f"d{round}").request_id
            with ThreadPoolExecutor(1) as pool:
                asked = pool.submit(ask)
                start.wait()
                before = len(person.decisions("demo"))
                try:
                    person.add_decisions("demo", 1, ["read"], "denied", seen=seen)
                    recorded = True
                except QuestionArrived as error:
                    recorded = False
                    assert error.request_ids == [asked.result()]
                question = asked.result()
            assert len(person.decisions("demo")) == before + recorded and proxy.request(question).status == "pending"
            proxy.close_request(question, "expired")


def use_answers(number, barrier, queue, path, subjects):
    with Store(path) as store:
        barrier.wait(30)
        queue.put([found.request_id for subject in subjects if (found := store.use_answer("demo", 1, "read", subject))])


def test_two_processes_never_use_the_same_answer(tmp_path):
    path, subjects = tmp_path / "s.sqlite3", [f"c{number}" for number in range(80)]
    with Store(path) as store:
        store.add_version(*scan())
        for subject in subjects:
            store.close_request(store.open_request("demo", 1, "read", "REVIEW", [], kind="call", subject=subject).request_id, "approved")
    one, two = in_processes(use_answers, (path, subjects), (path, subjects))
    assert not set(one) & set(two) and len(one) + len(two) == 80


def open_and_register(number, barrier, queue, path):
    barrier.wait(30)
    with Store(path) as store:
        numbers = [store.add_version(*scan("demo", f"sha256:{source}")).version_id for source in range(15)]
        queue.put((numbers, len(store.decisions("same")), store.count_events()))


@pytest.mark.parametrize("old_file", [False, True])
def test_processes_opening_the_same_file_at_once(tmp_path, old_file):
    path = tmp_path / "s.sqlite3"
    if old_file:
        review1_file(path, scans=[scan("same")], pins=[("same", "sha256:1", manifest("read", "write"))], events=[old_event(1)])
    answers = in_processes(open_and_register, (path,), (path,), (path,))
    assert len({tuple(numbers) for numbers, _, _ in answers}) == 1 and sorted(answers[0][0]) == list(range(1, 16))
    assert {answer[1:] for answer in answers} == {(3, 1) if old_file else (0, 0)}
    with Store(path) as store:
        assert [version.version_id for version in store.versions("demo")] == list(range(1, 16))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_forked_child_does_not_touch_its_parents_connection(tmp_path):
    with Store(tmp_path / "s.sqlite3") as store:
        store.add_version(*scan())
        inherited = store._connection
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)     # threads of other tests may still be alive
            child = os.fork()
        if child == 0:
            code = 1
            try:
                store.add_decisions("demo", 1, ["read"], "approved", by="child")
                code = 0 if store._connection is not inherited else 2
            finally:
                os._exit(code)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
        store.add_decisions("demo", 1, ["write"], "approved", by="parent")
        assert [item.decided_by for item in store.decisions("demo")] == ["child", "parent"] and store._connection is inherited


def test_waiting_for_a_lock_does_not_lose_a_write(tmp_path):
    path = tmp_path / "s.sqlite3"
    with Store(path) as store:
        store.add_version(*scan())
        other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.2, other.execute, ("ROLLBACK",))
        release.start()
        store.add_decisions("demo", 1, ["read"], "approved")
        release.join()
        other.close()
        assert len(store.decisions("demo")) == 1
