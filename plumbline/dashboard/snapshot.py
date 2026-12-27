"""One version of one server with everything a page or a decision needs, read once."""
import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from typing import Protocol

from plumbline.common.protocols import Service
from plumbline.common.schemas import (
    ApprovalRequest, CapabilityProfile, Finding, ToolApproval, ToolDiff, ToolProfile, ToolState, UpdateDiffReport, VersionRecord,
)
from plumbline.store.ledger import WHOLE_SERVER

GRADE_ORDER = {"BLOCK": 0, "REVIEW": 1, "COSMETIC": 2}
STATUSES = ("approved", "carried", "stopped", "denied")


class Records(Protocol):
    """The part of the store the dashboard reads directly. What may run, and every decision, goes through the service."""

    def servers(self) -> list[str]: ...

    def versions(self, server_id: str) -> list[VersionRecord]: ...

    def latest_version(self, server_id: str) -> VersionRecord | None: ...

    def decisions(self, server_id: str) -> list[ToolApproval]: ...

    def list_events(self, limit: int = 100) -> list[dict]: ...

    def sessions(self, limit: int = 50) -> list[dict]: ...


class NotFound(LookupError):
    """The page asked for something that is not stored. The message is safe to show."""


class Snapshot:
    def __init__(self, service: Service, records: Records, server_id: str, version_id: int | None = None):
        self.service, self.server_id = service, server_id
        self.versions = records.versions(server_id)
        latest = records.latest_version(server_id)
        if not self.versions or latest is None:
            raise NotFound("This server is not in the store.")
        self.newest: VersionRecord = latest
        wanted = latest.version_id if version_id is None else version_id
        record = next((version for version in self.versions if version.version_id == wanted), None)
        if record is None:
            raise NotFound(f"Version {wanted} of this server is not in the store.")
        self.record: VersionRecord = record
        self.decisions = records.decisions(server_id)       # oldest first
        self.states: dict[str, ToolState] = service.states(server_id, wanted)
        self.diff: UpdateDiffReport | None = service.diff(server_id, wanted)
        self.requests: list[ApprovalRequest] = [item for item in service.pending(server_id) if item.version_id == wanted]     # oldest first
        self.off = self.denied_whole(wanted)
        self._profiles: dict[int, CapabilityProfile | None] = {}
        self._manifests: dict[int, dict[str, dict]] = {}

    # ------------------------------------------------------------ what is stored

    def profile(self, version_id: int | None = None) -> CapabilityProfile | None:
        wanted = self.record.version_id if version_id is None else version_id
        if wanted not in self._profiles:
            self._profiles[wanted] = self.service.profile(self.server_id, wanted)
        return self._profiles[wanted]

    def tool_profile(self, tool: str, version_id: int | None = None) -> ToolProfile | None:
        profile = self.profile(version_id)
        return profile.tool(tool) if profile else None

    def definition(self, tool: str, version_id: int | None = None) -> dict:
        wanted = self.record.version_id if version_id is None else version_id
        if wanted not in self._manifests:
            entries = self.service.manifest(self.server_id, wanted) or []
            self._manifests[wanted] = {str(entry.get("name")): entry for entry in entries}
        return self._manifests[wanted].get(tool, {})

    def tools(self) -> list[str]:
        """Tools of this version. The whole server is not one of them."""
        profile = self.profile()
        names = [tool.name for tool in profile.tools] if profile else list(self.states)
        return [name for name in dict.fromkeys(names) if name != WHOLE_SERVER]

    def tool_diff(self, tool: str) -> ToolDiff | None:
        return self.diff.tool(tool) if self.diff else None

    def server_findings(self) -> list[Finding]:
        return by_grade(self.diff.server_findings) if self.diff else []

    def last_decision(self, tool: str, version_id: int | None = None) -> ToolApproval | None:
        return next((item for item in reversed(self.decisions) if item.tool == tool and version_id in (None, item.version_id)), None)

    def denied_whole(self, version_id: int) -> bool:
        """Was the version denied as a whole? Then nothing in it starts, whatever was decided about single tools."""
        found = self.last_decision(WHOLE_SERVER, version_id)
        return found is not None and found.decision == "denied"

    # ------------------------------------------------------------ what it means for one tool

    def state(self, tool: str) -> ToolState:
        """A tool without a stored state may not run: absent means stopped."""
        if tool == WHOLE_SERVER:
            return self.service.server_state(self.server_id, self.record.version_id)
        return self.states.get(tool) or ToolState(tool=tool, status="stopped")

    def grade(self, tool: str) -> str | None:
        """Why the tool stands where it stands. A stopped tool never shows as harmless."""
        state, diff = self.state(tool), self.tool_diff(tool)
        grade = min(filter(None, (state.grade, diff.grade if diff else None)), key=GRADE_ORDER.__getitem__, default=None)
        return "REVIEW" if state.status == "stopped" and grade in (None, "COSMETIC") else grade

    def group(self, tool: str) -> str:
        """Where the tool belongs on the page: off, blocked, review, asked, approved, carried or denied."""
        state = self.state(tool)
        if self.off and tool != WHOLE_SERVER:
            return "off"
        if state.status == "stopped":
            return "blocked" if self.grade(tool) == "BLOCK" else "review"
        return "asked" if state.may_run and self.open(tool) else state.status

    def open(self, tool: str) -> list[ApprovalRequest]:
        """Every request that waits for an answer about this tool."""
        return [request for request in self.requests if request.tool == tool]

    def questions(self, tool: str) -> list[tuple[ApprovalRequest, list[str]]]:
        """Requests that ask more than whether a stopped tool may run, each with what the comparison does not say."""
        known = self.state(tool).reasons
        found = [(request, [text for text in request.reasons if text not in known]) for request in self.open(tool)]
        return [(request, texts) for request, texts in found if texts or request.kind != "tool"]

    def counts(self) -> dict[str, int]:
        """Tools per status, and how many of the stopped ones are blocked."""
        if self.off:
            return {**dict.fromkeys(STATUSES, 0), "denied": len(self.tools()), "blocked": 0}
        return {**status_counts(self.state(tool) for tool in self.tools()), "blocked": sum(self.group(tool) == "blocked" for tool in self.tools())}

    def stamp(self, tool: str) -> str:
        """Digest of everything a decision about this tool rests on. If it differs from what the page showed, the page is stale."""
        diff, state = self.tool_diff(tool), self.state(tool)
        basis = [
            self.server_id, tool, self.newest.version_id, self.newest.source_hash, self.record.version_id, self.record.source_hash,
            self.record.manifest_hash, self.record.verdict, state.model_dump(), diff.model_dump() if diff else None,
            [finding.model_dump() for finding in self.server_findings()],
            # An answer is only for the questions that were on the screen. A call that only waits for the tool asks nothing new.
            self.off, [(request.request_id, request.kind, texts) for request, texts in self.questions(tool)],
        ]
        return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:32]


def status_counts(states: Iterable[ToolState]) -> dict[str, int]:
    found = Counter(state.status for state in states if state.tool != WHOLE_SERVER)
    return {status: found[status] for status in STATUSES}


def by_grade(findings: Iterable[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda finding: GRADE_ORDER.get(finding.grade, 1))
