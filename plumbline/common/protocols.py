"""Interfaces between components, so each can be built and tested on its own."""
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from plumbline.common.schemas import (
    ApprovalRequest, CapabilityProfile, ScanReport, ToolState, UpdateDiffReport, VersionRecord,
)


@runtime_checkable
class TextScorer(Protocol):
    """Scores how much a text reads like an attack. A score is evidence for review, never an authorisation."""
    version: str
    threshold: float
    is_fallback: bool          # True when no trained model is loaded and fixed rules are used instead

    def score(self, text: str) -> float: ...

    def explain(self, text: str, top: int = 5) -> list[tuple[str, float]]:
        """The parts of the text that raised the score most."""
        ...


@runtime_checkable
class Service(Protocol):
    """The one place where scans, versions, approvals and update comparisons meet.

    CLI, proxy, dashboard and experiments all go through this, so a decision means the same everywhere.
    """

    def register(self, source: str | Path, server_id: str | None = None) -> tuple[VersionRecord, ScanReport, CapabilityProfile]:
        """Scan a source and keep it as a version. Returns the existing version if the source is unchanged."""
        ...

    def approve_version(self, server_id: str, version_id: int, tools: list[str] | None = None, *, by: str = "user", reason: str = "",
                        seen: Collection[int] | None = None) -> list[ToolState]:
        """A person approves tools (all by default) in one version. Refuses tools whose scan verdict is BLOCK unless named explicitly.

        `seen` as in decide, for all these tools together.
        """
        ...

    def assess(self, server_id: str, source: str | Path) -> UpdateDiffReport:
        """Register an update and compare every tool with the version a person last approved for that tool."""
        ...

    def states(self, server_id: str, version_id: int) -> dict[str, ToolState]:
        """What may run in this version. Unknown tools are absent, and absent means stopped."""
        ...

    def server_state(self, server_id: str, version_id: int) -> ToolState:
        """The state of "*": start-up code and dependencies."""
        ...

    def decide(self, server_id: str, version_id: int, tool: str, decision: str, *, by: str = "user", reason: str = "",
               request_id: int | None = None, seen: Collection[int] | None = None) -> ToolState:
        """Record "approved" or "denied" for one tool in one version and close the requests this answers.

        The tool name "*" stands for start-up code and dependencies.
        `request_id`: this answers exactly that request, and fails if it was already decided, so two people cannot overwrite
        each other. A yes to a request about one definition or one call (kind) does not approve the tool as a whole.
        `seen`: the open requests that were in front of the person. If another one is open about this tool, nothing is
        recorded and QuestionArrived names it. None is for scripts that cannot say. An approval leaves questions about a
        definition or a call open; a denial closes everything that is open about the tool.
        """
        ...

    def version(self, server_id: str, version_id: int | None = None) -> VersionRecord | None:
        """One version, or the newest one that has an approved tool."""
        ...

    def version_for_source(self, server_id: str, source_hash: str) -> VersionRecord | None: ...

    def profile(self, server_id: str, version_id: int) -> CapabilityProfile | None: ...

    def manifest(self, server_id: str, version_id: int) -> list[dict]: ...

    def diff(self, server_id: str, version_id: int) -> UpdateDiffReport | None:
        """The stored comparison for this version, if it was assessed as an update."""
        ...

    def first_look(self, server_id: str, version_id: int) -> UpdateDiffReport | None:
        """Grades and findings for every tool as if nobody had approved anything, for a first approval. Not a comparison."""
        ...

    def request_approval(self, server_id: str, version_id: int, tool: str, reasons: Sequence[str] = ()) -> ApprovalRequest:
        """Open a request, or return the pending one for the same tool and version."""
        ...

    def request(self, request_id: int) -> ApprovalRequest | None: ...

    def expire_request(self, request_id: int) -> None: ...

    def pending(self, server_id: str | None = None) -> list[ApprovalRequest]: ...
