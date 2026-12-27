"""Shared by the proxy tests: an approved server, a client that talks through real pipes, and real server processes.

Versions, decisions, requests and events go through the real service and the real store in a temporary file. The proxy
gets a service of its own on that file, so a decision reaches it the way it would from another process. What a scan
finds and how an update is graded is set by the test: these tests are about the proxy, not about the analysis.
tests/test_proxy_updates.py uses the real analysis.
"""
import ast
import json
import os
import queue
import shutil
import sys
import threading
import time
from pathlib import Path

from plumbline.common.hashing import source_hash, text_hash
from plumbline.common.schemas import (
    ArgumentLimit, CapabilityProfile, Declared, Finding, KeptLimit, Observed, PolicyConfig, ScanReport, Sink, ToolDiff, ToolProfile, UpdateDiffReport,
)
from plumbline.proxy.stdio import run_stdio
from plumbline.service import PlumblineService
from plumbline.store.db import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "servers"
SERVER = "demo"
WAIT = 8.0
OPERATIONS = {"read_memo": "fs_read", "send_message": "network_write", "read_note": "fs_read"}


def python_path() -> str:
    """Servers are started with -m, so the repository has to be importable wherever the tests are run from."""
    return os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH", "")]))


def copy(name: str, folder: Path, to: str = "server") -> Path:
    """A fixture in a temporary folder. Copying over an earlier one is an update."""
    target = folder / to
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(FIXTURES / name, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def lost_check(tool: str, argument: str = "name", limit: ArgumentLimit | None = None, more: tuple[Finding, ...] = ()) -> ToolDiff:
    """What an update looks like that drops the check on one argument."""
    kept = [KeptLimit(argument=argument, operation="fs_read", limit=limit)] if limit else []
    finding = Finding(code="CHECK_REMOVED", grade="BLOCK", argument=argument, operation="fs_read", detail=f"The approved version checks `{argument}`; the update no longer does.")
    return ToolDiff(tool=tool, grade="BLOCK", findings=[finding, *more], code_changed=True, kept_limits=kept)


def lost_evidence(tool: str) -> ToolDiff:
    return ToolDiff(tool=tool, grade="REVIEW", findings=[Finding(code="EVIDENCE_LOST", grade="REVIEW", detail="This can no longer be checked.")], code_changed=True, followed=False)


class Setup:
    def __init__(self, folder: Path):
        self.path = folder / "plumbline.sqlite3"
        self.store = Store(self.path)
        self.diffs: dict[str, ToolDiff] = {}
        self.server_findings: list[Finding] = []
        self.unverified: set[str] = set()
        self.scans = 0
        self.service = PlumblineService(self.store, scan=self.scan, compare=self.compare)

    def service_for_proxy(self) -> PlumblineService:
        return PlumblineService(Store(self.path), scan=self.scan, compare=self.compare)

    # ------------------------------------------------------------ what the analysis would say

    def scan(self, source, server_id=None):
        self.scans += 1
        root = Path(source)
        tree = ast.parse((root / "server.py").read_text(encoding="utf-8"))
        bodies = {node.name: text_hash(ast.unparse(node)) for node in tree.body if isinstance(node, ast.FunctionDef)}
        manifest = json.loads((root / "tools.json").read_text(encoding="utf-8"))
        tools = []
        for tool in manifest:
            name, hints = tool["name"], tool.get("annotations", {})
            kind = OPERATIONS.get(name)
            claim = "verified" if hints.get("readOnlyHint") and name not in self.unverified else "unverifiable"
            tools.append(ToolProfile(
                name=name, declared=Declared(description_hash=text_hash(tool["description"]), annotations=hints, params=list(tool["inputSchema"].get("properties", {}))),
                observed=Observed(sinks=[Sink(kind=kind, file="server.py", line=1)] if kind else []), annotation_check={"readOnlyHint": claim}, text_score=0.02,
                reachable={f"server.{name}": bodies.get(name, "")}))
        profile = CapabilityProfile(server_id=server_id or SERVER, source_hash=source_hash(root), tools=tools)
        return ScanReport(server_id=profile.server_id, verdict="ALLOW", score=0.02, profile_ref=""), profile, manifest

    def compare(self, baselines, server_baseline, update, manifest, *, to_version=None, text_scorer=None):
        tools = []
        for tool in update.tools:
            base = baselines.get(tool.name)
            if tool.name in self.diffs:
                tools.append(self.diffs[tool.name].model_copy(update={"baseline_version": base.version_id if base else None}))
            elif base is None:
                tools.append(ToolDiff(tool=tool.name, grade="REVIEW", findings=[Finding(code="TOOL_ADDED", grade="REVIEW", detail="This tool is new.")]))
            else:
                tools.append(ToolDiff(tool=tool.name, grade="COSMETIC", baseline_version=base.version_id))
        grade = "BLOCK" if any(tool.grade == "BLOCK" for tool in tools) else "REVIEW" if any(tool.grade == "REVIEW" for tool in tools) or self.server_findings else "COSMETIC"
        return UpdateDiffReport(old_hash=server_baseline.profile.source_hash, new_hash=update.source_hash, grade=grade, server_id=update.server_id,
                                from_version=server_baseline.version_id, to_version=to_version, tools=tools, server_findings=self.server_findings)

    # ------------------------------------------------------------ what a person does

    def approve(self, folder: Path, tools: list[str] | None = None) -> int:
        record, _, _ = self.service.register(folder, SERVER)
        self.service.approve_version(SERVER, record.version_id, tools)
        return record.version_id

    def decide(self, tool: str, decision: str, version_id: int | None = None) -> None:
        self.service.decide(SERVER, version_id or self.store.latest_version(SERVER).version_id, tool, decision)

    def say_yes(self, request_id: int, decision: str = "approved") -> None:
        """Answer exactly this question."""
        request = self.service.request(request_id)
        self.service.decide(SERVER, request.version_id, request.tool, decision, request_id=request_id)

    def request_for(self, tool: str, after: int = 0) -> int:
        """The number of the open request about a tool, once there is one."""
        return until(lambda: next((item.request_id for item in self.service.pending(SERVER) if item.tool == tool and item.request_id > after), None))

    # ------------------------------------------------------------ what was logged

    def events(self, method: str | None = None, reason: str | None = None) -> list[dict]:
        found = list(reversed(self.store.list_events(1_000_000)))
        return [event for event in found if method in (None, event["method"]) and (reason is None or reason in event["reasons"])]

    def calls(self) -> list[dict]:
        return self.events("tools/call")

    # ------------------------------------------------------------ running

    def start(self, folder: Path, mode: str | None = None, *, policy: PolicyConfig | None = None, **options) -> "Client":
        return Client(self, command(folder, mode), policy or PolicyConfig(), **options)


class Real:
    """The parts of a Setup that a Client needs, without a controlled analysis."""

    def __init__(self, folder):
        self.path = folder / "plumbline.sqlite3"
        self.service = PlumblineService.open(self.path)
        self.store = self.service.store

    def service_for_proxy(self):
        return None                                                  # run_stdio opens its own, as `plumbline run` does

    def approve_everything(self, folder):
        record, _, profile = self.service.register(folder, SERVER)
        self.service.approve_version(SERVER, record.version_id, [*(tool.name for tool in profile.tools), "*"])

    def start(self, folder, policy=None):
        return Client(self, command(folder), policy or PolicyConfig())


def command(folder: Path, mode: str | None = None) -> list[str]:
    return [sys.executable, "-m", "fixtures.servers.runtime", str(folder)] if mode is None else [sys.executable, "-m", "fixtures.servers.misbehaving", mode, str(folder)]


def until(look, timeout: float = WAIT):
    """Wait until something is there. Fails loudly instead of hanging."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = look()
        if found:
            return found
        time.sleep(0.01)
    raise AssertionError("Waited in vain")


class Client:
    """The MCP client: writes to the proxy, and keeps everything it receives in order."""

    def __init__(self, setup: Setup, command: list[str], policy: PolicyConfig, **options):
        self.received: list[dict] = []
        self.code: int | None = None
        self.fault: BaseException | None = None
        proxy_in, self._to_proxy = os.pipe()
        self._from_proxy, proxy_out = os.pipe()
        self._lines: queue.Queue[dict | None] = queue.Queue()
        self._number = 0
        options.setdefault("service", setup.service_for_proxy())
        store = options.pop("store", setup.path)

        def run():
            with os.fdopen(proxy_in, "rb") as source, os.fdopen(proxy_out, "wb", buffering=0) as target:
                try:
                    self.code = run_stdio(command, SERVER, store, source, target, policy=policy, **options)
                except BaseException as fault:
                    self.fault = fault
                    raise

        def listen():
            with os.fdopen(self._from_proxy, "rb") as lines:
                for line in lines:
                    self._lines.put(json.loads(line))
            self._lines.put(None)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        threading.Thread(target=listen, daemon=True).start()

    def raw(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(self._to_proxy, view):]

    def send(self, method: str, params: dict | None = None, *, id=None) -> int | str:
        if id is None:
            self._number += 1
            id = self._number
        self.raw(json.dumps({"jsonrpc": "2.0", "id": id, "method": method, **({"params": params} if params is not None else {})}).encode() + b"\n")
        return id

    def notify(self, method: str, params: dict | None = None) -> None:
        self.raw(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}).encode() + b"\n")

    def read(self, timeout: float = WAIT) -> dict:
        try:
            message = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError("The proxy did not answer") from None
        if message is None:
            self._lines.put(None)                                    # stays closed for whoever asks next
            raise AssertionError("The proxy closed its output")
        self.received.append(message)
        return message

    def answer(self, id, timeout: float = WAIT) -> dict:
        """The answer to one request. Other messages stay in `received`."""
        while True:
            message = self.read(timeout)
            if message.get("id") == id and type(message.get("id")) is type(id) and "method" not in message:
                return message

    def silent(self, seconds: float = 0.3) -> bool:
        """True when nothing arrives for a while."""
        try:
            self.read(seconds)
        except AssertionError:
            return True
        return False

    def request(self, method: str, params: dict | None = None) -> dict:
        return self.answer(self.send(method, params))

    def tools(self) -> dict[str, dict]:
        answer = self.request("tools/list", {})
        return {tool["name"]: tool for tool in answer["result"]["tools"]}

    def call(self, tool: str, /, **arguments) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": arguments})

    def leave(self) -> None:
        if self._to_proxy is not None:
            os.close(self._to_proxy)
            self._to_proxy = None

    def end(self, timeout: float = 20) -> int:
        """Close the client's side and wait for the proxy to finish. What still arrives is in `received`."""
        self.leave()
        return self.ended(timeout)

    def ended(self, timeout: float = 20) -> int:
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "The proxy did not end"
        assert self.fault is None, self.fault
        while (message := self._lines.get(timeout=WAIT)) is not None:
            self.received.append(message)
        return self.code


def text_of(answer: dict) -> str:
    return answer["result"]["content"][0]["text"]


def refused(answer: dict) -> list[str]:
    """The reason codes of a refusal by Plumbline."""
    assert answer["error"]["code"] == -32001, answer
    return answer["error"]["data"]["reasons"]
