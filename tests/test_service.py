"""What may run in which version. A scripted scanner and a comparison with obvious rules keep the approval logic in view."""
import json
from pathlib import Path

import pytest

from plumbline.common.hashing import manifest_hash, text_hash
from plumbline.common.protocols import Service
from plumbline.common.schemas import (
    ArgumentLimit, CapabilityProfile, Declared, Finding, KeptLimit, Launcher, PinRecord, Reason, ScanReport, ToolDiff, ToolProfile, UpdateDiffReport,
)
from plumbline.service import (
    WHOLE_SERVER, AlreadyDecided, BlockedByScan, InvalidInput, NothingApproved, NotShownCompletely, PlumblineError, PlumblineService,
    QuestionArrived, ScanFailed,
    UnknownRequest, UnknownTool, UnknownVersion,
)
from plumbline.store.db import Store
from plumbline.store.memory import MemoryStore

NOTES = ArgumentLimit(kind="folder", folder="notes")


class Sources(dict):
    """Scripted servers: name -> tools with their checks and a size limit. Used in place of the scanner."""

    def add(self, source, startup="same", verdict="ALLOW", analysis="v2", hints=None, **tools):
        self[source] = {"startup": startup, "verdict": verdict, "analysis": analysis, "hints": hints or {}, "tools": tools}

    def scan(self, source, server_id=None):
        found = self[Path(source).name]
        manifest = [{"name": name, "description": f"Does {name}"} for name in found["tools"]]
        tools = [ToolProfile(name=name, text_score=0, checks=sorted(checks), reachable={f"server.{name}": text_hash(str(checks))}, declared=Declared(description_hash=text_hash(f"Does {name}"), annotations=found["hints"]),
                             annotation_check={"readOnlyHint": "verified"}) for name, checks in found["tools"].items()]
        server_id = server_id or "demo"
        reasons = [Reason(code="TOOL_TEXT_INSTRUCTION", tool=next(iter(found["tools"])), evidence="x")] if found["verdict"] == "BLOCK" else []
        return (ScanReport(server_id=server_id, verdict=found["verdict"], score=0, reasons=reasons, profile_ref="p"),
                CapabilityProfile(server_id=server_id, source_hash=text_hash(json.dumps(found, sort_keys=True)), tools=tools, startup_digest=found["startup"], analysis_version=found["analysis"]), manifest)


def limit(checks):
    return next((int(check.partition("=")[2]) for check in checks if check.startswith("limit=")), 0)


def compare(baselines, server_baseline, update, manifest, *, to_version=None, text_scorer=None):
    """A lost check blocks. A limit may grow to twice the approved one. Changed start-up code is for review."""
    tools = []
    for tool in update.tools:
        old = baselines[tool.name].profile.tool(tool.name) if tool.name in baselines else None
        findings, kept, version = [], [], baselines[tool.name].version_id if old else None
        if old is None:
            findings.append(Finding(code="TOOL_ADDED", grade="REVIEW", detail="New tool."))
        else:
            words = [{check for check in checks if "=" not in check} for checks in (old.checks, tool.checks)]
            for check in sorted(words[0] - words[1]):
                findings.append(Finding(code="CHECK_REMOVED", grade="BLOCK", argument="name", detail=f"{check} is gone."))
                kept.append(KeptLimit(argument="name", limit=NOTES))
            findings += [Finding(code="CHECK_ADDED", grade="COSMETIC", detail=f"{check} is new.") for check in sorted(words[1] - words[0])]
            if limit(tool.checks) > 2 * limit(old.checks):
                findings.append(Finding(code="CHECK_CHANGED", grade="BLOCK", detail=f"From {limit(old.checks)} to {limit(tool.checks)}."))
        if text_scorer:
            findings.append(Finding(code="NEW_TEXT", grade="REVIEW", detail="Reads like an instruction."))
        grade = "BLOCK" if any(finding.grade == "BLOCK" for finding in findings) else "REVIEW" if any(finding.grade == "REVIEW" for finding in findings) else "COSMETIC"
        tools.append(ToolDiff(tool=tool.name, grade=grade, findings=findings, baseline_version=version, kept_limits=kept))
    gone = [ToolDiff(tool=name, grade="COSMETIC", findings=[Finding(code="TOOL_REMOVED", grade="COSMETIC")], baseline_version=base.version_id) for name, base in baselines.items() if not update.tool(name)]
    server = [Finding(code="STARTUP_CHANGED", grade="REVIEW", detail=f"{server_baseline.profile.startup_digest} -> {update.startup_digest}")] if server_baseline.profile.startup_digest != update.startup_digest else []
    return UpdateDiffReport(old_hash=server_baseline.profile.source_hash, new_hash=update.source_hash, grade="REVIEW" if server else "COSMETIC", server_id=update.server_id,
                            from_version=server_baseline.version_id, to_version=to_version, tools=tools + gone, server_findings=server)


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    store = MemoryStore() if request.param == "memory" else Store(tmp_path / "state.sqlite3")
    yield store
    store.close()


