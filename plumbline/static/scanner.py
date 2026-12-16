"""Local Python audit: AST evidence, explicit uncertainty and rule-based text.

Supports tools.json fixtures and simple top-level @mcp.tool decorators with
literal metadata. Bounded analysis is not a whole-program safety proof.
"""
import ast
import hashlib
import json
from pathlib import Path

from plumbline.common.hashing import source_hash
from plumbline.common.schemas import CapabilityProfile, Declared, Reason, ScanReport, ToolProfile
from plumbline.static.reach import Analyzer
from plumbline.static.text_score import tool_text_fields

RULES = {
    "readOnlyHint": {"fs_write", "fs_delete", "exec", "network_write"},
    "destructiveHint": {"fs_write", "fs_delete", "exec"},
    "openWorldHint": {"network_read", "network_write"},
}
DEFAULT_HINTS = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}


def _type_schema(annotation):
    name = ast.unparse(annotation) if annotation else ""
    return {"type": {"str": "string", "int": "integer", "float": "number", "bool": "boolean"}.get(name, "string")}


def discover(analyzer: Analyzer) -> tuple[list[dict], dict[str, str], list[str]]:
    tools, handlers, issues = [], {}, []
    for module, (_, tree) in analyzer.modules.items():
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if not ast.unparse(target).endswith(".tool"):
                    continue
                metadata = {}
                if isinstance(decorator, ast.Call):
                    for kw in decorator.keywords:
                        if kw.arg in {"name", "description", "annotations"}:
                            try:
                                metadata[kw.arg] = ast.literal_eval(kw.value)
                            except (ValueError, TypeError):
                                issues.append(f"Dynamic {kw.arg} for {module}.{node.name}")
                        elif kw.arg is None:
                            issues.append(f"Dynamic decorator metadata for {module}.{node.name}")
                    if decorator.args:
                        issues.append(f"Positional decorator metadata unsupported for {module}.{node.name}")
                name = metadata.get("name", node.name)
                annotations = metadata.get("annotations", {})
                if not isinstance(name, str) or not isinstance(annotations, dict):
                    raise ValueError("Tool name and annotations must be literal string/dict values")
                if name in handlers:
                    raise ValueError(f"Duplicate discovered tool name: {name}")
                args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
                tools.append({"name": name, "description": metadata.get("description", ast.get_docstring(node) or ""), "inputSchema": {"type": "object", "properties": {arg.arg: _type_schema(arg.annotation) for arg in args}}, "annotations": annotations})
                handlers[name] = f"{module}.{node.name}"
    return tools, handlers, issues


def scan_server(source: str | Path, server_id: str | None = None) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
    root = Path(source).resolve()
    if not root.is_dir():
        raise ValueError("Supply a local Python server directory")
    analyzer = Analyzer(root)
    manifest_path = root / "tools.json"
    issues = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        handlers = {tool["name"]: f"server.{tool['name']}" for tool in manifest}
    else:
        manifest, handlers, issues = discover(analyzer)
    if not isinstance(manifest, list) or not manifest:
        raise ValueError("No supported tools found: use tools.json/server.py or literal @mcp.tool metadata")
    if len({tool["name"] for tool in manifest}) != len(manifest):
        raise ValueError("Duplicate tool names")
    server_id = server_id or root.name
    profiles, reasons = [], []
    for tool in manifest:
        annotations = tool.get("annotations", {})
        if not isinstance(annotations, dict) or any(not isinstance(v, bool) for k, v in annotations.items() if k in DEFAULT_HINTS):
            raise ValueError("MCP annotation hints must be booleans")
        observed = analyzer.analyze(handlers[tool["name"]])
        observed.unresolved_evidence.extend(issues)
        observed.unresolved_calls += len(issues)
        kinds = {sink.kind for sink in observed.sinks}
        for sink in observed.sinks:
            if sink.kind in {"exec", "credential_read"}:
                reasons.append(Reason(code="SENSITIVE_OPERATION", tool=tool["name"], evidence=f"{sink.kind} at {sink.file}:{sink.line}"))
        checks = {}
        effective = {**DEFAULT_HINTS, **annotations}
        for key, forbidden in RULES.items():
            restrictive = effective[key] is (key == "readOnlyHint")
            violation = restrictive and bool(kinds & forbidden)
            checks[key] = "violated" if violation else "unverifiable" if observed.unresolved_calls else "verified"
            if violation:
                evidence = next(s for s in observed.sinks if s.kind in forbidden)
                reasons.append(Reason(code="ANN_" + key.upper().replace("HINT", "") + "_VIOLATED", tool=tool["name"], evidence=f"{evidence.kind} at {evidence.file}:{evidence.line}"))
        if observed.unresolved_calls:
            reasons.append(Reason(code="UNRESOLVED_CALLS", tool=tool["name"], evidence="; ".join(observed.unresolved_evidence)))
        fields = tool_text_fields(tool)
        for field in fields:
            if field.rule_hits:
                reasons.append(Reason(code="TOOL_TEXT_INSTRUCTION", tool=tool["name"], evidence=f"{field.field_path}: {', '.join(field.rule_hits)}"))
        description = tool.get("description", "")
        profiles.append(ToolProfile(name=tool["name"], declared=Declared(description_hash="sha256:" + hashlib.sha256(description.encode()).hexdigest(), annotations=effective, params=list(tool.get("inputSchema", {}).get("properties", {}))), observed=observed, annotation_check=checks, text_score=max(field.rule_score for field in fields), text_fields=fields))
    verdict = "BLOCK" if any(r.code == "TOOL_TEXT_INSTRUCTION" for r in reasons) else "REVIEW" if reasons else "ALLOW"
    report = ScanReport(server_id=server_id, verdict=verdict, score={"ALLOW": 0.02, "REVIEW": 0.5, "BLOCK": 0.9}[verdict], reasons=reasons, profile_ref=f"profiles/{server_id}.json")
    return report, CapabilityProfile(server_id=server_id, source_hash=source_hash(root), tools=profiles), manifest
