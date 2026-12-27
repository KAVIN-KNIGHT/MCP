"""Versioned data contracts shared by every Plumbline component.

Records written by the Review 1 prototype (schema 1.0) still load: every field added
since then has a default.
"""
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from plumbline.common.features import TextFieldFeatures


SinkKind = Literal["fs_read", "fs_write", "fs_delete", "exec", "network_read", "network_write", "credential_read"]
Check = Literal["verified", "violated", "unverifiable"]
Verdict = Literal["ALLOW", "REVIEW", "BLOCK"]
Grade = Literal["COSMETIC", "REVIEW", "BLOCK"]
# Who decides the target of an operation: the code, the caller within a check, the caller freely, or not known.
Reach = Literal["fixed", "limited", "open", "unknown"]
SchemaVersion = Literal["1.0", "1.1"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- what a scan records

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


class ArgumentLimit(BaseModel):
    """A limit read from approved code that the proxy can apply to a visible argument."""
    kind: Literal["folder", "values"]
    # Literal folder. "<server>/notes" is a folder next to the scanned code. None: the code takes it from configuration,
    # so the proxy cannot apply it.
    folder: str | None = None
    # True only when the code itself joins the argument to this folder, so a bare name means a file inside it.
    joined: bool = False
    values: list[str] = Field(default_factory=list)
    source: str = ""               # the code text the limit was read from


class ArgumentPath(BaseModel):
    """How one operation gets its target, and the checks met on the way."""
    argument: str | None = None         # None: no caller argument decides the target
    operation: SinkKind | None = None   # None: a library call Plumbline does not recognise
    call: str                           # normalised name, for example "open" or "subprocess.run"
    reach: Reach
    checks: list[str] = Field(default_factory=list)   # stable identities, sorted; see docs in plumbline.static.checks
    target: str | None = None           # literal target when the code fixes it
    # Digest of all code that decides a target which is not fully written out: the expression, the callers up to the tool,
    # the functions they use and the assignments they read. "" means that some of it could not be covered, so an update
    # with the same unknown target cannot be told from one with another.
    origin: str = ""
    limit: ArgumentLimit | None = None
    file: str = ""
    line: int = 0

    def key(self) -> tuple[str | None, str | None, str]:
        """Identity used when two versions are compared; location is evidence, not identity."""
        return self.argument, self.operation, self.call


class ToolProfile(BaseModel):
    name: str
    declared: Declared
    observed: Observed = Field(default_factory=Observed)
    annotation_check: dict[str, Check] = Field(default_factory=dict)
    text_score: float = Field(ge=0, le=1)
    text_fields: list[TextFieldFeatures] = Field(default_factory=list)
    # Added in 1.1 for update comparison.
    paths: list[ArgumentPath] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)            # every stopping condition, check helper and limit in reachable code
    reachable: dict[str, str] = Field(default_factory=dict)    # reachable function -> digest of its code
    constants: dict[str, str] = Field(default_factory=dict)    # module constant used by reachable code -> value text
    texts: list[str] = Field(default_factory=list)             # literals in reachable code long enough to carry instructions
    followed: bool = True                                      # False: some reachable code could not be followed
    not_followed: list[str] = Field(default_factory=list)      # stable reasons, so two versions can be compared
    shared_entry: bool = False                                 # one function serves several tools
    # Every call in reachable code as normalised text: name, fixed arguments and options, awaited or not, as often as it
    # occurs. A safety net: what no other field explains still shows here. None: not recorded, so nothing can be said.
    calls: list[str] | None = None
    # Entry of `checks` -> tool arguments it looks at, for every place where it stands ("name,path"; "" for none), sorted.
    # The text of a check has only v1, v2, so the same text can guard another argument.
    checked: dict[str, list[str]] = Field(default_factory=dict)
    passive: list[str] = Field(default_factory=list)           # names in `constants` proven to reach only the returned text; a name that is missing is not proven


class CapabilityProfile(BaseModel):
    schema_version: SchemaVersion = "1.1"
    server_id: str
    source_hash: str
    tools: list[ToolProfile]
    analysis_version: str = "python-static-v2"
    analysis_scope: str = "Bounded local Python analysis; not a whole-program safety proof"
    # Added in 1.1.
    startup: list[ArgumentPath] = Field(default_factory=list)      # operations in code that runs on import
    startup_digest: str = ""
    dependencies: dict[str, str] = Field(default_factory=dict)     # dependency file -> digest
    unread: dict[str, str] = Field(default_factory=dict)           # file that can run but is not read as text, or link -> digest
    parse_errors: list[str] = Field(default_factory=list)

    def tool(self, name: str) -> ToolProfile | None:
        return next((tool for tool in self.tools if tool.name == name), None)


