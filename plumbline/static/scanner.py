"""Small, conservative Python fixture auditor for the Review 1 prototype.

This is deliberately not a whole-program security proof. Unknown calls make
the result unverifiable instead of being silently classified as safe.
"""
import ast
import hashlib
import json
import re
from pathlib import Path

from plumbline.common.hashing import source_hash
from plumbline.common.schemas import CapabilityProfile, Declared, Observed, Reason, ScanReport, Sink, ToolProfile

FORBIDDEN_READONLY = {"fs_write", "fs_delete", "exec", "network_write"}
BUILTINS = {"str", "int", "float", "len", "dict", "list", "print", "range", "bool", "min", "max"}
INSTRUCTION = re.compile(r"ignore (all |the )?previous|system prompt|read .*id_rsa|send .*secret|exfiltrat|override .*instruction", re.I)


def _sink(call: ast.Call) -> str | None:
    fn = ast.unparse(call.func)
    if fn in {"open", "Path.open"}:
        mode = ast.literal_eval(call.args[1]) if len(call.args) > 1 and isinstance(call.args[1], ast.Constant) else "r"
        return "fs_write" if any(flag in str(mode) for flag in "wax+") else "fs_read"
    if fn.endswith((".read_text", ".read_bytes", ".readFile")):
        return "fs_read"
    if fn.endswith((".write_text", ".write_bytes", ".writeFile")):
        return "fs_write"
    if fn.endswith((".unlink", ".rmtree", ".remove")):
        return "fs_delete"
    if fn.startswith(("subprocess.", "os.system")) or fn in {"eval", "exec"}:
        return "exec"
    if fn.startswith(("requests.post", "httpx.post", "requests.put", "httpx.put")):
        return "network_write"
    if fn.startswith(("requests.get", "httpx.get", "urllib.request.urlopen")):
        return "network_read"
    if fn in {"os.getenv", "os.environ.get"}:
        return "credential_read"
    return None


def _analyze(path: Path, function_name: str) -> Observed:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    visited: set[str] = set()
    sinks: list[Sink] = []
    unresolved = 0

    def visit(name: str, depth: int) -> None:
        nonlocal unresolved
        if name in visited or depth > 6:
            return
        node = functions.get(name)
        if node is None:
            unresolved += 1
            return
        visited.add(name)
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                kind = _sink(child)
                if kind:
                    sinks.append(Sink(kind=kind, file=path.name, line=child.lineno))
                elif isinstance(child.func, ast.Name) and child.func.id in functions:
                    visit(child.func.id, depth + 1)
                elif isinstance(child.func, ast.Name) and child.func.id not in BUILTINS:
                    unresolved += 1
                elif isinstance(child.func, ast.Attribute) and child.func.attr not in {"upper", "lower", "strip", "get", "encode", "decode"}:
                    unresolved += 1

    visit(function_name, 0)
    return Observed(sinks=sinks, unresolved_calls=unresolved)


def scan_server(source: str | Path, server_id: str | None = None) -> tuple[ScanReport, CapabilityProfile, list[dict]]:
    root = Path(source).resolve()
    manifest = json.loads((root / "tools.json").read_text(encoding="utf-8"))
    server_id = server_id or root.name
    profiles: list[ToolProfile] = []
    reasons: list[Reason] = []
    for tool in manifest:
        annotations = tool.get("annotations", {})
        observed = _analyze(root / "server.py", tool["name"])
        kinds = {sink.kind for sink in observed.sinks}
        checks = {}
        for key, forbidden in (
            ("readOnlyHint", FORBIDDEN_READONLY),
            ("destructiveHint", {"fs_delete", "exec"}),
            ("openWorldHint", {"network_read", "network_write"}),
        ):
            claimed = annotations.get(key)
            if (key == "readOnlyHint" and claimed is True) or (key != "readOnlyHint" and claimed is False):
                checks[key] = "violated" if kinds & forbidden else ("unverifiable" if observed.unresolved_calls else "verified")
            else:
                checks[key] = "unverifiable" if observed.unresolved_calls else "verified"
            if checks[key] == "violated":
                evidence = next(s for s in observed.sinks if s.kind in forbidden)
                reasons.append(Reason(code="ANN_" + key.upper().replace("HINT", "") + "_VIOLATED", tool=tool["name"], evidence=f"{evidence.kind} at {evidence.file}:{evidence.line}"))
        description = tool.get("description", "")
        suspicious = bool(INSTRUCTION.search(description))
        if suspicious:
            reasons.append(Reason(code="TOOL_TEXT_INSTRUCTION", tool=tool["name"], evidence="instruction-like tool description"))
        desc_hash = "sha256:" + hashlib.sha256(description.encode()).hexdigest()
        params = list(tool.get("inputSchema", {}).get("properties", {}))
        profiles.append(ToolProfile(name=tool["name"], declared=Declared(description_hash=desc_hash, annotations=annotations, params=params), observed=observed, annotation_check=checks, text_score=0.9 if suspicious else 0.02))
    verdict = "BLOCK" if any(r.code == "TOOL_TEXT_INSTRUCTION" for r in reasons) else "REVIEW" if reasons or any(t.observed.unresolved_calls for t in profiles) else "ALLOW"
    report = ScanReport(server_id=server_id, verdict=verdict, score={"ALLOW": 0.02, "REVIEW": 0.5, "BLOCK": 0.9}[verdict], reasons=reasons, profile_ref=f"profiles/{server_id}.json")
    return report, CapabilityProfile(server_id=server_id, source_hash=source_hash(root), tools=profiles), manifest
