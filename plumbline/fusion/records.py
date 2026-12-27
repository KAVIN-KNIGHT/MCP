"""One evidence record per tool of the labelled servers. The slow part of E5-E7, kept separate and cached.

Servers are read as text and never run. Every server gets a status, so one that is too slow or cannot be read
is counted in the results instead of disappearing. Labels belong to servers: every tool inherits its server's label,
although a malicious server may also contain harmless tools.
"""
import hashlib
import multiprocessing
import os
import re
import time
from collections.abc import Callable
from multiprocessing.connection import wait
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from plumbline.common.features import FusionFeatures, extract_fusion_features
from plumbline.corpus.servers import ServerRecord, load_servers, server_files

TIME_LIMIT = 60.0       # seconds for reading and scanning one server
PACKAGE = Path(__file__).resolve().parents[1]

Status = Literal["scanned", "no tools found", "time limit", "error", "not Python"]


class ToolEvidence(BaseModel):
    features: FusionFeatures            # learned_text_score is filled in later, by a model that never saw the server
    texts: list[str]                    # description and parameter descriptions, as a client would receive them


class ServerEvidence(BaseModel):
    server_id: str
    collection: str
    family: str
    owner: str                          # GitHub owner, or empty
    malicious: bool
    label: str
    label_status: str
    status: Status
    problem: str = ""
    seconds: float = 0
    files: int = 0                      # Python files
    lines: int = 0                      # non-empty lines in them
    tools: list[ToolEvidence] = Field(default_factory=list)


class EvidenceSet(BaseModel):
    engine: str                         # digest of the code that made the records
    time_limit: float
    servers: list[ServerEvidence]


def engine_digest() -> str:
    """Changes when the scanner, the feature definitions or the server loader change."""
    digest = hashlib.sha256()
    for path in sorted([*(PACKAGE / "static").glob("*.py"), *(PACKAGE / "common").glob("*.py"), PACKAGE / "corpus" / "servers.py"]):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def tool_texts(tool: dict) -> list[str]:
    """The description and every description inside the input schema."""
    found = [tool["description"]] if isinstance(tool.get("description"), str) else []

    def walk(value) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "description" and isinstance(child, str):
                    found.append(child)
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(tool.get("inputSchema"))
    return [text for text in found if text.strip()]


def _blank(record: ServerRecord, status: Status, problem: str = "", seconds: float = 0) -> ServerEvidence:
    match = re.search(r"github\.com[/:]([\w.-]+)/", record.url)
    return ServerEvidence(
        server_id=record.server_id, collection=record.collection, family=record.family, owner=match[1].lower() if match else "",
        malicious=record.malicious, label=record.label, label_status=record.label_status, status=status, problem=problem, seconds=round(seconds, 2),
    )


def examine(record: ServerRecord) -> ServerEvidence:
    """Read and scan one server in this process."""
    from plumbline.static.scanner import scan_files

    start = time.perf_counter()
    result = _blank(record, "error")
    try:
        files = server_files(record)
        python = [text for path, text in files.items() if path.endswith(".py")]
        result.files, result.lines = len(python), sum(bool(line.strip()) for text in python for line in text.splitlines())
        _, profile, manifest = scan_files(files, record.server_id)
        texts = {tool["name"]: tool_texts(tool) for tool in manifest}
        result.tools = [ToolEvidence(features=features, texts=texts.get(features.tool, [])) for features in extract_fusion_features(profile)]
        result.status = "scanned" if result.tools else "no tools found"
    except Exception as error:          # a server that cannot be read is a result, not a reason to stop
        result.status = "no tools found" if "No supported tools" in str(error) else "error"
        result.problem = f"{type(error).__name__}: {error}"[:200]
    result.seconds = round(time.perf_counter() - start, 2)
    return result


def _child(record: ServerRecord, pipe) -> None:
    pipe.send_bytes(examine(record).model_dump_json().encode())
    pipe.close()


def scan_all(records: list[ServerRecord], limit: float = TIME_LIMIT, workers: int | None = None, target: Callable = _child) -> list[ServerEvidence]:
    """Scan every record in its own process, so a server over the time limit can be stopped and reported."""
    workers = workers or max(1, (os.cpu_count() or 2) - 2)
    context = multiprocessing.get_context("spawn")
    waiting = [record for record in records if record.language == "Python"][::-1]
    done = {record.server_id: _blank(record, "not Python", record.language) for record in records if record.language != "Python"}
    running: dict = {}
    try:
        while waiting or running:
            while waiting and len(running) < workers:
                record = waiting.pop()
                receive, send = context.Pipe(duplex=False)
                process = context.Process(target=target, args=(record, send), daemon=True)
                process.start()
                send.close()
                running[receive] = (record, process, time.perf_counter())
            for pipe in wait(list(running), timeout=0.2):
                record, process, started = running.pop(pipe)
                try:
                    done[record.server_id] = ServerEvidence.model_validate_json(pipe.recv_bytes())
                except EOFError:
                    done[record.server_id] = _blank(record, "error", "the scan process ended without a result", time.perf_counter() - started)
                pipe.close()
                process.join()
            for pipe, (record, process, started) in list(running.items()):
                if time.perf_counter() - started > limit:
                    process.kill()
                    process.join()
                    pipe.close()
                    del running[pipe]
                    done[record.server_id] = _blank(record, "time limit", f"stopped after {limit:g} s", limit)
    finally:
        for _, process, _ in running.values():
            process.kill()
            process.join()
    return [done[record.server_id] for record in records]


def build_evidence(datasets: Path, store: Path, limit: float = TIME_LIMIT, workers: int | None = None, again: bool = False) -> EvidenceSet:
    """Scan the labelled servers, or return the stored result if the scanner has not changed since."""
    if store.exists() and not again:
        stored = EvidenceSet.model_validate_json(store.read_text(encoding="utf-8"))
        if stored.engine == engine_digest() and stored.time_limit == limit:
            return stored
    before = engine_digest()
    result = EvidenceSet(engine=before, time_limit=limit, servers=scan_all(load_servers(datasets, third_party=True), limit, workers))
    if engine_digest() != before:
        raise RuntimeError("The scanner changed while the servers were being scanned; run the scan again")
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(result.model_dump_json(), encoding="utf-8")
    return result
