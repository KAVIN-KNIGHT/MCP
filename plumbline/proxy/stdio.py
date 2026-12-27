"""Line-oriented JSON-RPC stdio proxy with manifest/source pin checks and list_changed handling."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from plumbline.common.hashing import manifest_hash, source_hash
from plumbline.common.schemas import AuditEvent
from plumbline.store.db import Store


def _error(request_id, message: str) -> str:
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32001, "message": message}},
        separators=(",", ":"),
    ) + "\n"


def run_stdio(command: list[str], server_id: str, store_path: str | Path, input_stream=None, output_stream=None) -> int:
    """Proxy a server. Protocol output goes only to output_stream, diagnostics to stderr."""
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    store = Store(store_path)
    pin_data = store.get_pin(server_id)
    if not pin_data:
        raise ValueError(f"No pin for {server_id}; run plumbline pin first")
    pin, pinned_manifest = pin_data
    pinned_tools = {tool["name"]: tool for tool in pinned_manifest}

    # Pre-launch code-only Rug Pull check against pinned source_hash
    if pin.source_snapshot and command:
        candidate = Path(command[-1])
        if candidate.is_dir():
            actual_source = source_hash(candidate)
            if actual_source != pin.source_snapshot:
                store.add_event(
                    AuditEvent(
                        server_id=server_id,
                        method="startup/source_check",
                        decision="BLOCK",
                        auto_allowed=False,
                        reasons=["SOURCE_DRIFT"],
                        args_summary={"pinned_source": pin.source_snapshot, "actual_source": actual_source},
                    )
                )
                print(f"[{server_id}] Blocked: source_hash drift detected", file=sys.stderr)
                return 2

    profile = store.get_profile(server_id)
    verified_readonly = {
        tool.name
        for tool in (profile.tools if profile else [])
        if tool.declared.annotations.get("readOnlyHint") is True
        and tool.annotation_check.get("readOnlyHint") == "verified"
    }

    child = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    pending_list_ids: set[str] = set()
    drifted_tools: set[str] = set()
    manifest_seen = threading.Event()
    io_lock = threading.Lock()
    pending_lock = threading.Lock()

    def emit(line: str):
        with io_lock:
            output_stream.write(line)
            output_stream.flush()

    def from_server():
        for line in child.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                print("Malformed server JSON-RPC line dropped", file=sys.stderr)
                continue
            if not isinstance(message, dict):
                print("Non-object server JSON-RPC message dropped", file=sys.stderr)
                continue
            if message.get("method") == "notifications/tools/list_changed":
                manifest_seen.clear()
                store.add_event(
                    AuditEvent(
                        server_id=server_id,
                        method="notifications/tools/list_changed",
                        decision="REVIEW",
                        auto_allowed=False,
                        reasons=["TOOLS_LIST_CHANGED"],
                    )
                )
            with pending_lock:
                is_list_response = "id" in message and str(message["id"]) in pending_list_ids
                if is_list_response:
                    pending_list_ids.discard(str(message["id"]))
            if is_list_response:
                result = message.get("result")
                tools = result.get("tools") if isinstance(result, dict) else None
                if isinstance(tools, list) and all(isinstance(tool, dict) and isinstance(tool.get("name"), str) for tool in tools):
                    actual_hash = manifest_hash(tools)
                    if actual_hash != pin.manifest_hash:
                        current = {tool["name"]: tool for tool in tools}
                        drifted_tools.update(
                            name
                            for name in set(current) | set(pinned_tools)
                            if current.get(name) != pinned_tools.get(name)
                        )
                        store.add_event(
                            AuditEvent(
                                server_id=server_id,
                                method="tools/list",
                                decision="BLOCK",
                                reasons=["MANIFEST_DRIFT"],
                                args_summary={"pinned_hash": pin.manifest_hash, "actual_hash": actual_hash},
                            )
                        )
                    else:
                        drifted_tools.clear()
                        store.add_event(AuditEvent(server_id=server_id, method="tools/list", decision="ALLOW", reasons=["PIN_MATCH"]))
                else:
                    drifted_tools.update(pinned_tools)
                    store.add_event(AuditEvent(server_id=server_id, method="tools/list", decision="BLOCK", reasons=["INVALID_MANIFEST_RESPONSE"]))
                manifest_seen.set()
            emit(line)

    def from_client():
        try:
            for line in input_stream:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    emit(_error(None, "Malformed JSON-RPC request"))
                    continue
                if not isinstance(message, dict):
                    emit(_error(None, "JSON-RPC request must be an object"))
                    continue
                method = message.get("method")
                if method == "tools/list":
                    with pending_lock:
                        pending_list_ids.add(str(message.get("id")))
                if method == "tools/call":
                    start = time.perf_counter()
                    params = message.get("params")
                    params = params if isinstance(params, dict) else {}
                    name = params.get("name")
                    name = name if isinstance(name, str) else None
                    auto_allowed = False
                    if not manifest_seen.is_set():
                        emit(_error(message.get("id"), "Call blocked until tools/list verifies the pin"))
                        decision, reasons = "BLOCK", ["PIN_NOT_VERIFIED"]
                    elif name not in pinned_tools or name in drifted_tools:
                        emit(_error(message.get("id"), "Changed or unpinned tool quarantined"))
                        decision, reasons = "BLOCK", ["MANIFEST_DRIFT"]
                    else:
                        child.stdin.write(line)
                        child.stdin.flush()
                        auto_allowed = name in verified_readonly
                        decision, reasons = (
                            ("ALLOW", ["PIN_MATCH", "VERIFIED_READONLY"])
                            if auto_allowed
                            else ("ALLOW", ["PIN_MATCH"])
                        )
                    store.add_event(
                        AuditEvent(
                            server_id=server_id,
                            method=method,
                            tool=name,
                            decision=decision,
                            auto_allowed=auto_allowed,
                            reasons=reasons,
                            latency_ms=(time.perf_counter() - start) * 1000,
                        )
                    )
                    continue
                child.stdin.write(line)
                child.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            child.stdin.close()

    def stderr_pump():
        for line in child.stderr:
            print(f"[{server_id}] {line.rstrip()}", file=sys.stderr)

    threads = [
        threading.Thread(target=from_server, daemon=True),
        threading.Thread(target=stderr_pump, daemon=True),
    ]
    for thread in threads:
        thread.start()
    from_client()
    child.wait(timeout=10)
    threads[0].join(timeout=2)
    return child.returncode
