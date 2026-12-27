"""What a store keeps and how to ask for it.

`plumbline.store.db.Store` keeps it in one SQLite file. `plumbline.store.memory.MemoryStore` keeps nothing after the
process ends. Ask `plumbline.service.PlumblineService` what may run; the store only records and lists.
"""
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from plumbline.common.schemas import (
    ApprovalRequest, AuditEvent, CapabilityProfile, Finding, Grade, PinRecord, RequestKind, ScanReport, ToolApproval,
    UpdateDiffReport, VersionRecord,
)
from plumbline.store.ledger import Ledger
from plumbline.store.redact import record_json, without_secrets


@dataclass(frozen=True)
class StoredComparison:
    """An update comparison together with the approvals it was made against."""
    report: UpdateDiffReport
    basis: dict = field(default_factory=dict)       # JSON values only; the same basis gives the same stored comparison
    # Findings about start-up code and dependencies, for each approved version they were compared with.
    server_level: dict[int, list[Finding]] = field(default_factory=dict)

    def as_json(self) -> tuple[str, str, str]:
        """Report, basis and server-level findings as texts to store."""
        levels = {version: [finding.model_dump() for finding in findings] for version, findings in self.server_level.items()}
        return record_json(self.report), basis_key(self.basis), without_secrets(json.dumps(levels))

    @classmethod
    def from_json(cls, report: str, basis: str, server_level: str) -> "StoredComparison":
        levels = {int(version): [Finding.model_validate(finding) for finding in findings] for version, findings in json.loads(server_level).items()}
        return cls(UpdateDiffReport.model_validate_json(report), json.loads(basis), levels)


def basis_key(basis: dict) -> str:
    return json.dumps(basis, sort_keys=True)


def definition_key(tool: dict) -> str:
    """Equal for definitions that are equal as JSON. Python alone would call true, 1 and 1.0 equal."""
    return json.dumps(tool, sort_keys=True, ensure_ascii=True)


def merge_definitions(known: Sequence[dict], new: Sequence[dict], replace: bool) -> tuple[list[dict], list[str]]:
    """What add_served_definitions stores, and the names of tools that keep a different definition."""
    merged, differs = {tool["name"]: tool for tool in known}, []
    for tool in new:
        before = merged.get(tool["name"])
        if before is None or replace:
            merged[tool["name"]] = tool
        elif definition_key(before) != definition_key(tool):
            differs.append(tool["name"])
    return list(merged.values()), list(dict.fromkeys(differs))


