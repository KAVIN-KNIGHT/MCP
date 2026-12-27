"""A store without a file, for tests and experiments. Everything is gone when the process ends.

Records are kept as JSON, like in the file-based store, so what comes back is always a fresh copy.
"""
import json
import threading
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import (
    ApprovalRequest, AuditEvent, CapabilityProfile, Grade, PinRecord, RequestKind, ScanReport, ToolApproval, VersionRecord, now,
)
from plumbline.store.answers import Open, answered, check_subject, wrong_request
from plumbline.store.errors import UnknownVersion
from plumbline.store.interface import StoredComparison, basis_key, merge_definitions
from plumbline.store.ledger import Ledger
from plumbline.store.redact import record_json
from plumbline.store.review1 import Review1Methods


@dataclass
class _Scan:
    analysis_version: str
    report: str
    profile: str


@dataclass
class _Version:
    record: VersionRecord                               # its verdict is filled in from the newest scan
    manifest: str | None = None
    served: str | None = None
    scans: list[_Scan] = field(default_factory=list)    # oldest first
    comparisons: list[tuple[str, str, str, str]] = field(default_factory=list)      # basis, scorer, report, server level
    pin: tuple[str, str] | None = None


@dataclass
class _Request:
    request: ApprovalRequest
    was_stopped: bool
    used: bool = False


