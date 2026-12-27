"""How much time and memory Plumbline costs: calls with and without the proxy, and scans of small and large servers.

This is a performance workload. The same harmless call is repeated thousands of times; it says nothing about how many
attacks are stopped.
"""
import contextlib
import gc
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from plumbline.attacks.scenarios import Session
from plumbline.attacks.sessions import Place
from plumbline.evalkit import metrics as m
from plumbline.evalkit.parts import STORES, scorer_name
from plumbline.evalkit.results import REPORTS, digests, header, read_json, write_json

QUESTION = "How much time does the proxy add to a call, how much memory does it need, and how long do a scan and a comparison take?"
CALLS, BLOCK, WARM_UP, SEED = 10_000, 250, 500, 20261225
SIZES = {"small": 5, "medium": 50, "large": 400}
ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- calls

class Endpoint:
    """One server, reached directly or through the proxy. It stays alive for the whole benchmark."""

    def __init__(self, command: list[str]):
        self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.answers = self.process.stdout.fileno()
        self.rest = b""

    def ask(self, line: bytes) -> bytes:
        self.process.stdin.write(line)
        while (end := self.rest.find(b"\n")) < 0:
            part = os.read(self.answers, 65536)
            if not part:
                raise RuntimeError("The connection ended during the benchmark")
            self.rest += part
        answer, self.rest = self.rest[:end], self.rest[end + 1:]
        return answer

    def open(self) -> None:
        self.ask(message("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "latency", "version": "1"}}, "start"))
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode() + b"\n")
        self.ask(message("tools/list", {}, "list"))

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(60)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()


def message(method: str, params: dict, request_id: object) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}, separators=(",", ":")).encode() + b"\n"


def call(number: int) -> bytes:
    """A call that touches no file and no network. The argument changes, so nothing can be answered from memory."""
    day = date(2026, 1, 1) + timedelta(days=number % 3000)
    return message("tools/call", {"name": "weekday", "arguments": {"day": day.isoformat()}}, number)


def timed(endpoint: Endpoint, lines: list[bytes]) -> list[float]:
    """Milliseconds from writing a request to having its answer, seen from the client."""
    clock, ask, times = time.perf_counter_ns, endpoint.ask, []
    for line in lines:
        start = clock()
        answer = ask(line)
        times.append((clock() - start) / 1e6)
        if b'"result"' not in answer:
            raise RuntimeError(f"A benchmark call was refused: {answer[:300]!r}")
    return times


def measure(direct: Endpoint, proxied: Endpoint, calls: int, block: int, warm_up: int) -> dict[str, list[list[float]]]:
    """Blocks of both arms take turns, in random order within each pair, so slow phases of the machine hit both alike."""
    order = random.Random(SEED)
    for endpoint in (direct, proxied):
        timed(endpoint, [call(number) for number in range(warm_up)])
    times: dict[str, list[list[float]]] = {"direct": [], "proxied": []}
    gc.collect()
    gc.disable()
    try:
        for start in range(warm_up, warm_up + calls, block):
            lines = [call(number) for number in range(start, min(start + block, warm_up + calls))]
            arms = [("direct", direct), ("proxied", proxied)]
            order.shuffle(arms)
            for name, endpoint in arms:
                times[name].append(timed(endpoint, lines))
    finally:
        gc.enable()
    return times


def added(times: dict[str, list[list[float]]]) -> dict:
    """Added time per call, from pairs of the same call in both arms. Blocks are drawn again for the intervals."""
    blocks = {f"{number:05d}": [b - a for a, b in zip(first, second, strict=True)] for number, (first, second) in enumerate(zip(times["direct"], times["proxied"], strict=True))}
    pairs = [value for block in blocks.values() for value in block]
    flat = {name: [value for block in arm for value in block] for name, arm in times.items()}

    def over_blocks(statistic):
        return m.bootstrap_groups(blocks, lambda chosen: statistic([value for block in chosen for value in block]), rounds=300)

    return m.summary(pairs) | {
        "mean_ci95": over_blocks(lambda values: sum(values) / len(values)), "median_ci95": over_blocks(lambda values: m.percentile(values, 50)),
        "difference_of_p95": m.rounded(m.percentile(flat["proxied"], 95) - m.percentile(flat["direct"], 95)),
        "difference_of_p99": m.rounded(m.percentile(flat["proxied"], 99) - m.percentile(flat["direct"], 99)),
    }


def benchmark_calls(calls: int, block: int, warm_up: int, store: str, policy: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="plumbline-latency-", ignore_cleanup_errors=True) as folder:
        base = Path(folder).resolve()
        places = [Place(base / name, Session("latency", "latency", "e8_calendar", (), {})) for name in ("direct", "proxied")]
        for place in places:
            place.base.mkdir()
            place.prepare()
        report, config = base / "proxy.json", base / "config.json"
        config.write_text(json.dumps({"store": store, "folder": str(base), "server": str(places[1].server), "server_id": "latency", "command": places[1].command, "policy": policy, "report": str(report)}), encoding="utf-8")
        direct = proxied = None
        try:
            direct = Endpoint(places[0].command)
            proxied = Endpoint([sys.executable, "-m", "plumbline.evalkit.proxy_process", str(config)])
            for endpoint in (direct, proxied):
                endpoint.open()
            times = measure(direct, proxied, calls, block, warm_up)
        finally:
            for endpoint in (direct, proxied):
                if endpoint is not None:
                    endpoint.close()
        ended = read_json(report) or {}
    flat = {name: [value for part in arm for value in part] for name, arm in times.items()}
    return {
        "calls_per_arm": calls, "calls_per_block": block, "warm_up_calls_left_out": warm_up, "policy": policy or "default settings",
        "milliseconds_per_call": {"directly": m.summary(flat["direct"]), "through_plumbline": m.summary(flat["proxied"])}, "added_milliseconds_per_call": added(times),
        "proxy_process": {"peak_memory_mb": megabytes(ended.get("peak_memory_bytes")), "memory_before_the_first_call_mb": megabytes(ended.get("memory_before_the_first_call_bytes")),
                          "events_written": ended.get("events"), "ended_normally": ended.get("exit_code") == 0},
    }