class Storage(Protocol):
    """Every write is all or nothing, also when several threads or processes write at once. Nothing is ever deleted.

    Credentials that are recognised in scans, comparisons and events are replaced before they are stored. Tool
    definitions are kept as they are, because the proxy compares them with what the server sends to every client.
    """

    # ------------------------------------------------------------ versions

    def add_version(self, report: ScanReport, profile: CapabilityProfile, manifest: list[dict] | None, source_path: str | Path | None = None) -> VersionRecord:
        """Keep a scan. The same source stays one version, however often it is scanned.

        Versions count from 1 within each server. A scan by a newer analyser is added to its version and used from
        then on; older scans stay, because only like can be compared with like.
        """
        ...

    def servers(self) -> list[str]:
        """Every server with at least one version, by name."""
        ...

    def versions(self, server_id: str) -> list[VersionRecord]:
        """All versions of a server, oldest first."""
        ...

    def version(self, server_id: str, version_id: int) -> VersionRecord | None: ...

    def version_for_source(self, server_id: str, source_hash: str) -> VersionRecord | None: ...

    def latest_version(self, server_id: str) -> VersionRecord | None:
        """The version scanned last. After going back to older code this is not the highest number."""
        ...

    def note_shown(self, server_id: str, version_id: int) -> None:
        """A person was shown what may run in this version."""
        ...

    def shown_version(self, server_id: str) -> int | None:
        """The version a person was shown last, or None."""
        ...

    def analyses(self, server_id: str, version_id: int) -> list[str]:
        """Analyser versions that scanned this version, newest scan first."""
        ...

    def profile(self, server_id: str, version_id: int, analysis_version: str | None = None) -> CapabilityProfile | None:
        """The newest scan's profile, or the one made by a given analyser."""
        ...

    def report(self, server_id: str, version_id: int, analysis_version: str | None = None) -> ScanReport | None: ...

    def manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        """Tool definitions found by the scan. None when a Review 1 scan was stored without them."""
        ...

    def save_served_manifest(self, server_id: str, version_id: int, tools: list[dict]) -> None:
        """Keep what the running server answered to tools/list for this version. Saving again replaces it."""
        ...

    def add_served_definitions(self, server_id: str, version_id: int, tools: Sequence[dict], *, replace: bool = False) -> list[str]:
        """Record the definitions the running server gave for single tools; those of other tools stay as they are.

        Reading what is there and writing happen in one transaction. A tool that already has a different definition keeps
        it, and its name is in the answer; equal means equal as `definition_key`. With `replace`, a person accepted the
        new definition, so it takes the place of the old one and the answer is empty.
        """
        ...

    def served_manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        """The definitions recorded with add_served_definitions or save_served_manifest, or None if there are none."""
        ...

    # ------------------------------------------------------------ decisions

    def add_decisions(self, server_id: str, version_id: int, tools: Sequence[str], decision: Literal["approved", "denied"], *, by: str = "user",
                      reason: str = "", request_id: int | None = None, seen: Collection[int] | None = None, at: str | None = None) -> None:
        """Append one decision about each tool and close the requests it answers. Checks and writes are one transaction.

        `request_id`: this answers exactly that request. Nothing is recorded if it was closed first (AlreadyDecided) or is
        about another tool or version (UnknownRequest). A yes to a request about one definition or one call (its kind is not
        "tool") closes that request only and is not recorded as an approval of the tool.
        `seen`: the open requests that were in front of the person. If another one is open about one of the tools, nothing
        is recorded (QuestionArrived). None: the caller cannot say.

        An approval of the tool closes its request of kind "tool" and leaves the others open. A denial closes everything that is open about the tool.

        `at` is for decisions taken over from an older record.
        Call PlumblineService.decide instead: it checks the input and releases other tools this decision frees.
        """
        ...

    def decisions(self, server_id: str, version_id: int | None = None) -> list[ToolApproval]:
        """Every decision ever made about a server or one of its versions, oldest first. Later ones overrule earlier ones."""
        ...

    def ledger(self, server_id: str) -> Ledger:
        """What the decisions about a server add up to."""
        ...

    def state_mark(self, server_id: str) -> tuple:
        """Changes whenever a scan, a decision or a comparison of this server is added. Cheap enough to ask before every call."""
        ...

    # ------------------------------------------------------------ update comparisons

    def save_comparison(self, server_id: str, version_id: int, comparison: StoredComparison, *, scorer: str = "") -> None:
        """Keep a comparison. If one with the same basis and text scorer exists already, that one stays."""
        ...

    def comparison(self, server_id: str, version_id: int, basis: dict | None = None, *, scorer: str = "") -> StoredComparison | None:
        """The newest comparison of a version, or the one made on a given basis.

        Without a scorer, a comparison that did use one is preferred: it saw at least as much.
        """
        ...

    # ------------------------------------------------------------ approval requests

    def open_request(self, server_id: str, version_id: int, tool: str, grade: Grade, reasons: list[str], *, was_stopped: bool = True,
                     kind: RequestKind = "tool", subject: str = "") -> ApprovalRequest:
        """Open a request, or return the pending one about the same thing. `was_stopped`: the tool may not run without it.

        `subject` is empty for kind "tool". For the other kinds it names the one definition or the one call that is asked
        about, as an opaque text of at most 200 characters. Requests about different subjects of one tool stand side by
        side, and only an answer to that request itself closes it: a decision with its request_id, never a decision about
        the tool in general. A denial of the tool or of the whole server closes them as denied.
        """
        ...

    def answered_yes(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        """The newest approved request with exactly this non-empty subject, used or not; None if there is none."""
        ...

    def use_answer(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        """Use up one approved request with exactly this subject, and return it. None if no unused one is left.

        Finding and marking it is one transaction, so of several callers, also in different processes, one gets it.
        """
        ...

    def request(self, request_id: int) -> ApprovalRequest | None: ...

    def requests(self, server_id: str | None = None, status: str | None = "pending", *, was_stopped: bool | None = None) -> list[ApprovalRequest]:
        """Requests, oldest first. `status=None` lists closed ones too."""
        ...

    def close_request(self, request_id: int, status: Literal["approved", "denied", "expired"], *, by: str | None = None) -> bool:
        """Close a pending request. False if it was closed already; then it keeps its first outcome."""
        ...

    # ------------------------------------------------------------ audit log

    def add_event(self, event: AuditEvent) -> None: ...

    def list_events(self, limit: int = 100, *, server_id: str | None = None, session_id: str | None = None) -> list[dict]:
        """Audit events, newest first."""
        ...

    def count_events(self) -> int: ...

    def sessions(self, limit: int = 50, *, server_id: str | None = None) -> list[dict]:
        """One row per proxy session, newest first: session_id, server_id, started_at, last_event_at, calls, allowed, stopped, events."""
        ...

    # ------------------------------------------------------------ Review 1 interface

    def save_scan(self, report: ScanReport, profile: CapabilityProfile) -> VersionRecord:
        """Keep a scan whose tool definitions are not at hand. New code should use add_version."""
        ...

    def get_profile(self, server_id: str) -> CapabilityProfile | None:
        """The profile of the version scanned last."""
        ...

    def save_pin(self, pin: PinRecord, manifest: list[dict]) -> VersionRecord:
        """Approve every tool in a manifest, as Review 1 did. The pin belongs to the version it names, or to the scan that fits it."""
        ...

    def get_pin(self, server_id: str) -> tuple[PinRecord, list[dict]] | None:
        """The newest approved version as a pin, with the definitions of the tools whose approval stands."""
        ...

    def dashboard_snapshot(self) -> dict:
        """The last scan and the current pin of every server, with the newest events."""
        ...