class MemoryStore(Review1Methods):
    """Implements plumbline.store.interface.Storage. Safe to share between threads, not between processes."""

    def __init__(self):
        self._lock = threading.RLock()
        self._servers: dict[str, dict[int, _Version]] = {}
        self._latest: dict[str, int] = {}
        self._shown: dict[str, int] = {}
        self._decisions: list[ToolApproval] = []
        self._requests: dict[int, _Request] = {}
        self._events: list[tuple[str, str, str]] = []   # server, session, event
        self._marks: dict[str, int] = {}

    def close(self) -> None:
        """Nothing to release. Present so that both stores can be used the same way."""

    # ------------------------------------------------------------ versions

    def add_version(self, report: ScanReport, profile: CapabilityProfile, manifest: list[dict] | None, source_path: str | Path | None = None) -> VersionRecord:
        scan = _Scan(profile.analysis_version, record_json(report), record_json(profile))
        with self._lock:
            version_id = self._put_version(profile.server_id, profile.source_hash, manifest, source_path)
            version = self._existing(profile.server_id, version_id)
            if scan.analysis_version not in [known.analysis_version for known in version.scans]:
                version.scans.append(scan)
                version.record.verdict = report.verdict
                self._touch(profile.server_id)
            return version.record.model_copy()

    def _put_version(self, server_id: str, source_hash: str, manifest: list[dict] | None, source_path: str | Path | None = None, digest: str | None = None) -> int:
        """The version with this source, created if needed. What it already has is never replaced, only missing parts are filled in."""
        text = None if manifest is None else json.dumps(manifest)
        digest = digest or ("" if manifest is None else manifest_hash(manifest))
        versions = self._servers.setdefault(server_id, {})
        version_id = next((number for number, version in versions.items() if version.record.source_hash == source_hash), len(versions) + 1)
        if version_id not in versions:
            # Without a scan nothing is known about this version, and not knowing is never reported as ALLOW.
            versions[version_id] = _Version(VersionRecord(version_id=version_id, server_id=server_id, source_hash=source_hash, manifest_hash="", verdict="REVIEW"))
        version = versions[version_id]
        if version.manifest is None:
            version.manifest, version.record.manifest_hash = text, digest
        if version.record.source_path is None and source_path is not None:
            version.record.source_path = str(source_path)
        self._latest[server_id] = version_id
        return version_id

    def _existing(self, server_id: str, version_id: int) -> _Version:
        version = self._find(server_id, version_id)
        if version is None:
            raise UnknownVersion(f"{server_id} has no version {version_id}")
        return version

    def _find(self, server_id: str, version_id: int | None) -> _Version | None:
        return self._servers.get(server_id, {}).get(version_id)

    def _touch(self, server_id: str) -> None:
        self._marks[server_id] = self._marks.get(server_id, 0) + 1

    def servers(self) -> list[str]:
        with self._lock:
            return sorted(self._servers)

    def versions(self, server_id: str) -> list[VersionRecord]:
        with self._lock:
            return [version.record.model_copy() for version in self._servers.get(server_id, {}).values()]

    def version(self, server_id: str, version_id: int) -> VersionRecord | None:
        with self._lock:
            version = self._find(server_id, version_id)
            return version.record.model_copy() if version else None

    def version_for_source(self, server_id: str, source_hash: str) -> VersionRecord | None:
        return next((record for record in self.versions(server_id) if record.source_hash == source_hash), None)

    def latest_version(self, server_id: str) -> VersionRecord | None:
        return self.version(server_id, self._latest.get(server_id))

    def note_shown(self, server_id: str, version_id: int) -> None:
        with self._lock:
            self._existing(server_id, version_id)
            self._shown[server_id] = version_id

    def shown_version(self, server_id: str) -> int | None:
        return self._shown.get(server_id)

    def analyses(self, server_id: str, version_id: int) -> list[str]:
        with self._lock:
            version = self._find(server_id, version_id)
            return [scan.analysis_version for scan in reversed(version.scans)] if version else []

    def profile(self, server_id: str, version_id: int, analysis_version: str | None = None) -> CapabilityProfile | None:
        scan = self._scan(server_id, version_id, analysis_version)
        return CapabilityProfile.model_validate_json(scan.profile) if scan else None

    def report(self, server_id: str, version_id: int, analysis_version: str | None = None) -> ScanReport | None:
        scan = self._scan(server_id, version_id, analysis_version)
        return ScanReport.model_validate_json(scan.report) if scan else None

    def _scan(self, server_id: str, version_id: int, analysis_version: str | None) -> _Scan | None:
        with self._lock:
            version = self._find(server_id, version_id)
            return next((scan for scan in reversed(version.scans if version else []) if analysis_version in (None, scan.analysis_version)), None)

    def manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        with self._lock:
            version = self._find(server_id, version_id)
            return json.loads(version.manifest) if version and version.manifest is not None else None

    def save_served_manifest(self, server_id: str, version_id: int, tools: list[dict]) -> None:
        text = json.dumps(tools)
        with self._lock:
            self._existing(server_id, version_id).served = text

    def add_served_definitions(self, server_id: str, version_id: int, tools: Sequence[dict], *, replace: bool = False) -> list[str]:
        with self._lock:
            version = self._existing(server_id, version_id)
            merged, differs = merge_definitions(json.loads(version.served) if version.served else [], tools, replace)
            version.served = json.dumps(merged)
            return differs

    def served_manifest(self, server_id: str, version_id: int) -> list[dict] | None:
        with self._lock:
            version = self._find(server_id, version_id)
            return json.loads(version.served) if version and version.served is not None else None

    # ------------------------------------------------------------ decisions

    def add_decisions(self, server_id: str, version_id: int, tools: Sequence[str], decision: Literal["approved", "denied"], *, by: str = "user",
                      reason: str = "", request_id: int | None = None, seen: Collection[int] | None = None, at: str | None = None) -> None:
        with self._lock:
            self._existing(server_id, version_id)
            pending = [Open(item.request_id, item.tool, item.kind) for item in self.requests(server_id) if item.version_id == version_id]
            if request_id is not None and request_id not in [item.request_id for item in pending if item.tool in tools]:
                raise wrong_request(request_id, self.request(request_id))
            closes, about_tools = answered(pending, tools, decision, request_id, seen)
            if about_tools:
                at = at or now()
                self._decisions += [ToolApproval(server_id=server_id, tool=tool, version_id=version_id, decision=decision, decided_by=by, decided_at=at, reason=reason) for tool in tools]
                self._touch(server_id)
            for number in closes:
                self.close_request(number, decision, by=by)

    def decisions(self, server_id: str, version_id: int | None = None) -> list[ToolApproval]:
        with self._lock:
            return [item.model_copy() for item in self._decisions if item.server_id == server_id and version_id in (None, item.version_id)]

    def ledger(self, server_id: str) -> Ledger:
        return Ledger(self.decisions(server_id))

    def state_mark(self, server_id: str) -> tuple:
        return (self._marks.get(server_id),)

    # ------------------------------------------------------------ update comparisons

    def save_comparison(self, server_id: str, version_id: int, comparison: StoredComparison, *, scorer: str = "") -> None:
        report, basis, levels = comparison.as_json()
        with self._lock:
            known = self._existing(server_id, version_id).comparisons
            if (basis, scorer) not in [row[:2] for row in known]:
                known.append((basis, scorer, report, levels))
                self._touch(server_id)

    def comparison(self, server_id: str, version_id: int, basis: dict | None = None, *, scorer: str = "") -> StoredComparison | None:
        with self._lock:
            version = self._find(server_id, version_id)
            rows = [row for row in version.comparisons if scorer in ("", row[1])] if version else []
        if basis is not None:
            rows = sorted((row for row in rows if row[0] == basis_key(basis)), key=lambda row: row[1] != "")
        return StoredComparison.from_json(rows[-1][2], rows[-1][0], rows[-1][3]) if rows else None

    # ------------------------------------------------------------ approval requests

    def open_request(self, server_id: str, version_id: int, tool: str, grade: Grade, reasons: list[str], *, was_stopped: bool = True,
                     kind: RequestKind = "tool", subject: str = "") -> ApprovalRequest:
        check_subject(subject)
        with self._lock:
            self._existing(server_id, version_id)
            for request in self.requests(server_id):
                if (request.version_id, request.tool, request.subject) == (version_id, tool, subject):
                    return request
            request = ApprovalRequest(request_id=len(self._requests) + 1, server_id=server_id, version_id=version_id, tool=tool, kind=kind, subject=subject, grade=grade, reasons=list(reasons))
            self._requests[request.request_id] = _Request(request, was_stopped)
            return request.model_copy()

    def _approved(self, server_id: str, version_id: int, tool: str, subject: str) -> list[_Request]:
        wanted = (server_id, version_id, tool, subject, "approved")
        return [kept for kept in self._requests.values() if subject and
                (kept.request.server_id, kept.request.version_id, kept.request.tool, kept.request.subject, kept.request.status) == wanted]

    def answered_yes(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        with self._lock:
            found = self._approved(server_id, version_id, tool, subject)
            return found[-1].request.model_copy() if found else None

    def use_answer(self, server_id: str, version_id: int, tool: str, subject: str) -> ApprovalRequest | None:
        with self._lock:
            for kept in self._approved(server_id, version_id, tool, subject):
                if not kept.used:
                    kept.used = True
                    return kept.request.model_copy()
            return None

    def request(self, request_id: int) -> ApprovalRequest | None:
        with self._lock:
            kept = self._requests.get(request_id)
            return kept.request.model_copy() if kept else None

    def requests(self, server_id: str | None = None, status: str | None = "pending", *, was_stopped: bool | None = None) -> list[ApprovalRequest]:
        with self._lock:
            return [kept.request.model_copy() for kept in self._requests.values()
                    if server_id in (None, kept.request.server_id) and status in (None, kept.request.status) and was_stopped in (None, kept.was_stopped)]

    def close_request(self, request_id: int, status: Literal["approved", "denied", "expired"], *, by: str | None = None) -> bool:
        with self._lock:
            kept = self._requests.get(request_id)
            if kept is None or kept.request.status != "pending":
                return False
            kept.request.status, kept.request.decided_at, kept.request.decided_by = status, now(), by
            return True

    # ------------------------------------------------------------ audit log

    def add_event(self, event: AuditEvent) -> None:
        with self._lock:
            self._events.append((event.server_id, event.session_id, record_json(event)))

    def list_events(self, limit: int = 100, *, server_id: str | None = None, session_id: str | None = None) -> list[dict]:
        with self._lock:
            found = [text for server, session, text in self._events if server_id in (None, server) and session_id in (None, session)]
        return [json.loads(text) for text in reversed(found[-limit:] if limit > 0 else [])]

    def count_events(self) -> int:
        return len(self._events)

    def sessions(self, limit: int = 50, *, server_id: str | None = None) -> list[dict]:
        groups: dict[str, list[dict]] = {}
        for event in self.list_events(self.count_events() or 1, server_id=server_id):
            if event["session_id"]:
                groups.setdefault(event["session_id"], []).append(event)
        rows = []
        for session_id, events in list(groups.items())[:max(limit, 0)]:
            calls = [event for event in events if event["method"] == "tools/call"]
            allowed = sum(event["decision"] == "ALLOW" for event in calls)
            rows.append({"session_id": session_id, "server_id": events[0]["server_id"], "started_at": min(event["ts"] for event in events),
                         "last_event_at": max(event["ts"] for event in events), "calls": len(calls), "allowed": allowed, "stopped": len(calls) - allowed, "events": len(events)})
        return rows

    # ------------------------------------------------------------ pin records, for Review1Methods

    def _put_pin(self, pin: PinRecord, source_hash: str, manifest: list[dict]) -> int:
        with self._lock:
            version_id = self._put_version(pin.server_id, source_hash, manifest, digest=pin.manifest_hash)
            self._existing(pin.server_id, version_id).pin = (record_json(pin), json.dumps(manifest))
            return version_id

    def _pin(self, server_id: str, version_id: int) -> tuple[PinRecord, list[dict]] | None:
        with self._lock:
            version = self._find(server_id, version_id)
            return (PinRecord.model_validate_json(version.pin[0]), json.loads(version.pin[1])) if version and version.pin else None
