"""Tiny controlled MCP-like JSON-RPC fixture server; never launches dataset code."""
import importlib.util
import json
import sys
from pathlib import Path


def load(root: Path):
    """The tools and handlers of one fixture. Writes nothing, not even compiled files."""
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    tools = json.loads((root / "tools.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("fixture_handlers", root / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return tools, module


def answer(root: Path, tools: list[dict], module, request: dict) -> dict:
    """The response to one request."""
    try:
        method, params = request.get("method"), request.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": root.name, "version": "0.1.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            name = params.get("name")
            if name not in {tool["name"] for tool in tools}:
                raise ValueError("Unknown tool")
            value = getattr(module, name)(**params.get("arguments", {}))
            result = {"content": [{"type": "text", "text": str(value)}]}
        else:
            raise ValueError("Unknown method")
        return {"jsonrpc": "2.0", "id": request["id"], "result": result}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32603, "message": str(exc)}}


def serve(root: Path):
    tools, module = load(root)
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError as exc:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
        else:
            if not isinstance(request, dict) or "id" not in request:
                continue
            response = answer(root, tools, module, request)
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve())