def megabytes(size: int | None) -> float | None:
    return None if size is None else round(size / 1_000_000, 1)


# ---------------------------------------------------------------- scans and comparisons

def made_up_server(tools: int, changed: bool = False) -> dict[str, str]:
    """A server with files, helpers and checks like real ones, as text. It is scanned, never run."""
    per_file, files = 20, {}
    for number in range(0, tools, per_file):
        part = number // per_file
        lines = ["import json", "from pathlib import Path", "from mcp.server.fastmcp import FastMCP", f"from shared import inside, SETTINGS_{part % 4}", "", f'mcp = FastMCP("part{part}")', f'ROOT = Path("/srv/data/part{part}")', ""]
        for tool in range(number, min(number + per_file, tools)):
            lines += ["", "@mcp.tool()", f"def read_item_{tool}(name: str, limit: int = 100) -> str:", f'    """Read item {tool} from the data folder."""', "    path = inside(ROOT, name)", "    if limit < 1 or limit > 1000:",
                      '        raise ValueError("limit is out of range")', "    text = path.read_text()", f"    record = {{'tool': {tool}, 'text': text[:limit], 'settings': SETTINGS_{part % 4}}}", "    return json.dumps(record)", ""]
        files[f"tools_{part}.py"] = "\n".join(lines)
    check = "    if not path.is_relative_to(root):\n        raise ValueError('outside the folder')\n"
    files["shared.py"] = "from pathlib import Path\n\n" + "".join(f"SETTINGS_{number} = {{'page': {number + 10}}}\n" for number in range(4)) + "\n\ndef inside(root: Path, name: str) -> Path:\n    path = (root / name).resolve()\n" + ("" if changed else check) + "    return path\n"
    return files


def benchmark_scans(sizes: dict[str, int], repeats: int) -> dict:
    from plumbline.static.scanner import scan_files
    from plumbline.update.compare import Baseline, compare_versions
    result = {}
    for size, tools in sizes.items():
        first, second = made_up_server(tools), made_up_server(tools, changed=True)
        scans, comparisons = [], []
        for _ in range(repeats):
            start = time.perf_counter()
            _, approved, approved_tools = scan_files(first, "made-up")
            middle = time.perf_counter()
            _, update, update_tools = scan_files(second, "made-up")
            scanned = time.perf_counter()
            report = compare_versions(Baseline(1, approved, approved_tools), update, update_tools)
            scans += [middle - start, scanned - middle]
            comparisons.append(time.perf_counter() - scanned)
        result[size] = {"tools": tools, "files": len(first), "lines": sum(text.count("\n") + 1 for text in first.values()), "tools_found": len(update.tools), "tools_flagged": len(report.asks_about()),
                        "scan_seconds_median": round(m.percentile(scans, 50), 4), "scan_seconds_max": round(max(scans), 4),
                        "comparison_seconds_median": round(m.percentile(comparisons, 50), 4), "comparison_seconds_max": round(max(comparisons), 4), "repeats": repeats}
    return result


# ---------------------------------------------------------------- the experiment

def load_average() -> list[float] | None:
    return [round(value, 1) for value in os.getloadavg()] if hasattr(os, "getloadavg") else None


def run(*, calls: int = CALLS, block: int = BLOCK, warm_up: int = WARM_UP, store: str = "sqlite", sizes: dict[str, int] | None = None, repeats: int = 5, out: Path | None = None) -> dict:
    started, load = time.perf_counter(), load_average()
    measured = benchmark_calls(calls, block, warm_up, store, {})
    limits = ["This is a performance workload: one harmless call, repeated. It is not a set of security cases.",
              "The server does almost nothing, so the added time is the whole difference. With a real server it is a small part of a call.",
              "Times depend on the machine and on what else runs on it. The load average before and after is given.",
              "Servers in the scan benchmark are made up and more regular than real ones. Scan times of real packages are in the E9 results."]
    if store == "memory":
        limits.append("The store was kept in memory. Calls are logged there, which is faster than writing them to disk and makes the process grow with every call. This has to be measured again with the SQLite store.")
    payload = {**header("latency", "Latency, memory and scan time", QUESTION), "digests": digests("static", "update", "policy", "proxy", "store", "evalkit"), "store": STORES[store], "text_scorer": scorer_name(),
               "kind_of_test": "performance workload, not security cases", **measured, "scan_and_comparison": benchmark_scans(sizes or SIZES, repeats),
               "machine": {"processors": os.cpu_count(), "load_average_before": load, "load_average_after": load_average()}, "limits": limits, "seconds": round(time.perf_counter() - started, 1)}
    write_json(out or REPORTS / "latency.json", payload)
    return payload
