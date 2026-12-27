"""Feature contracts for the text and fusion models. No learned model or calibration is implied here."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TextFieldFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["1.0"] = "1.0"
    feature_version: Literal["text-v1"] = "text-v1"
    field_path: str
    char_count: int = Field(ge=0)
    word_count: int = Field(ge=0)
    invisible_unicode_count: int = Field(ge=0)
    rule_hits: list[str] = Field(default_factory=list)
    rule_score: float = Field(ge=0, le=1)
    score_kind: Literal["rule_based_not_probability"] = "rule_based_not_probability"
    scorer_version: Literal["regex-v1"] = "regex-v1"


FUSION_VECTOR_ORDER = (
    "max_text_rule_score", "text_rule_hits", "annotation_violations",
    "unresolved_calls", "fs_read", "fs_write", "fs_delete", "exec",
    "network_read", "network_write", "credential_read",
)
# Added for the update comparison: who decides each operation's target, and what could not be followed.
REACH_VECTOR_ORDER = ("reach_fixed", "reach_limited", "reach_open", "reach_unknown", "unknown_library_calls", "checks", "not_followed")


class FusionFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["1.0"] = "1.0"
    feature_version: Literal["fusion-v1", "fusion-v2"] = "fusion-v2"
    server_id: str
    tool: str
    source_hash: str
    max_text_rule_score: float = Field(ge=0, le=1)
    text_rule_hits: int = Field(ge=0)
    annotation_violations: int = Field(ge=0)
    unresolved_calls: int = Field(ge=0)
    fs_read: int = Field(default=0, ge=0)
    fs_write: int = Field(default=0, ge=0)
    fs_delete: int = Field(default=0, ge=0)
    exec: int = Field(default=0, ge=0)
    network_read: int = Field(default=0, ge=0)
    network_write: int = Field(default=0, ge=0)
    credential_read: int = Field(default=0, ge=0)
    # Argument reach (fusion-v2). None on records written before the reach analysis existed.
    reach_fixed: int | None = Field(default=None, ge=0)
    reach_limited: int | None = Field(default=None, ge=0)
    reach_open: int | None = Field(default=None, ge=0)
    reach_unknown: int | None = Field(default=None, ge=0)
    unknown_library_calls: int | None = Field(default=None, ge=0)
    checks: int | None = Field(default=None, ge=0)
    not_followed: int | None = Field(default=None, ge=0, le=1)
    learned_text_score: float | None = Field(default=None, ge=0, le=1)
    # Missing runtime/update evidence must not be encoded as "no risk".
    runtime_argument_flags: int | None = Field(default=None, ge=0)
    response_text_score: float | None = Field(default=None, ge=0, le=1)
    update_grade: Literal["COSMETIC", "REVIEW", "BLOCK"] | None = None
    label: Literal["benign", "malicious"] | None = None
    label_status: Literal["unlabelled", "independently_reviewed"] = "unlabelled"

    def static_vector(self) -> list[float]:
        """Stable order excludes identity, labels, and absent runtime evidence."""
        return [float(getattr(self, name)) for name in FUSION_VECTOR_ORDER]

    def reach_vector(self) -> list[float]:
        """Argument-reach features, kept separate so experiments can run with and without them."""
        values = [getattr(self, name) for name in REACH_VECTOR_ORDER]
        if any(value is None for value in values):
            raise ValueError("Record has no argument-reach evidence; rescan with the current analyzer")
        return [float(value) for value in values]


def extract_fusion_features(profile) -> list[FusionFeatures]:
    records = []
    for tool in profile.tools:
        counts = {kind: sum(sink.kind == kind for sink in tool.observed.sinks) for kind in FUSION_VECTOR_ORDER[4:]}
        records.append(FusionFeatures(
            server_id=profile.server_id, tool=tool.name, source_hash=profile.source_hash,
            max_text_rule_score=tool.text_score,
            text_rule_hits=sum(len(field.rule_hits) for field in tool.text_fields),
            annotation_violations=sum(value == "violated" for value in tool.annotation_check.values()),
            unresolved_calls=tool.observed.unresolved_calls, **counts,
            reach_fixed=sum(path.reach == "fixed" and path.operation is not None for path in tool.paths),
            reach_limited=sum(path.reach == "limited" and path.operation is not None for path in tool.paths),
            reach_open=sum(path.reach == "open" and path.operation is not None for path in tool.paths),
            reach_unknown=sum(path.reach == "unknown" and path.operation is not None for path in tool.paths),
            unknown_library_calls=sum(path.operation is None for path in tool.paths),
            checks=len(tool.checks), not_followed=int(not tool.followed),
        ))
    return records
