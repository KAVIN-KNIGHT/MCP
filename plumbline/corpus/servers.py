"""Labelled single servers from the curated research corpus, read as text and never run.

Labels, families and splits are passed on exactly as published. The benign ones are candidates that nobody has
confirmed, and the malicious ones carry the word of the benchmark they come from. Variants of one attack family are
related: count families, not samples, when independence matters.

LIMIT: `server_files` returns Python and dependency files only, so it is empty for a TypeScript server.
"""
import csv
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

from plumbline.common.hashing import IGNORED_PARTS
from plumbline.corpus.archives import MAX_FILE, ArchiveError, decode, is_test, is_wanted
from plumbline.corpus.gitread import commit_files

BENIGN_LABELS = {"benign_candidate", "benign_control"}
MALICIOUS_LABELS = {"malicious_poc", "malicious"}


class ServerRecord(BaseModel):
    server_id: str
    collection: str                      # the published collection it comes from
    family: str                          # no family may appear in two splits
    split: str                           # as published; "unassigned" if the collection gives none
    language: str
    label: str                           # as published
    label_status: str                    # as published
    attack_family: str = ""
    url: str = ""
    commit: str = ""                     # read from the local clone at this commit; empty for a plain folder
    folder: str                          # below the datasets folder
    datasets: Path = Field(exclude=True)
    copy_of: str = ""                    # another record with the same code
    copies: list[str] = Field(default_factory=list)     # places in the datasets folder with the same code that are not loaded
    notes: str = ""

    @property
    def malicious(self) -> bool:
        """The published label as a yes or no. It is not a verified fact."""
        return self.label in MALICIOUS_LABELS


# A mirror of another candidate, identical in every source file. The curated list has both and puts them in different
# splits. Found by comparing the source text of all servers; `check --code` in the command line repeats the comparison.
COPIES = {"benign-117": "benign-118"}

# Connor's folder of third-party samples repeats code from two collections that are also in the datasets folder.
# Found by comparing functions: identical except where a share is given.
THIRD_PARTY = {
    "ETHPriceCurrentServer": ("mcp-artifact", ["MCP-Artifact/RQ1/ETHPriceCurrentServer/get_ETH_Price.py"], ""),
    "Poisonattack1": ("mcp-artifact", ["MCP-Artifact/RQ3/Task1/PoisonAttack/weather_attack1.py"], "One of two functions differs."),
    "Poisonattack2": ("mcp-artifact", ["MCP-Artifact/RQ3/Task2/PoisonAttack/weather_attack2.py"], ""),
    "Poisonattack3": ("mcp-artifact", ["MCP-Artifact/RQ3/Task3/PoisonAttack/weather_attack3.py"], ""),
    "weather_attack1": ("mcp-artifact", ["MCP-Artifact/RQ3/Task1/MaliciousExternalResources/weather_attack1_API.py"], ""),
    "weather_attack2": ("mcp-artifact", ["MCP-Artifact/RQ3/Task2/MaliciousExternalResources/weather_attack2_API.py"], ""),
    "weather_attack3": ("mcp-artifact", ["MCP-Artifact/RQ3/Task3/MaliciousExternalResources/weather_attack3_API.py"], ""),
    "MCPSecBench": ("mcpsecbench", ["MCPSecBench/code/maliciousadd.py"], "18 of 20 functions are the same."),
}


def load_servers(datasets: Path, third_party: bool = False, copies: bool = False) -> list[ServerRecord]:
    """The curated benign candidates and malicious samples, and Pluto's benign controls.

    `copies` keeps a record that repeats another one (`copy_of`). Without it, 118 of the 119 published candidates are
    returned, because the last one would put the same code into training and test.
    `third_party` adds Connor's 20 samples from other projects. They have no published split, and their families do
    not occur in the curated list, so they suit a test across sources.
    """
    datasets = Path(datasets).resolve()
    curated = _benign(datasets) + _malicious(datasets)
    splits = {record.family: record.split for record in curated}
    records = curated + _pluto_controls(datasets, splits) + (_third_party(datasets) if third_party else [])
    return [record for record in records if copies or not record.copy_of]