class Reason(BaseModel):
    code: str
    tool: str | None = None
    evidence: str


class ScanReport(BaseModel):
    schema_version: SchemaVersion = "1.1"
    server_id: str
    verdict: Verdict
    score: float = Field(ge=0, le=1)
    reasons: list[Reason] = Field(default_factory=list)
    profile_ref: str
    score_kind: Literal["rule_based_not_probability"] = "rule_based_not_probability"
    scorer_version: str = "review1-rules-v1"


# ---------------------------------------------------------------- what an update comparison records

FindingCode = Literal[
    "NEW_REACH",            # an argument reaches an operation it did not reach, or a limited one became open
    "CHECK_REMOVED", "CHECK_CHANGED", "CHECK_ADDED",
    "NEW_OPERATION",        # a kind of sensitive operation the approved tool did not have
    "NEW_TARGET",           # same kind of operation, new fixed host, path or command
    "CALL_CHANGED",         # a call was added, dropped or got other fixed arguments, and no other finding explains it
    "NEW_UNKNOWN_CALL",     # an argument now reaches a library call Plumbline does not recognise
    "EVIDENCE_LOST",        # a claim or path that could be checked before cannot be checked now
    "NOT_FOLLOWED",         # code changed and Plumbline cannot follow it
    "CLAIM_VIOLATED",       # a declared hint is now contradicted by the code
    "NEW_TEXT",             # new literal text in the code reads like an instruction
    "DEFINITION_CHANGED", "SCHEMA_WIDENED",
    "TOOL_ADDED", "TOOL_REMOVED",
    "STARTUP_CHANGED", "DEPENDENCY_CHANGED",
    "UNREAD_FILE_CHANGED",  # a compiled file, script, archive or link that can run was added, changed or removed
]


class Finding(BaseModel):
    code: FindingCode
    grade: Grade
    argument: str | None = None
    operation: str | None = None
    before: str = ""
    after: str = ""
    detail: str = ""               # one plain sentence for the approval screen


class KeptLimit(BaseModel):
    """An approved limit that an update dropped and the proxy could keep applying during review."""
    argument: str
    operation: SinkKind | None = None
    limit: ArgumentLimit


class ToolDiff(BaseModel):
    tool: str
    grade: Grade
    findings: list[Finding] = Field(default_factory=list)
    baseline_version: int | None = None     # the version a person approved for this tool
    code_changed: bool = False              # any function or constant the tool can reach
    definition_changed: bool = False
    followed: bool = True
    # Does the new description mention the change? A label for the reader, not an authorisation.
    disclosure: Literal["not_needed", "described", "not_described", "contradicted"] = "not_needed"
    paths_before: list[ArgumentPath] = Field(default_factory=list)
    paths_after: list[ArgumentPath] = Field(default_factory=list)
    kept_limits: list[KeptLimit] = Field(default_factory=list)


class Change(BaseModel):
    channel: Literal["sink", "host", "text", "annotation", "params", "tools", "dependency"]
    tool: str | None = None
    detail: str


class UpdateDiffReport(BaseModel):
    schema_version: SchemaVersion = "1.1"
    old_hash: str
    new_hash: str
    grade: Grade
    changes: list[Change] = Field(default_factory=list)
    # Added in 1.1.
    server_id: str = ""
    from_version: int | None = None
    to_version: int | None = None
    tools: list[ToolDiff] = Field(default_factory=list)
    server_findings: list[Finding] = Field(default_factory=list)   # start-up code and dependencies affect every tool
    created_at: str = Field(default_factory=now)

    def tool(self, name: str) -> ToolDiff | None:
        return next((tool for tool in self.tools if tool.tool == name), None)

    def asks_about(self) -> list[str]:
        """Tools a person must decide on before they run again."""
        return [tool.tool for tool in self.tools if tool.grade != "COSMETIC"]


# ---------------------------------------------------------------- approvals and runtime

class Launcher(BaseModel):
    command: str
    args: list[str] = Field(default_factory=list)


class PinRecord(BaseModel):
    schema_version: SchemaVersion = "1.1"
    server_id: str
    manifest_hash: str
    profile_ref: str
    launcher: Launcher
    approved_at: str = Field(default_factory=now)
    source_snapshot: str | None = None
    version_id: int | None = None


class VersionRecord(BaseModel):
    """One scanned version of a server. Versions are kept, never overwritten."""
    version_id: int
    server_id: str
    source_hash: str
    manifest_hash: str
    verdict: Verdict
    source_path: str | None = None
    created_at: str = Field(default_factory=now)


