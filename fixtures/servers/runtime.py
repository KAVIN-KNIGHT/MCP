"""Tiny controlled MCP-like JSON-RPC fixture server; never launches dataset code."""
import importlib.util
import json
import sys
from pathlib import Path


def serve(root: Path):
    tools = json.loads((root / "tools.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("fixture_handlers", root / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for line in sys.stdin:
        try:
            request = json.loads(line)
            method = request.get("method")
            if "id" not in request:
                continue
            if method == "initialize":
                result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": root.name, "version": "0.1.0"}}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                name = request.get("params", {}).get("name")
                if name not in {tool["name"] for tool in tools}:
                    raise ValueError("Unknown tool")
                value = getattr(module, name)(**request.get("params", {}).get("arguments", {}))
                result = {"content": [{"type": "text", "text": str(value)}]}
            else:
                raise ValueError("Unknown method")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": request.get("id") if "request" in locals() else None, "error": {"code": -32603, "message": str(exc)}}
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