@pytest.fixture
def sources():
    return Sources()


@pytest.fixture
def service(store, sources):
    return PlumblineService(store, scan=sources.scan, compare=compare)


def statuses(service, version):
    return {name: state.status for name, state in service.states("demo", version).items()}


def approved_first(service, sources, **options):
    """Version 1 with three tools, approved as a whole."""
    sources.add("v1", read=["folder", "limit=10"], write=["folder"], echo=[], **options)
    service.register("v1", "demo")
    return service.approve_version("demo", 1, by="asha", reason="first look")


# ---------------------------------------------------------------- versions and the first approval

def test_nothing_runs_before_a_person_approves(service, sources):
    assert isinstance(service, Service)
    sources.add("v1", read=["folder"], echo=[])
    record, report, profile = service.register("v1")
    assert (record.version_id, record.server_id, report.verdict, len(profile.tools)) == (1, "demo", "ALLOW", 2) and Path(record.source_path).name == "v1"
    states = service.states("demo", 1)
    assert statuses(service, 1) == {"read": "stopped", "echo": "stopped"} and not states["read"].may_run
    assert (states["read"].grade, states["read"].reasons, states["read"].approved_version) == ("REVIEW", ["TOOL_ADDED: New tool."], None)
    assert service.version("demo") is None and service.diff("demo", 1) is None and service.server_state("demo", 1).status == "stopped"
    with pytest.raises(NothingApproved, match="Approve a version first"):
        service.assess("demo", "v1")
    assert [state.status for state in service.approve_version("demo", 1)] == ["approved", "approved"]
    assert service.version("demo").version_id == 1 and service.states("demo", 1)["read"].grade is None and service.server_state("demo", 1).status == "approved"


def test_first_look_explains_a_version_without_comparing_it(service, sources):
    sources.add("v1", read=["folder"], echo=[])
    service.register("v1", "demo")
    report = service.first_look("demo", 1)
    assert [(diff.tool, diff.findings[0].code) for diff in report.tools] == [("read", "TOOL_ADDED"), ("echo", "TOOL_ADDED")] and report.server_findings == [] and report.to_version == 1
    assert service.diff("demo", 1) is None and service.store.comparison("demo", 1) is None
    service.approve_version("demo", 1)
    assert service.first_look("demo", 1).tools == report.tools
    with pytest.raises(UnknownVersion):
        service.first_look("demo", 2)
    service.store.save_pin(PinRecord(server_id="old", manifest_hash="x", profile_ref="p", launcher=Launcher(command="x")), [])
    assert service.first_look("old", 1) is None


