"""Scan one server version: find its tools, record what each can do, and check that its claims match the code.

The result is evidence within the analysed code, not a proof about the whole program.
"""
import gc
import json
from pathlib import Path

from plumbline.common.hashing import files_hash, source_hash, text_hash, unread_files
from plumbline.common.schemas import ArgumentPath, CapabilityProfile, Declared, Reason, ScanReport, ToolProfile
from plumbline.static.discover import Tool, original, wrapped
from plumbline.static.profile import Collected, checks_of, observed_of, paths_of, printable, reachable_of
from plumbline.static.reach import Analyzer
from plumbline.static.source import read_folder
from plumbline.static.startup import Startup, dependencies, serving_modules
from plumbline.static.text_score import tool_text_fields

RULES = {
    "readOnlyHint": {"fs_write", "fs_delete", "exec", "network_write"},
    "destructiveHint": {"fs_write", "fs_delete", "exec"},
    "openWorldHint": {"network_read", "network_write"},
}
DEFAULT_HINTS = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}
STARTUP_ALERTS = ("fs_write", "fs_delete", "exec", "network_write")
SCORES = {"ALLOW": 0.02, "REVIEW": 0.5, "BLOCK": 0.9}


def scan_server(source: str | Path, server_id: str | None = None) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
    root = Path(source).resolve()
    if not root.is_dir():
        raise ValueError("Supply a local Python server directory")
    for _ in range(3):                                          # the folder must not change while it is read
        before = source_hash(root)
        files, problems = read_folder(root)
        unread = unread_files(root)
        if source_hash(root) == before:
            break
    else:
        raise ValueError("The server's folder keeps changing while it is read. Scan it when nothing writes to it")
    report, profile, manifest = _scan(files, server_id or root.name, problems)
    profile.source_hash, profile.unread = before, {printable(name): digest for name, digest in unread.items()}
    if unread:
        shown = ", ".join(list(unread)[:5]) + (f" and {len(unread) - 5} more" if len(unread) > 5 else "")
        report.reasons.append(Reason(code="FILES_NOT_READ", evidence=f"{len(unread)} file{'s' if len(unread) > 1 else ''} can run or stand for code but cannot be read as text: {printable(shown)}"))
        if report.verdict == "ALLOW":
            report.verdict, report.score = "REVIEW", SCORES["REVIEW"]
    return report, profile, manifest


def scan_files(files: dict[str, str], server_id: str) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
    """The same scan for a server held in memory, for example one read from an archive."""
    return _scan(files, server_id, [])


def _scan(files: dict[str, str], server_id: str, problems: list[str]) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
    collecting = gc.isenabled()
    gc.disable()                                                # many small objects that all stay alive until the end
    try:
        return _Scan(files, server_id, problems).result()
    finally:
        if collecting:
            gc.enable()