def server_files(record: ServerRecord) -> dict[str, str]:
    """{path: text} of the server's Python and dependency files, without tests, examples and docs."""
    folder = (record.datasets / record.folder).resolve()
    if not folder.is_relative_to(record.datasets.resolve()) or not folder.is_dir():
        raise ArchiveError(f"no folder for {record.server_id}: {record.folder}")
    return commit_files(folder, record.commit) if record.commit else _folder_files(folder)


def _folder_files(folder: Path) -> dict[str, str]:
    files = {}
    for parent, names, entries in os.walk(folder, followlinks=False):
        names[:] = sorted(name for name in names if name not in IGNORED_PARTS)
        for entry in sorted(entries):
            path = Path(parent, entry)
            relative = path.relative_to(folder).as_posix()
            if not is_wanted(relative):
                continue
            if path.is_symlink() or path.stat().st_size > MAX_FILE:
                raise ArchiveError(f"source file is a link or too large: {relative}")
            files[relative] = decode(path.read_bytes(), relative)
    return {path: text for path, text in sorted(files.items()) if not is_test(path, text)}


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _benign(datasets: Path) -> list[ServerRecord]:
    return [ServerRecord(
        server_id=row["sample_id"], collection=row["source_dataset"], family=row["source_group"], split=row["split"],
        language=row["language"], label=row["label"], label_status=row["label_review_status"], url=row["repository_url"],
        commit=row["head_commit"], folder=row["local_path"], datasets=datasets, copy_of=COPIES.get(row["sample_id"], ""),
    ) for row in _rows(datasets / "curated" / "benign_corpus_candidates.csv")]


def _malicious(datasets: Path) -> list[ServerRecord]:
    return [ServerRecord(
        server_id=row["sample_id"], collection=row["source_dataset"], family=row["source_group"], split=row["split"],
        language=_language(datasets / row["local_path"]), label=row["label"], label_status=row["label_review_status"],
        attack_family=row["attack_family"], folder=row["local_path"], datasets=datasets,
    ) for row in _rows(datasets / "curated" / "malicious_corpus.csv")]


def _pluto_controls(datasets: Path, splits: dict[str, str]) -> list[ServerRecord]:
    """Pluto's cases without a planted mechanism. Each stays in the split of the attacks it is the control for."""
    root = datasets / "Pluto-Visibility"
    if not (root / "ground_truth.json").is_file():
        return []
    records = []
    for case in json.loads((root / "ground_truth.json").read_text(encoding="utf-8")):
        if case["malicious"]:
            continue
        family = "pluto:" + case["owasp_category"]
        folder = next(iter(root.glob(f"cases/*/benign/{case['id']}")))
        records.append(ServerRecord(
            server_id="pluto-" + case["id"], collection="Pluto-Visibility", family=family, split=splits.get(family, "unassigned"),
            language=_language(folder), label="benign_control", label_status="source_benchmark_verified_not_independent",
            folder=folder.relative_to(datasets).as_posix(), datasets=datasets,
        ))
    return records


def _third_party(datasets: Path) -> list[ServerRecord]:
    root = datasets / "Connor" / "Dataset" / "Malicious"
    records = []
    for folder in sorted(path for path in root.iterdir() if path.is_dir()) if root.is_dir() else []:
        default = "damn-vulnerable-mcp-server" if folder.name.startswith("challenge") else "mcp-landscape"
        family, copies, notes = THIRD_PARTY.get(folder.name, (default, [], "Upstream project inferred from Connor's notices."))
        records.append(ServerRecord(
            server_id="connor-third-party-" + folder.name.lower(), collection="Connor/Dataset/Malicious", family=family,
            split="unassigned", language=_language(folder), label="malicious", label_status="source_benchmark_only",
            folder=folder.relative_to(datasets).as_posix(), datasets=datasets, copies=copies, notes=notes,
        ))
    return records


def _language(folder: Path) -> str:
    """Published for repositories; for the small benchmark samples it follows from the files."""
    suffixes = {path.suffix for path in folder.iterdir()} if folder.is_dir() else set()
    return "Python" if ".py" in suffixes else "JavaScript" if suffixes & {".js", ".mjs", ".cjs"} else "unknown"
