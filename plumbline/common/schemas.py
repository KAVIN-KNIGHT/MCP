"""Versioned data contracts shared by the prototype components."""
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from plumbline.common.features import TextFieldFeatures


SinkKind = Literal["fs_read", "fs_write", "fs_delete", "exec", "network_read", "network_write", "credential_read"]
Check = Literal["verified", "violated", "unverifiable"]
Verdict = Literal["ALLOW", "REVIEW", "BLOCK"]


class Sink(BaseModel):
    kind: SinkKind
    file: str
    line: int
    host_hint: str | None = None


class Declared(BaseModel):
    description_hash: str
    annotations: dict[str, bool] = Field(default_factory=dict)
    params: list[str] = Field(default_factory=list)


class Observed(BaseModel):
    sinks: list[Sink] = Field(default_factory=list)
    param_to_sink: dict[str, list[SinkKind]] = Field(default_factory=dict)
    unresolved_calls: int = 0
    unresolved_evidence: list[str] = Field(default_factory=list)
    analyzed_functions: list[str] = Field(default_factory=list)


class ToolProfile(BaseModel):
    name: str
    declared: Declared
    observed: Observed = Field(default_factory=Observed)
    annotation_check: dict[str, Check] = Field(default_factory=dict)
    text_score: float = Field(ge=0, le=1)
    text_fields: list[TextFieldFeatures] = Field(default_factory=list)


class CapabilityProfile(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    server_id: str
    source_hash: str
    tools: list[ToolProfile]
    analysis_version: str = "python-static-v1"
    analysis_scope: str = "Bounded local Python analysis; not a whole-program safety proof"


class Reason(BaseModel):
    code: str
    tool: str | None = None
    evidence: str


class ScanReport(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    server_id: str
    verdict: Verdict
    score: float = Field(ge=0, le=1)
    reasons: list[Reason] = Field(default_factory=list)
    profile_ref: str
    score_kind: Literal["rule_based_not_probability"] = "rule_based_not_probability"
    scorer_version: str = "review1-rules-v1"


class Launcher(BaseModel):
    command: str
    args: list[str] = Field(default_factory=list)


class PinRecord(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    server_id: str
    manifest_hash: str
    profile_ref: str
    launcher: Launcher
    approved_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    source_snapshot: str | None = None


class Change(BaseModel):
    channel: Literal["sink", "host", "text", "annotation", "params", "tools", "dependency"]
    tool: str | None = None
    detail: str


class UpdateDiffReport(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    old_hash: str
    new_hash: str
    grade: Literal["COSMETIC", "REVIEW", "BLOCK"]
    changes: list[Change] = Field(default_factory=list)


class AuditEvent(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    ts: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    server_id: str
    method: str
    tool: str | None = None
    decision: Verdict
    auto_allowed: bool = False
    reasons: list[str] = Field(default_factory=list)
    latency_ms: float = 0
    args_summary: dict = Field(default_factory=dict)