def test_the_same_source_is_the_same_version_and_comparison(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=10"], write=[], echo=[])
    first = service.assess("demo", "v2")
    sources["copy"] = sources["v2"]
    assert service.assess("demo", "copy") == first == service.diff("demo", 2) and first.created_at == service.diff("demo", 2).created_at
    assert len(service.store.versions("demo")) == 2 and service.version_for_source("demo", first.new_hash).version_id == 2
    # Deciding does not change what the person saw.
    service.decide("demo", 2, "write", "approved")
    assert service.assess("demo", "v2") == first and statuses(service, 2)["write"] == "approved"


def test_an_unusable_source_stores_nothing(service, sources, monkeypatch):
    with pytest.raises(ScanFailed, match="Could not scan missing"):
        service.register("missing", "demo")
    sources.add("star", **{"*": []})
    with pytest.raises(ScanFailed, match="cannot tell the two apart"):
        service.register("star", "demo")
    monkeypatch.setattr(service, "_scan", lambda *_: (_ for _ in ()).throw(RecursionError()))
    with pytest.raises(ScanFailed, match="RecursionError"):
        service.register("deep", "demo")
    assert service.store.servers() == []


# ---------------------------------------------------------------- the baseline is what a person approved last

def test_small_steps_are_compared_with_the_approved_version(service, sources):
    approved_first(service, sources)
    for version, size in ((2, 15), (3, 20), (4, 25)):
        sources.add(f"v{version}", read=["folder", f"limit={size}"], write=["folder"], echo=[])
        service.assess("demo", f"v{version}")
    # Each step alone is less than double, and 25 is compared with the approved 10, not with 20.
    assert [service.states("demo", version)["read"].status for version in (2, 3, 4)] == ["carried", "carried", "stopped"]
    state = service.states("demo", 4)["read"]
    assert (state.grade, state.approved_version, state.reasons) == ("BLOCK", 1, ["CHECK_CHANGED: From 10 to 25."])
    assert statuses(service, 4)["write"] == "carried" and service.version("demo").version_id == 1


def test_approving_a_later_version_moves_the_baseline_of_that_tool_only(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=15"], write=["folder"], echo=[])
    sources.add("v3", read=["folder", "limit=25"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.assess("demo", "v3")
    assert statuses(service, 3)["read"] == "stopped"
    service.decide("demo", 2, "read", "approved")
    assert service.states("demo", 3)["read"].approved_version == 2 and statuses(service, 3)["read"] == "carried"
    assert service.states("demo", 3)["write"].approved_version == 1 and service.diff("demo", 3).tool("read").baseline_version == 2


def test_taking_back_an_approval_takes_back_what_was_carried_over_from_it(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=15"], write=["folder"], echo=[])
    sources.add("v3", read=["folder", "limit=25"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.decide("demo", 2, "read", "approved")
    service.assess("demo", "v3")
    assert statuses(service, 3)["read"] == "carried"
    service.decide("demo", 2, "read", "denied")
    assert statuses(service, 3)["read"] == "stopped" and service.states("demo", 3)["read"].approved_version == 1
    service.decide("demo", 1, "read", "denied")
    state = service.states("demo", 3)["read"]
    assert (state.status, state.approved_version) == ("stopped", None)


def test_going_back_to_an_earlier_version(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=12"], write=["folder"], echo=[])
    sources.add("v3", read=["folder", "limit=12", "symlink"], write=["folder"], echo=[])
    sources.add("v4", read=["folder", "limit=13"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.assess("demo", "v3")
    service.approve_version("demo", 3)
    # Approved in version 1, carried over to version 2: both still work without a question.
    assert set(statuses(service, 1).values()) == {"approved"} and set(statuses(service, 2).values()) == {"carried"}
    assert service.assess("demo", "v1").to_version == 1 and service.assess("demo", "v1").grade == "COSMETIC" and not service.assess("demo", "v2").asks_about()
    # A new version gets no such benefit: version 3 raised the bar.
    service.assess("demo", "v4")
    assert service.states("demo", 4)["read"].reasons == ["CHECK_REMOVED: symlink is gone."]
    # And the benefit ends with the approval it came from.
    service.decide("demo", 1, "read", "denied")
    assert statuses(service, 2)["read"] == "stopped"


def test_approving_a_stricter_version_raises_the_bar_for_later_ones(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=10", "symlink"], write=["folder"], echo=[])
    sources.add("v3", read=["folder", "limit=11"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.assess("demo", "v3")
    assert statuses(service, 3)["read"] == "carried"        # compared with version 1, which has no symlink check
    service.decide("demo", 2, "read", "approved")
    state = service.states("demo", 3)["read"]
    assert (state.status, state.approved_version, state.reasons) == ("stopped", 2, ["CHECK_REMOVED: symlink is gone."])


# ---------------------------------------------------------------- grades and denials

def test_each_tool_gets_its_own_state(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["limit=10"], write=["folder", "owner"], new=[])
    report = service.assess("demo", "v2")
    states = service.states("demo", 2)
    assert statuses(service, 2) == {"read": "stopped", "write": "carried", "new": "stopped"}       # echo was removed: absent
    assert states["read"].grade == "BLOCK" and states["read"].kept_limits == [KeptLimit(argument="name", limit=NOTES)] and states["read"].approved_version == 1
    assert (states["write"].grade, states["write"].reasons, states["write"].approved_version) == ("COSMETIC", ["CHECK_ADDED: owner is new."], 1)
    assert states["new"].approved_version is None and report.tool("echo").findings[0].code == "TOOL_REMOVED" and report.grade == "BLOCK"
    assert service.state("demo", 2, "echo") is None and service.state("demo", 2, "read") == states["read"]


def test_a_denial_holds_for_its_version(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["limit=10"], write=["folder"], echo=[])
    sources.add("v3", read=["limit=11"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    state = service.decide("demo", 2, "read", "denied", by="ben", reason="needs the folder check")
    assert (state.status, state.grade, state.approved_version) == ("denied", "BLOCK", 1) and "ben" in state.reasons[0] and "folder check" in state.reasons[0]
    service.assess("demo", "v2")
    assert statuses(service, 2)["read"] == "denied"
    service.assess("demo", "v3")
    assert statuses(service, 3)["read"] == "stopped"        # another version is another question
    # "Everything" does not include what was denied. Naming it does.
    assert {state.tool: state.status for state in service.approve_version("demo", 2)} == {"read": "denied", "write": "approved", "echo": "approved"}
    assert [state.status for state in service.approve_version("demo", 2, ["read"])] == ["approved"]


def test_a_blocked_scan_needs_the_tools_by_name(service, sources):
    sources.add("v1", verdict="BLOCK", read=["folder"], echo=[])
    service.register("v1", "demo")
    with pytest.raises(BlockedByScan, match="findings about read"):
        service.approve_version("demo", 1)
    assert service.store.decisions("demo") == []
    service.approve_version("demo", 1, ["echo"], reason="harmless")
    service.decide("demo", 1, "read", "approved")
    assert [(item.tool, item.reason) for item in service.store.decisions("demo")] == [
        ("echo", "Named although the scan verdict is BLOCK. harmless"), ("read", "Named although the scan verdict is BLOCK.")]
    assert service.server_state("demo", 1).status == "carried"      # not approved by itself, but accepted with both tools


# ---------------------------------------------------------------- start-up code and dependencies

def test_changed_startup_code_stops_everything_until_it_is_approved(service, sources):
    approved_first(service, sources)
    sources.add("v2", startup="other", read=["limit=10"], write=["folder"], echo=[])
    report = service.assess("demo", "v2")
    assert report.asks_about() == ["read"] and [finding.code for finding in report.server_findings] == ["STARTUP_CHANGED"]
    states = service.states("demo", 2)
    assert set(statuses(service, 2).values()) == {"stopped"} and states["write"].grade == "REVIEW" and states["write"].reasons == ["STARTUP_CHANGED: same -> other"]
    assert states["read"].grade == "BLOCK" and len(states["read"].reasons) == 2 and states["read"].kept_limits == []      # a kept folder says nothing about start-up code
    waiting = service.server_state("demo", 2)
    assert (waiting.status, waiting.grade, waiting.approved_version) == ("stopped", "REVIEW", 1)
    assert service.decide("demo", 2, WHOLE_SERVER, "approved").status == "approved"
    assert statuses(service, 2) == {"read": "stopped", "write": "carried", "echo": "carried"}
    assert service.states("demo", 2)["read"].kept_limits and service.diff("demo", 2) == report      # still the comparison the person saw
    # The next version has the same start-up code, so there is nothing new to ask.
    sources.add("v3", startup="other", read=["folder", "limit=10"], write=["folder"], echo=[])
    assert service.assess("demo", "v3").server_findings == [] and set(statuses(service, 3).values()) == {"carried"}


def test_approving_a_tool_covers_the_startup_code_for_that_tool_only(service, sources):
    approved_first(service, sources)
    for version in (2, 3):
        sources.add(f"v{version}", startup="other", read=["folder", f"limit={10 + version}"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.decide("demo", 2, "write", "approved")
    assert statuses(service, 2) == {"read": "stopped", "write": "approved", "echo": "stopped"}
    service.assess("demo", "v3")
    assert statuses(service, 3) == {"read": "stopped", "write": "carried", "echo": "stopped"}
    assert [finding.code for finding in service.diff("demo", 3).server_findings] == ["STARTUP_CHANGED"] and service.server_state("demo", 3).status == "stopped"


def test_without_a_decision_about_the_server_each_tool_keeps_its_own_startup_baseline(service, sources):
    sources.add("v1", startup="one", a=[], b=[])
    sources.add("v2", startup="two", a=[], b=[])
    sources.add("v3", startup="two", a=["x"], b=[])
    service.register("v1", "demo")
    service.approve_version("demo", 1, ["a"])
    service.assess("demo", "v2")
    service.decide("demo", 2, "b", "approved")
    service.assess("demo", "v3")
    # Start-up code "two" was accepted together with b. That must not release a.
    assert statuses(service, 3) == {"a": "stopped", "b": "carried"} and service.states("demo", 3)["a"].reasons == ["STARTUP_CHANGED: one -> two"]


def test_only_the_server_is_approved_and_no_tool(service, sources):
    sources.add("v1", startup="one", a=[])
    sources.add("v2", startup="two", a=[])
    service.register("v1", "demo")
    service.decide("demo", 1, WHOLE_SERVER, "approved")
    assert service.assess("demo", "v1").server_findings == [] and service.server_state("demo", 1).status == "approved"
    report = service.assess("demo", "v2")
    assert [finding.code for finding in report.server_findings] == ["STARTUP_CHANGED"] and (report.from_version, report.to_version) == (1, 2)
    assert service.server_state("demo", 2).status == "stopped" and service.server_state("demo", 2).approved_version == 1
    assert statuses(service, 2) == {"a": "stopped"} and service.states("demo", 2)["a"].reasons == ["TOOL_ADDED: New tool."] and service.states("demo", 2)["a"].approved_version is None
    service.decide("demo", 2, "a", "approved")
    assert service.diff("demo", 2) == report


def test_denying_the_whole_server(service, sources):
    approved_first(service, sources)
    sources.add("v2", startup="other", read=["folder", "limit=10"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    service.decide("demo", 2, "echo", "approved")
    service.decide("demo", 2, WHOLE_SERVER, "denied", by="ben")
    assert set(statuses(service, 2).values()) == {"denied"} and service.server_state("demo", 2).status == "denied" and service.version("demo").version_id == 1
    before = service.store.decisions("demo")
    for approve in (lambda: service.approve_version("demo", 2), lambda: service.approve_version("demo", 2, ["echo"]), lambda: service.decide("demo", 2, "echo", "approved")):
        with pytest.raises(InvalidInput, match="denied as a whole by ben.* does not start"):
            approve()
    assert service.store.decisions("demo") == before
    service.decide("demo", 2, WHOLE_SERVER, "approved")
    assert statuses(service, 2) == {"read": "carried", "write": "carried", "echo": "approved"}      # as before the denial


# ---------------------------------------------------------------- missing or unlike evidence never carries an approval

def test_a_tool_whose_code_was_not_recorded_has_to_be_asked_about(service, sources, monkeypatch):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=10"], write=["folder"], echo=[], hints={"x": True})
    scan = service._scan
    def forgetful(source, server_id):
        report, profile, manifest = scan(source, server_id)
        profile.tools[2].reachable = {}
        return report, profile, manifest
    monkeypatch.setattr(service, "_scan", forgetful)
    report = service.assess("demo", "v2")
    assert statuses(service, 2) == {"read": "carried", "write": "carried", "echo": "stopped"}
    assert report.asks_about() == ["echo"] and report.grade == "REVIEW" and service.states("demo", 2)["echo"].reasons[0].startswith("NOT_FOLLOWED")


def test_a_pin_without_a_scan_is_a_baseline_that_cannot_be_compared(service, sources):
    sources.add("v2", read=["folder"], echo=[])
    tools = [{"name": "read", "description": "Does read"}]
    service.store.save_pin(PinRecord(server_id="demo", manifest_hash=manifest_hash(tools), profile_ref="p", launcher=Launcher(command="x"), source_snapshot="sha256:old"), tools)
    assert statuses(service, 1) == {"read": "approved"}
    report = service.assess("demo", "v2")
    states = service.states("demo", 2)
    assert statuses(service, 2) == {"read": "stopped", "echo": "stopped"} and states["read"].approved_version == 1
    assert states["read"].reasons[0].startswith("EVIDENCE_LOST: Version 1 was approved, but no scan of it is stored") and states["echo"].reasons[0] == "TOOL_ADDED: New tool."
    assert report.tool("read").baseline_version == 1
    service.decide("demo", 1, "read", "denied")
    assert statuses(service, 1) == {"read": "denied"}


def test_scans_by_the_same_analyser_are_compared_when_there_are_any(service, sources):
    seen = []
    service._compare = lambda baselines, server, update, manifest, **options: seen.append((server.profile.analysis_version, update.analysis_version)) or compare(baselines, server, update, manifest, **options)
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=11"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    def upgraded(name):
        report, profile, manifest = sources.scan(name, "demo")
        service.store.add_version(report, profile.model_copy(update={"analysis_version": "v3"}), manifest)
    upgraded("v2")
    seen.clear()
    assert set(statuses(service, 2).values()) == {"carried"} and seen == []         # the pair of old scans still answers
    upgraded("v1")
    assert set(statuses(service, 2).values()) == {"carried"} and seen == [("v3", "v3")]


def test_read_only_is_verified_only_for_a_tool_that_claims_it(service, sources):
    sources.add("v1", hints={"readOnlyHint": False}, read=[])
    sources.add("v2", hints={"readOnlyHint": True}, read=[])
    service.register("v1", "demo")
    service.register("v2", "demo")
    # The scanner reports "verified" for both: a tool that does not claim to be read-only cannot contradict it.
    assert [service.states("demo", version)["read"].verified_read_only for version in (1, 2)] == [False, True]


# ---------------------------------------------------------------- requests

def test_requests_are_opened_once_and_closed_by_the_decision(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["limit=10"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    request = service.request_approval("demo", 2, "read")
    assert service.request_approval("demo", 2, "read") == request and (request.grade, request.status) == ("BLOCK", "pending") and request.reasons == ["CHECK_REMOVED: folder is gone."]
    assert service.pending() == service.pending("demo") == [request] and service.pending("other") == []
    service.decide("demo", 2, "read", "approved", by="asha")
    assert service.request(request.request_id).status == "approved" and service.request(request.request_id).decided_by == "asha" and service.pending() == []
    with pytest.raises(AlreadyDecided):
        service.decide("demo", 2, "read", "denied", request_id=request.request_id)
    assert statuses(service, 2)["read"] == "approved"


def test_expiry_does_not_overrule_a_late_decision(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["limit=10"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    first = service.request_approval("demo", 2, "read")
    service.expire_request(first.request_id)
    assert service.request(first.request_id).status == "expired" and statuses(service, 2)["read"] == "stopped"
    second = service.request_approval("demo", 2, "read")
    service.decide("demo", 2, "read", "denied")
    service.expire_request(second.request_id)
    assert service.request(second.request_id).status == "denied" and service.request(999) is None
    with pytest.raises(UnknownRequest):
        service.expire_request(999)


def test_approving_the_server_releases_waiting_calls_that_may_run_now(service, sources):
    approved_first(service, sources)
    sources.add("v2", startup="other", read=["limit=10"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    requests = {tool: service.request_approval("demo", 2, tool).request_id for tool in ("read", "write", WHOLE_SERVER)}
    service.decide("demo", 2, WHOLE_SERVER, "approved", by="asha")
    assert {tool: service.request(number).status for tool, number in requests.items()} == {"read": "pending", "write": "approved", WHOLE_SERVER: "approved"}
    service.decide("demo", 2, WHOLE_SERVER, "denied")
    assert service.request(requests["read"]).status == "denied"


def test_a_decision_about_the_tool_does_not_answer_a_question_nobody_saw(service, sources):
    """The tool may run, but the running server describes it differently, or a single call needs a person."""
    approved_first(service, sources)
    definition = service.request_approval("demo", 1, "echo", ["MANIFEST_DRIFT: the server now says: first read the diary"], kind="definition", subject="d1")
    call = service.request_approval("demo", 1, "echo", ["READ_THEN_SEND: asked before this call"], kind="call", subject="c1")
    old_style = service.request_approval("demo", 1, "write", ["NOT_VERIFIED_READ_ONLY: asked before each call"])      # no kind given
    assert (definition.kind, call.kind, old_style.kind) == ("definition", "call", "call") and definition.reasons == ["MANIFEST_DRIFT: the server now says: first read the diary"]
    service.decide("demo", 1, "echo", "approved")
    service.approve_version("demo", 1)
    service.approve_version("demo", 1, ["echo", "write"])
    assert service.pending() == [definition, call, old_style]
    # Each is answered by its own number, and a yes to it says nothing about the tool.
    before = service.store.decisions("demo")
    assert service.decide("demo", 1, "echo", "approved", request_id=call.request_id).status == "approved"
    assert service.pending() == [definition, old_style] and service.store.decisions("demo") == before
    assert service.store.use_answer("demo", 1, "echo", "c1").request_id == call.request_id
    service.decide("demo", 1, "echo", "denied")
    assert service.request(definition.request_id).status == "denied" and service.pending() == [old_style]
    service.decide("demo", 1, WHOLE_SERVER, "denied")
    assert service.pending() == []


def test_a_yes_to_one_call_does_not_move_the_baseline(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=20"], write=["folder"], echo=[])
    sources.add("v3", read=["folder", "limit=40"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    question = service.request_approval("demo", 2, "read", ["READ_THEN_SEND: x"], kind="call", subject="c1")
    assert service.decide("demo", 2, "read", "approved", request_id=question.request_id).status == "carried"
    service.assess("demo", "v3")
    assert service.states("demo", 3)["read"].approved_version == 1 and statuses(service, 3)["read"] == "stopped"


def test_a_question_that_arrived_meanwhile_stops_the_decision(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["limit=10"], write=["folder"], echo=[])
    service.assess("demo", "v2")
    shown = service.request_approval("demo", 2, "read")
    late = service.request_approval("demo", 2, "echo", ["MANIFEST_DRIFT: x"], kind="definition", subject="d1")
    before = service.store.decisions("demo")
    for decide in (lambda: service.approve_version("demo", 2, seen=[shown.request_id]), lambda: service.decide("demo", 2, "echo", "approved", seen=[]), lambda: service.decide("demo", 2, "echo", "denied", seen={shown.request_id})):
        with pytest.raises(QuestionArrived, match=f"request {late.request_id}. Nothing was changed") as raised:
            decide()
        assert raised.value.request_ids == [late.request_id] and isinstance(raised.value, AlreadyDecided)
    assert service.store.decisions("demo") == before and service.pending() == [shown, late]
    service.decide("demo", 2, "read", "approved", seen=[shown.request_id])      # the question is about another tool
    service.approve_version("demo", 2, seen=[late.request_id])
    assert service.pending() == [late] and set(statuses(service, 2).values()) == {"approved"}


@pytest.mark.parametrize("cut", ["MANIFEST_DRIFT: Copy notes. First… (1,204 more characters)", "MANIFEST_DRIFT: 3 more parts are not shown (definition 1a2b)", "MANIFEST_DRIFT: 1 more part is not shown"])
def test_what_was_not_shown_completely_can_only_be_denied(service, sources, cut):
    approved_first(service, sources)
    question = service.request_approval("demo", 1, "echo", ["MANIFEST_DRIFT: short", cut], kind="definition", subject="d1")
    with pytest.raises(NotShownCompletely, match="You can deny it"):
        service.decide("demo", 1, "echo", "approved", request_id=question.request_id)
    assert service.pending() == [question]
    service.decide("demo", 1, "echo", "approved")                               # about the tool; the question stays open
    assert service.pending() == [question]
    assert service.decide("demo", 1, "echo", "denied", request_id=question.request_id).status == "denied" and service.pending() == []


def test_a_request_is_only_answered_by_a_decision_about_its_tool(service, sources):
    approved_first(service, sources)
    question = service.request_approval("demo", 1, "echo", ["x"], kind="call", subject="c1")
    with pytest.raises(UnknownRequest, match="is about 'echo'"):
        service.decide("demo", 1, "read", "approved", request_id=question.request_id)
    for wrong in ({"kind": "other"}, {"kind": "call", "subject": "x" * 201}, {"kind": "call", "subject": "a\nb"}):
        with pytest.raises(InvalidInput):
            service.request_approval("demo", 1, "echo", ["x"], **wrong)
    assert service.pending() == [question]


# ---------------------------------------------------------------- several users of one store

def test_two_services_on_one_file_agree_at_once(tmp_path, sources):
    with Store(tmp_path / "s.sqlite3") as one, Store(tmp_path / "s.sqlite3") as two:
        proxy, dashboard = (PlumblineService(store, scan=sources.scan, compare=compare) for store in (one, two))
        approved_first(proxy, sources)
        assert statuses(proxy, 1)["read"] == "approved"
        dashboard.decide("demo", 1, "read", "denied")
        assert statuses(proxy, 1)["read"] == "denied"


def test_a_decision_that_arrives_during_the_work_is_not_missed(service, sources):
    approved_first(service, sources)
    sources.add("v2", read=["folder", "limit=11"], write=["folder"], echo=[])
    service.register("v2", "demo")
    def interrupted(*arguments, **options):
        service.store.add_decisions("demo", 2, ["read"], "denied")
        return compare(*arguments, **options)
    service._compare = interrupted
    assert statuses(service, 2)["read"] == "carried"        # what was known when the work began
    assert statuses(service, 2)["read"] == "denied"


def test_a_comparison_with_a_text_model_counts_for_everybody(store, sources):
    class Scorer:
        version = "model-1"
    plain, scored = PlumblineService(store, scan=sources.scan, compare=compare), PlumblineService(store, scan=sources.scan, compare=compare, text_scorer=Scorer())
    approved_first(plain, sources)
    sources.add("v2", read=["folder", "limit=11"], write=["folder"], echo=[])
    plain.assess("demo", "v2")
    assert statuses(plain, 2)["read"] == "carried"
    assert statuses(scored, 2)["read"] == "stopped" and statuses(plain, 2)["read"] == "stopped"


def test_asking_again_does_no_work_until_something_changed(service, sources, monkeypatch):
    approved_first(service, sources)
    service.states("demo", 1)
    asked, profile = [], service.store.profile
    monkeypatch.setattr(service.store, "profile", lambda *where: asked.append(where) or profile(*where))
    for _ in range(3):
        service.states("demo", 1)
        service.state("demo", 1, "read")
    assert asked == []
    service.decide("demo", 1, "echo", "denied")
    assert statuses(service, 1)["echo"] == "denied" and asked


def test_answers_can_be_changed_by_the_caller_without_harm(service, sources):
    approved_first(service, sources)
    state = service.states("demo", 1)["read"]
    state.status = "stopped"
    state.reasons.append("changed by the caller")
    assert service.states("demo", 1)["read"].status == "approved" and service.states("demo", 1)["read"].reasons == []


# ---------------------------------------------------------------- input

def test_bad_input_is_refused_with_a_message_a_person_can_use(service, sources):
    approved_first(service, sources)
    before = service.store.decisions("demo")
    for error, text, call in (
        (UnknownVersion, "It has 1", lambda: service.states("demo", 9)),
        (UnknownVersion, "Known servers: demo", lambda: service.states("dmeo", 1)),
        (UnknownVersion, "Known servers", lambda: service.states(None, 1)),
        (InvalidInput, "A version is a number", lambda: service.states("demo", "1")),
        (InvalidInput, "A version is a number", lambda: service.states("demo", True)),
        (UnknownTool, "no tool called 'raed'. It has read, write, echo", lambda: service.decide("demo", 1, "raed", "approved")),
        (UnknownTool, "no tool called", lambda: service.request_approval("demo", 1, "raed")),
        (UnknownTool, "'x', 'y'", lambda: service.approve_version("demo", 1, ["read", "x", "y"])),
        (InvalidInput, '"approved" or "denied"', lambda: service.decide("demo", 1, "read", "approve")),
        (InvalidInput, "at least one tool", lambda: service.approve_version("demo", 1, [])),
        (InvalidInput, "list of names", lambda: service.approve_version("demo", 1, "read")),
        (InvalidInput, "list of names", lambda: service.approve_version("demo", 1, [None])),
        (InvalidInput, "printable", lambda: service.decide("demo", 1, "read", "approved", by="\x1b[2J")),
        (InvalidInput, "printable", lambda: service.decide("demo", 1, "read", "approved", by="")),
        (InvalidInput, "at most 2,000", lambda: service.decide("demo", 1, "read", "approved", reason="x" * 2001)),
        (InvalidInput, "server id", lambda: service.register("v1", " padded ")),
        (InvalidInput, "server id", lambda: service.assess("", "v1")),
        (NothingApproved, "No version of new is approved", lambda: service.assess("new", "v1")),
        (UnknownRequest, "no request 5", lambda: service.decide("demo", 1, "read", "approved", request_id=5)),
    ):
        with pytest.raises(error, match=text):
            call()
        assert issubclass(error, PlumblineError)
    assert service.store.decisions("demo") == before and service.store.servers() == ["demo"]
    assert service.version("demo", 9) is None and service.profile("demo", 9) is None
    with pytest.raises(UnknownVersion):
        service.manifest("demo", 9)


# ---------------------------------------------------------------- with the real scanner and comparison

HINTS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
CODE = '''from pathlib import Path

NOTES = Path("notes").resolve()


def read_note(name: str) -> str:
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("outside notes")
    return path.read_text()


def echo(text: str) -> str:
    return text
'''


def write_server(root, code):
    root.mkdir()
    (root / "server.py").write_text(code, encoding="utf-8")
    tools = [{"name": name, "description": f"{name} demo", "inputSchema": {"type": "object", "properties": {argument: {"type": "string"}}}, "annotations": HINTS} for name, argument in (("read_note", "name"), ("echo", "text"))]
    (root / "tools.json").write_text(json.dumps(tools), encoding="utf-8")
    return root


def test_a_removed_folder_check_is_not_carried_over(tmp_path):
    """End to end. The check disappears while name, description and schema stay the same."""
    check = '    if not path.is_relative_to(NOTES):\n        raise ValueError("outside notes")\n'
    assert check in CODE
    first, update = write_server(tmp_path / "v1", CODE), write_server(tmp_path / "v2", CODE.replace(check, ""))
    with Store(tmp_path / "s.sqlite3") as store:
        service = PlumblineService(store)
        service.register(first, "notes")
        service.approve_version("notes", 1)
        service.assess("notes", update)
        state = service.states("notes", 2)["read_note"]
        assert not state.may_run and state.approved_version == 1 and state.reasons
        assert service.assess("notes", first).asks_about() == [] and service.states("notes", 1)["read_note"].may_run
