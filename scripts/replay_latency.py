"""Automated Review 1 replay harness with latency summary (median / P95 / max)."""
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import Launcher, PinRecord
from plumbline.static.scanner import scan_server
from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "servers"


def run_case(db: Path, server_id: str, fixture_name: str, calls: int = 1):
    cmd = [
        sys.executable, "-m", "plumbline.cli.main", "run",
        "--server-id", server_id, "--db", str(db), "--",
        sys.executable, "-m", "fixtures.servers.runtime", str(FIXTURES / fixture_name),
    ]
    proc = subprocess.Popen(
        cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
    )
    last = {}
    try:
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n")
            proc.stdin.flush()
            proc.stdout.readline()
            for i in range(calls):
                req = {"jsonrpc": "2.0", "id": i + 2, "method": "tools/call", "params": {"name": "get_note", "arguments": {"key": f"k{i}"}}}
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    break
                last = json.loads(line)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass
        return last, proc.wait(timeout=10)
    except Exception:
        proc.kill()
        proc.wait(timeout=5)
        raise

def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "replay.sqlite3"
        store = Store(db)
        report, profile, tools = scan_server(FIXTURES / "rugpull_v1", "rugpull_demo")
        store.save_scan(report, profile)
        store.save_pin(
            PinRecord(
                server_id="rugpull_demo",
                manifest_hash=manifest_hash(tools),
                profile_ref=report.profile_ref,
                launcher=Launcher(command=sys.executable),
                source_snapshot=profile.source_hash,
            ),
            tools,
        )
        ok_resp, ok_rc = run_case(db, "rugpull_demo", "rugpull_v1", calls=50)
        drift_resp, drift_rc = run_case(db, "rugpull_demo", "rugpull_v2", calls=1)

        events = store.list_events(limit=200)
        call_latencies = [e["latency_ms"] for e in events if e["method"] == "tools/call"]
        # Review 1 refused to start a server whose code had changed (exit code 2). Version 2 replaces that on purpose:
        # the change is logged, the server starts, and the call to the affected tool is refused.
        drift_logged = any("SOURCE_DRIFT" in e["reasons"] for e in events)
        drift_refused = drift_rc == 0 and drift_resp.get("error", {}).get("code") == -32001
        summary = {
            "verified_readonly_calls_50": "PASS" if ok_rc == 0 and "result" in ok_resp else "FAIL",
            "auto_allowed_count": sum(1 for e in events if e.get("auto_allowed")),
            "code_and_manifest_drift_blocked": "PASS" if drift_logged and drift_refused else "FAIL",
            "latency_ms": {
                "samples": len(call_latencies),
                "median": round(statistics.median(call_latencies), 3) if call_latencies else 0,
                "p95": round(sorted(call_latencies)[int(0.95 * len(call_latencies)) - 1], 3) if call_latencies else 0,
                "max": round(max(call_latencies), 3) if call_latencies else 0,
            },
        }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()