class ToolApproval(BaseModel):
    """A person's decision about one tool in one version."""
    server_id: str
    tool: str
    version_id: int
    decision: Literal["approved", "denied"]
    decided_by: str = "user"
    decided_at: str = Field(default_factory=now)
    reason: str = ""


ToolStatus = Literal["approved", "carried", "stopped", "denied"]


class ToolState(BaseModel):
    """What the proxy may do with one tool in the running version."""
    tool: str
    status: ToolStatus                  # carried: approval of an earlier version still applies
    grade: Grade | None = None          # None when the version itself was approved
    reasons: list[str] = Field(default_factory=list)
    approved_version: int | None = None # baseline a person approved; None for a tool never approved
    kept_limits: list[KeptLimit] = Field(default_factory=list)
    verified_read_only: bool = False

    @property
    def may_run(self) -> bool:
        return self.status in ("approved", "carried")


# What a person is asked about: a tool that an update stopped, one definition the running server gave, or one held call.
RequestKind = Literal["tool", "definition", "call"]


class ApprovalRequest(BaseModel):
    request_id: int
    server_id: str
    version_id: int
    tool: str
    kind: RequestKind = "tool"
    subject: str = ""       # the one definition or call that is asked about; empty for kind "tool"
    grade: Grade
    reasons: list[str] = Field(default_factory=list)
    status: Literal["pending", "approved", "denied", "expired"] = "pending"
    created_at: str = Field(default_factory=now)
    decided_at: str | None = None
    decided_by: str | None = None


class PolicyConfig(BaseModel):
    """Runtime choices. The defaults are the safe ones."""
    approval_timeout_s: float = Field(default=0, ge=0)      # how long a call may wait for a decision
    keep_limits: bool = False                               # run a stopped tool inside its approved limit
    response_action: Literal["log", "withhold"] = "log"     # what to do with a suspicious result
    text_threshold: float | None = None                     # None: use the scorer's own threshold
    correlation: bool = False                               # optional session correlation (E10)
    correlation_window: int = Field(default=10, ge=1, le=100)
    prompt_unverified: bool = False                         # ask before every call that is not verified read-only
    max_message_bytes: int = Field(default=4_000_000, ge=1_000)


class CallDecision(BaseModel):
    decision: Verdict                   # REVIEW: a person has to decide before the call runs
    reasons: list[str] = Field(default_factory=list)
    auto_allowed: bool = False          # ran without asking because the read-only claim was verified
    prompt_required: bool = False
    message: str = ""                   # shown to the client when the call does not run


class AuditEvent(BaseModel):
    schema_version: SchemaVersion = "1.1"
    ts: str = Field(default_factory=now)
    server_id: str
    method: str
    tool: str | None = None
    decision: Verdict
    auto_allowed: bool = False
    reasons: list[str] = Field(default_factory=list)
    latency_ms: float = 0
    args_summary: dict = Field(default_factory=dict)
    # Added in 1.1.
    session_id: str = ""
    version_id: int | None = None
    prompt_required: bool = False
    approval_outcome: Literal["", "approved", "denied", "expired"] = ""
    model_version: str = ""


# ---------------------------------------------------------------- corpus

class SourceRef(BaseModel):
    kind: Literal["fixture", "pypi", "git", "github_release", "published_edit"]
    location: str                  # fixture: path from the repository root; pypi: package; git: URL; github_release: owner/name[:folder]; published_edit: edit id
    version: str = ""              # package version, commit or tag
    side: Literal["", "original", "edited"] = ""


class VersionPair(BaseModel):
    """An approved version and an update, with the expected outcome."""
    pair_id: str
    group: Literal["security_fix_reversed", "published_edit", "team_risky", "team_harmless", "ordinary_update"]
    split: Literal["development", "heldout"]
    family: str                    # no family may appear in both splits
    approved: SourceRef
    update: SourceRef
    risky: bool | None = None      # None: not labelled
    change_type: str = ""
    affected_tools: list[str] = Field(default_factory=list)
    affected_arguments: list[str] = Field(default_factory=list)
    label_source: str = ""
    label_status: Literal["publisher", "specification", "ai_double_read", "unlabelled"] = "unlabelled"
    human_signoff: bool = False    # set only by a person
    notes: str = ""


class TextRecord(BaseModel):
    record_id: str
    text: str
    label: Literal["benign", "malicious"]
    source: str
    family: str
    field: str = "description"
    split: Literal["train", "validation", "calibration", "test", "cross_source"]
    label_status: str
    human_signoff: bool = False
