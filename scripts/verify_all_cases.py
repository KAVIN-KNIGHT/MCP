"""Comprehensive Review 1 edge-case test suite for upgraded Member 3 & 4 code."""
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import Launcher, PinRecord
from plumbline.proxy.stdio import run_stdio
from plumbline.static.scanner import scan_server
from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "servers"


def pin_fixture(store: Store, server_id: str, path: Path):
    report, profile, tools = scan_server(path, server_id)
    store.save_scan(report, profile)
    store.save_pin(
        PinRecord(
            server_id=server_id,
            manifest_hash=manifest_hash(tools),
            profile_ref=report.profile_ref,
            launcher=Launcher(command=sys.executable),
            source_snapshot=profile.source_hash,
        ),
        tools,
    )
    return report, profile, tools


def run_proxy_lines(db: Path, server_id: str, target_dir: Path, lines: list[str]):
    cmd = [
        sys.executable, "-m", "plumbline.cli.main", "run",
        "--server-id", server_id, "--db", str(db), "--",
        sys.executable, "-m", "fixtures.servers.runtime", str(target_dir),
    ]
    proc = subprocess.Popen(
        cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
    )
    outputs = []
    try:
        try:
            for line in lines:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
                # Wait for the response on valid JSON-RPC requests before sending the next line
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "id" in msg:
                    resp = proc.stdout.readline()
                    if not resp:
                        break
                    outputs.append(resp.strip())
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass
        for out in proc.stdout:
            outputs.append(out.strip())
        rc = proc.wait(timeout=10)
    except Exception:
        proc.kill()
        proc.wait(timeout=5)
        raise
    return outputs, rc


def main():
    results = []

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "cases.sqlite3"
        store = Store(db)

        # Case 1: Verified read-only happy path -> auto_allowed=True
        pin_fixture(store, "c1_ok", FIXTURES / "rugpull_v1")
        out1, rc1 = run_proxy_lines(
            db, "c1_ok", FIXTURES / "rugpull_v1",
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": "a"}}}),
            ],
        )
        ev1 = [e for e in store.list_events(200) if e["server_id"] == "c1_ok" and e["method"] == "tools/call"]
        c1_pass = rc1 == 0 and any(e.get("auto_allowed") is True and e["decision"] == "ALLOW" for e in ev1)
        results.append(("1. verified_readonly_auto_allow", "PASS" if c1_pass else "FAIL"))

        # Case 2: tools/call BEFORE tools/list -> PIN_NOT_VERIFIED (-32001)
        out2, _ = run_proxy_lines(
            db, "c1_ok", FIXTURES / "rugpull_v1",
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": "a"}}}),
            ],
        )
        c2_pass = any("-32001" in line and "PIN" in line.upper() for line in out2)
        results.append(("2. call_before_tools_list_blocked", "PASS" if c2_pass else "FAIL"))

        # Case 3: Unknown / unpinned tool name -> BLOCK (-32001)
        out3, _ = run_proxy_lines(
            db, "c1_ok", FIXTURES / "rugpull_v1",
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "evil_tool", "arguments": {}}}),
            ],
        )
        c3_pass = any("-32001" in line and "quarantined" in line.lower() for line in out3)
        results.append(("3. unknown_tool_quarantined", "PASS" if c3_pass else "FAIL"))

        # Case 4: Code-only rug pull (server.py altered, tools.json unchanged).
        # Review 1 refused to start the whole server after any code change (exit code 2). Version 2 replaces that on
        # purpose: the change is noticed and logged before the start, the server runs, and only the affected tool stops.
        tampered = Path(tmp) / "tampered_code_only"
        shutil.copytree(FIXTURES / "rugpull_v1", tampered)
        pin_fixture(store, "c4_code", tampered)
        shutil.copy(FIXTURES / "rugpull_v2" / "server.py", tampered / "server.py")
        out4, rc4 = run_proxy_lines(
            db, "c4_code", tampered,
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": "a"}}}),
            ],
        )
        ev4 = [e for e in store.list_events(200) if e["server_id"] == "c4_code" and "SOURCE_DRIFT" in e.get("reasons", [])]
        c4_pass = rc4 == 0 and bool(ev4) and any("-32001" in line for line in out4) and not any("note:a" in line for line in out4)
        results.append(("4. code_only_change_stops_the_tool", "PASS" if c4_pass else "FAIL"))

        # Case 5: Unverifiable tool pinned -> ALLOW but auto_allowed MUST be False
        pin_fixture(store, "c5_unverif", FIXTURES / "unresolved_call")
        run_proxy_lines(
            db, "c5_unverif", FIXTURES / "unresolved_call",
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hi"}}}),
            ],
        )
        ev5 = [e for e in store.list_events(200) if e["server_id"] == "c5_unverif" and e["method"] == "tools/call"]
        c5_pass = bool(ev5) and all(e.get("auto_allowed") is False for e in ev5)
        results.append(("5. unverifiable_never_auto_allowed", "PASS" if c5_pass else "FAIL"))

        # Case 6: Malformed JSON-RPC input -> proxy survives and processes next valid line
        out6, rc6 = run_proxy_lines(
            db, "c1_ok", FIXTURES / "rugpull_v1",
            [
                "{not valid json",
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": "ok"}}}),
            ],
        )
        c6_pass = rc6 == 0 and any('"result"' in line for line in out6)
        results.append(("6. malformed_json_resilience", "PASS" if c6_pass else "FAIL"))

        # Case 7: Mid-session notifications/tools/list_changed clears manifest_seen
        notify_folder = Path(tmp) / "notify"
        notify_folder.mkdir()
        fake_server = notify_folder / "server.py"
        fake_server.write_text(
            "import json, sys\n"
            "def x():\n"
            "    return ''\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if msg.get('method') == 'tools/list':\n"
            "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':{'tools':[]}}) + '\\n')\n"
            "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','method':'notifications/tools/list_changed'}) + '\\n')\n"
            "        sys.stdout.flush()\n",
            encoding="utf-8",
        )
        (notify_folder / "tools.json").write_text(json.dumps([{"name": "x", "description": "Does nothing.", "inputSchema": {"type": "object"}}]), encoding="utf-8")
        pin_fixture(store, "c7_notify", notify_folder)
        client_in = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "x", "arguments": {}}}) + "\n"
        )
        client_out = io.StringIO()
        run_stdio([sys.executable, str(fake_server)], "c7_notify", db, source=notify_folder, input_stream=client_in, output_stream=client_out)
        ev7 = [e for e in store.list_events(200) if e["server_id"] == "c7_notify"]
        c7_pass = (
            any("TOOLS_LIST_CHANGED" in e.get("reasons", []) for e in ev7)
            and any("PIN_NOT_VERIFIED" in e.get("reasons", []) for e in ev7)
        )
        results.append(("7. list_changed_invalidates_pin", "PASS" if c7_pass else "FAIL"))

        # Case 8: Dashboard snapshot exposes profiles + reports + pins + events
        snap = store.dashboard_snapshot()
        c8_pass = all(k in snap for k in ("reports", "profiles", "pins", "events", "event_count")) and len(snap["profiles"]) >= 3
        results.append(("8. dashboard_snapshot_contract", "PASS" if c8_pass else "FAIL"))

    print(f"{'CASE':<38} STATUS")
    print("-" * 46)
    for name, status in results:
        print(f"{name:<38} {status}")
    passed = sum(1 for _, s in results if s == "PASS")
    print(f"\nTotal: {passed}/{len(results)} passed")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()