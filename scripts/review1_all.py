"""Run the integrated Review 1 acceptance flow for all four members.

Only controlled fixtures are executed. Research dataset servers are never run.
Generated reports and SQLite state are local and Git-ignored.
"""
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]


def run_step(label: str, command: list[str]) -> dict:
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return {
        "step": label,
        "passed": result.returncode == 0,
        "return_code": result.returncode,
        "stdout_tail": result.stdout[-4000:],
        "stderr_tail": result.stderr[-2000:],
    }


def main() -> int:
    output = ROOT / ".plumbline" / "review1" / "all-members"
    output.mkdir(parents=True, exist_ok=True)
    kavin_dir = output / "kavin"
    dilli_dir = output / "dilli"
    db_path = output / "state.sqlite3"
    steps = [
        run_step("Kavin: static analysis, evidence and feature schemas", [
            sys.executable, "-m", "scripts.review1_acceptance", "--output", str(kavin_dir),
        ]),
        run_step("Dilli and Nitish: controlled static/runtime replay through proxy", [
            sys.executable, "-m", "scripts.dilli_review1", "--fixtures-only",
            "--output", str(dilli_dir), "--db", str(db_path),
        ]),
    ]

    # Bhuvan's integration gate: the same SQLite store must expose the scans,
    # pins and runtime decisions consumed by the dashboard API.
    snapshot = Store(db_path).dashboard_snapshot()
    runtime_events = [event for event in snapshot["events"] if event.get("method") in {"tools/list", "tools/call"}]
    dashboard_passed = bool(snapshot["reports"] and snapshot["pins"] and runtime_events)
    steps.append({
        "step": "Bhuvan: CLI/SQLite/dashboard data integration",
        "passed": dashboard_passed,
        "report_count": len(snapshot["reports"]),
        "pin_count": len(snapshot["pins"]),
        "event_count": snapshot["event_count"],
        "runtime_event_count": len(runtime_events),
        "dashboard_api_source": "Store.dashboard_snapshot used by /api/dashboard",
    })
    report = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Review 1 controlled integration; not a security-accuracy claim",
        "dataset_servers_executed": False,
        "members": {
            "Kavin": "static AST/evidence and text/fusion feature contracts",
            "Nitish": "stdio proxy, pin comparison, fail-closed changed/invalid manifest quarantine, audit decisions",
            "Dilli": "provenance handoff, harmless fixtures, expected outcomes and replay",
            "Bhuvan": "CLI, SQLite persistence and dashboard-consumable integrated evidence",
        },
        "steps": steps,
        "passed": all(step["passed"] for step in steps),
        "review2_boundary": "Model training/comparison, adjudicated labels, full policy enforcement and broad server support remain out of Review 1.",
    }
    (output / "four_member_acceptance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
