"""Canonical MCP manifest hashing. Keep all callers on this implementation."""
import hashlib
import json
from pathlib import Path


MANIFEST_FIELDS = ("name", "description", "inputSchema", "annotations")


def manifest_hash(tools: list[dict]) -> str:
    canonical = [{key: tool[key] for key in MANIFEST_FIELDS if key in tool} for tool in tools]
    canonical.sort(key=lambda tool: tool["name"])
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def source_hash(path: Path) -> str:
    digest = hashlib.sha256()
    files = list(path.rglob("*.py")) + list(path.rglob("tools.json")) if path.is_dir() else [path]
    for file in sorted(files):
        if not file.is_symlink() and not any(part in {"__pycache__", ".venv", "venv", ".git", ".plumbline", "node_modules"} for part in (file.relative_to(path).parts if path.is_dir() else [])):
            digest.update(str(file.relative_to(path) if path.is_dir() else file.name).encode())
            digest.update(file.read_bytes())
    return "sha256:" + digest.hexdigest()
