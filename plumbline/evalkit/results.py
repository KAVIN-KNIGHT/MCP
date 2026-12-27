"""Reading and writing experiment results, and recording exactly what was measured."""
import hashlib
import json
import os
import platform
import subprocess
from importlib import metadata
from pathlib import Path

from plumbline.common.schemas import now

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "reports"
NO_SIGNOFF = "No person has signed off these labels yet. Do not use the numbers in a paper before that."


def folder_digest(folder: Path) -> str:
    """One digest for all files of a folder. Line endings do not count, so a Windows checkout gives the same value."""
    digest = hashlib.sha256()
    files = [path for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts and not path.name.startswith(".")]
    for path in sorted(files, key=lambda path: path.relative_to(folder).as_posix()):
        name, data = path.relative_to(folder).as_posix(), path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{len(name)}:{name}:{len(data)}:".encode())
        digest.update(data)
    return "sha256:" + digest.hexdigest()


def digests(*packages: str) -> dict[str, str]:
    return {f"plumbline/{name}": folder_digest(ROOT / "plumbline" / name) for name in packages}


def versions() -> dict[str, str]:
    """Python, platform, packages and commit behind a result."""
    found = {"python": platform.python_version(), "platform": f"{platform.system()} {platform.release()} {platform.machine()}"}
    for package in ("pydantic", "numpy", "scikit-learn"):
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            found[package] = "not installed"
    found["commit"] = _git("rev-parse", "HEAD") or "unknown"
    # Results are usually produced before the commit that contains them, so say whether the tree matched it.
    changed = _git("status", "--porcelain", "--", "plumbline", "fixtures", "scripts")
    found["uncommitted_changes"] = "unknown" if changed is None else "yes" if changed else "no"
    return found


def _git(*arguments: str) -> str | None:
    try:
        done = subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def header(experiment: str, title: str, question: str) -> dict:
    """The first lines of every result file."""
    return {"experiment": experiment, "title": title, "question": question, "created_at": now(), "versions": versions()}


def write_json(path: Path, payload: dict) -> Path:
    """Write in one step, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}")
    part.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    part.replace(path)
    return path


def read_json(path: Path) -> dict | None:
    """The content of a result file, or None when it is missing or broken."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def outcome_digest(outcomes: object) -> str:
    """Digest of the part of a result that must be the same on every run (no timings, no dates)."""
    data = json.dumps(outcomes, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return "sha256:" + hashlib.sha256(data).hexdigest()