class _Scan:
    def __init__(self, files: dict[str, str], server_id: str, problems: list[str]):
        self.files, self.server_id = files, server_id
        self.analyzer = Analyzer(files=files)
        self.errors = [*problems, *self.analyzer.parse_errors]
        self.reasons: list[Reason] = []

    def result(self) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
        analyzer = self.analyzer
        written = _printable(self._static_manifest())
        manifest = written if written is not None and not analyzer.tools else None        # registrations in the code come first
        if written is not None and manifest is None:
            self._compare_definitions(written)
        if manifest is not None:
            tools = [analyzer.tool_for(f"server.{tool['name']}", tool["name"]) or Tool(tool["name"]) for tool in manifest]
        else:
            tools = analyzer.tools
            manifest = [self._definition(tool) for tool in tools]
        homes = [tool.module for tool in tools if tool.module is not None]
        modules = serving_modules(analyzer.flow, homes or list(analyzer.program.modules.values()))
        analyzer.origins.serving = set(modules)
        analyzer.origins.handlers = {function for tool in tools for value in (*tool.handlers, *tool.dispatchers) if (function := original(value)) is not None}
        followed = [analyzer.follow(tool) if any(original(value) for value in (*tool.handlers, *tool.dispatchers)) else None for tool in tools]
        analyzer.origins.complete = all(found is not None and not found.problems for found in followed)
        for found in filter(None, followed):
            analyzer.origins.used_by_tools.update(found.functions)
            for function, calls in found.edges.items():
                analyzer.origins.observed.setdefault(function, {}).update(calls)
        profiles = [self._profile(tool, definition, found) for tool, definition, found in zip(tools, manifest, followed)]
        operations, digest, limits, hidden = Startup(analyzer.flow, analyzer.digests, analyzer.names, modules, analyzer.discovery, {function for tool in tools for value in (*tool.handlers, *tool.dispatchers) for function in wrapped(value)}, self.files,
                                                      {function for tool in tools for value in tool.dispatchers for function in wrapped(value)}).result()
        if hidden:
            self.reasons.append(Reason(code="STARTUP_NOT_FOLLOWED", evidence="; ".join(hidden[:10])))
            operations += [ArgumentPath(call=reason, reach="unknown") for reason in hidden]        # a new one is a new step when the server starts
        for path in operations:
            if path.operation in STARTUP_ALERTS:
                self.reasons.append(Reason(code="STARTUP_OPERATION", evidence=f"{path.operation} by {path.call} at {path.file}:{path.line}, when the server starts"))
        if not tools:
            self.reasons.append(Reason(code="NO_TOOLS_FOUND", evidence="No tool registration was recognised in this folder"))
        self.reasons += [Reason(code="SOURCE_NOT_READ", evidence=error) for error in self.errors]
        verdict = "BLOCK" if any(reason.code == "TOOL_TEXT_INSTRUCTION" for reason in self.reasons) else "REVIEW" if self.reasons else "ALLOW"
        report = ScanReport(server_id=self.server_id, verdict=verdict, score=SCORES[verdict], reasons=self.reasons, profile_ref=f"profiles/{self.server_id}.json")
        profile = CapabilityProfile(server_id=self.server_id, source_hash=files_hash(self.files), tools=profiles, startup=operations, startup_digest=digest,
                                    dependencies=dependencies(self.files), parse_errors=[*self.errors, *analyzer.discovery.issues, *limits])
        return report, profile, manifest

    def _static_manifest(self) -> list[dict] | None:
        """Definitions kept in a tools.json next to server.py, as our own fixtures do."""
        try:
            found = json.loads(self.files["tools.json"].lstrip("\ufeff")) if "tools.json" in self.files else None
        except ValueError:
            self.errors.append("SOURCE_PARSE: tools.json: not valid JSON")
            return None
        found = found.get("tools") if isinstance(found, dict) else found
        if not isinstance(found, list) or not found or not all(isinstance(tool, dict) and isinstance(tool.get("name"), str) for tool in found) or "server.py" not in self.files:
            return None
        return list({tool["name"]: tool for tool in reversed(found)}.values())[::-1]

    def _compare_definitions(self, written: list[dict]) -> None:
        """tools.json next to code that registers its tools itself: the code decides, and a difference is reported."""
        code = {tool.name: tool.description.strip() for tool in self.analyzer.tools}
        file = {tool["name"]: str(tool.get("description") or "").strip() for tool in written}
        odd = sorted(name for name in {*code, *file} if name not in code or name not in file or (code[name] != file[name] and code[name] and file[name]))
        if odd:
            self.reasons.append(Reason(code="TOOLS_FILE_DIFFERS", evidence=f"tools.json and the code describe different tools: {', '.join(odd[:10])}. The code was scanned"))

    @staticmethod
    def _definition(tool: Tool) -> dict:
        return _printable({"name": tool.name, "description": tool.description, "inputSchema": tool.schema or {"type": "object", "properties": {}}, "annotations": tool.annotations})

    # ------------------------------------------------------------ one tool

    def _profile(self, tool: Tool, definition: dict, found: Collected | None) -> ToolProfile:
        analyzer = self.analyzer
        annotations = definition.get("annotations") if isinstance(definition.get("annotations"), dict) else {}
        effective = {**DEFAULT_HINTS, **{key: value for key, value in annotations.items() if isinstance(value, bool)}}
        schema = definition.get("inputSchema") if isinstance(definition.get("inputSchema"), dict) else {}
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        problems = analyzer.reasons(found.problems if found else [f"HANDLER_NOT_FOUND {tool.name}: no function was found that serves this tool"], tool.module)
        served = {original(dispatcher) for dispatcher in tool.dispatchers}
        checks, constants, texts, reachable, checked = self._recorded(tool, found, served, problems) if found else ([], {}, [], {}, {})
        observed = observed_of(found) if found else observed_of(Collected({}, {}, [], [], [], problems))
        observed.unresolved_evidence = [*self.errors, *observed.unresolved_evidence]
        observed.unresolved_calls = len(observed.unresolved_evidence)
        fields = tool_text_fields(definition)
        return ToolProfile(
            name=definition["name"], declared=Declared(description_hash=text_hash(definition.get("description") or ""), annotations=effective, params=list(properties)), observed=observed,
            annotation_check=self._claims(tool.name, effective, observed), text_score=max(field.rule_score for field in self._texts(tool.name, fields)), text_fields=fields,
            paths=paths_of(found, analyzer.origins) if found else [], checks=checks, checked=checked, reachable=reachable, constants=constants, texts=texts,
            calls=analyzer.calls(found) if found else None, followed=not problems, not_followed=problems, shared_entry=bool(served))

    def _recorded(self, tool: Tool, found: Collected, served: set, problems: list[str]) -> tuple:
        """Checks, constants, texts and digests. A failure is a reason to ask, never a record that looks complete."""
        analyzer, reachable = self.analyzer, {}
        try:
            reachable = reachable_of(found, analyzer.digests, tool.name, served)
            own = {function for value in (*tool.handlers, *tool.dispatchers) if (function := original(value)) is not None}
            checks, limits, checked = checks_of(found, analyzer.digests, analyzer.checks, own, analyzer.code)
            constants, texts = analyzer.code.gather(found, limits)
            return checks, constants, texts, reachable, checked
        except Exception as error:
            problems += analyzer.reasons([f"ANALYSIS_FAILED {tool.name}: {type(error).__name__}"], tool.module)
            return [], {}, [], reachable, {}

    def _claims(self, name: str, effective: dict[str, bool], observed) -> dict[str, str]:
        """Compare the tool's hints with what its code reaches. Anything unresolved leaves a claim unverifiable."""
        kinds, checks = {sink.kind for sink in observed.sinks}, {}
        for sink in observed.sinks:
            if sink.kind in ("exec", "credential_read"):
                self.reasons.append(Reason(code="SENSITIVE_OPERATION", tool=name, evidence=f"{sink.kind} at {sink.file}:{sink.line}"))
        for hint, forbidden in RULES.items():
            restrictive = effective[hint] is (hint == "readOnlyHint")
            violated = restrictive and bool(kinds & forbidden)
            checks[hint] = "violated" if violated else "unverifiable" if observed.unresolved_calls else "verified"
            if violated:
                evidence = next(sink for sink in observed.sinks if sink.kind in forbidden)
                self.reasons.append(Reason(code=f"ANN_{hint.upper().replace('HINT', '')}_VIOLATED", tool=name, evidence=f"{evidence.kind} at {evidence.file}:{evidence.line}"))
        if observed.unresolved_calls:
            shown = observed.unresolved_evidence[:20]
            more = f"; and {observed.unresolved_calls - 20} more" if observed.unresolved_calls > 20 else ""
            self.reasons.append(Reason(code="UNRESOLVED_CALLS", tool=name, evidence="; ".join(shown) + more))
        return checks

    def _texts(self, name: str, fields: list) -> list:
        for field in fields:
            if field.rule_hits:
                self.reasons.append(Reason(code="TOOL_TEXT_INSTRUCTION", tool=name, evidence=f"{field.field_path}: {', '.join(field.rule_hits)}"))
        return fields


def _printable(value):
    """Definitions with text that can be stored and sent as JSON."""
    if isinstance(value, str):
        return printable(value)
    if isinstance(value, dict):
        return {_printable(key): _printable(item) for key, item in value.items()}
    return [_printable(item) for item in value] if isinstance(value, list) else value
