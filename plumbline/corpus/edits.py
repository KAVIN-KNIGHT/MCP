"""Published one-place edits that weaken a check in a real MCP server (arXiv 2612.33110).

The repository farid-feyzi/mcp-mutation-lab has no licence file, so Plumbline stores only the ids. The edit and the
server it applies to are fetched at run time from fixed commits and kept in the local cache, which Git ignores.
"""
import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from plumbline.common.hashing import files_hash
from plumbline.corpus.archives import ArchiveError, default_cache, download, pins, read_archive, read_cache, write_cache

LAB = ("farid-feyzi/mcp-mutation-lab", "5b3d7c40e3717383cf9778c5ace314bf181893cd", "realcorpus/manifest.json")
LAB_CACHE = "mcp-mutation-lab.json.gz"
SERVERS = {  # name in the published list -> repository, commit, folder. Only the Python servers used here.
    "fetch": ("modelcontextprotocol/servers", "e849e7cd19678b358ec1cd0465a74e122b6443c1", "src/fetch/"),
    "git": ("modelcontextprotocol/servers", "e849e7cd19678b358ec1cd0465a74e122b6443c1", "src/git/"),
    "sqlite": ("modelcontextprotocol/servers-archived", "9be4674d1ddf8c469e6461a27a337eeb65f76c2e", "src/sqlite/"),
}


def edit_files(edit_id: str, side: Literal["original", "edited"], cache_dir: Path | None = None, offline: bool = False) -> dict[str, str]:
    """{path: text} of the server before or after one published edit."""
    cache = (cache_dir or default_cache()) / "github"
    edit = next((entry for entry in published_edits(cache, offline) if entry["id"] == edit_id), None)
    if edit is None or edit["server"] not in SERVERS:
        raise ArchiveError(f"no published edit of a Python server used here: {edit_id!r}")
    files = server_files(edit["server"], cache, offline)
    file, old, new = (edit["patch"][key] for key in ("file", "old", "new"))
    if files.get(file, "").count(old) != 1:
        raise ArchiveError(f"{edit_id}: the published edit no longer applies")
    return files if side == "original" else {**files, file: files[file].replace(old, new)}


def pin_name(source: tuple[str, str, str]) -> str:
    repository, commit, path = source              # `commit` is a tag for a release
    return f"{repository}@{commit}:{path}"


def published_edits(cache: Path, offline: bool = False) -> list[dict]:
    """The published list. Its texts stay in the cache and are never copied into this repository."""
    path = cache / LAB_CACHE
    record = read_cache(path)
    if record is None:
        _need_network(offline, "the list of published edits")
        repository, commit, file = LAB
        data = download(f"https://raw.githubusercontent.com/{repository}/{commit}/{file}")
        record = {"digest": "sha256:" + hashlib.sha256(data).hexdigest(), "edits": json.loads(data)["mutants"]}
        write_cache(path, record)
    _check_pin(LAB, record["digest"])
    return record["edits"]


def server_files(name: str, cache: Path, offline: bool = False) -> dict[str, str]:
    """{path: text} of one server at the commit the edits were made for."""
    return _repository_files(SERVERS[name], cache / f"server-{name}.json.gz", offline)


def release_files(location: str, tag: str, cache_dir: Path | None = None, offline: bool = False) -> dict[str, str]:
    """{path: text} of a tagged release of a server that is not on PyPI. `location` is owner/name or owner/name:folder."""
    repository, _, folder = location.partition(":")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not re.fullmatch(r"\w[\w.+-]*", tag) or ".." in f"{repository}/{folder}/{tag}":
        raise ArchiveError(f"not a repository release: {location!r} {tag!r}")
    source = (repository, tag, folder.strip("/") + "/" if folder.strip("/") else "")
    # A tag can be moved, so a release without a pin is refused.
    if pin_name(source) not in pins().get("github", {}):
        raise ArchiveError(f"{pin_name(source)} is not pinned")
    name = re.sub(r"[^\w.-]+", "-", f"{location}@{tag}")
    return _repository_files(source, (cache_dir or default_cache()) / "github" / f"release-{name}.json.gz", offline)


def _repository_files(source: tuple[str, str, str], path: Path, offline: bool) -> dict[str, str]:
    record = read_cache(path)
    if record is None:
        _need_network(offline, pin_name(source))
        repository, reference, folder = source
        data = download(f"https://codeload.github.com/{repository}/tar.gz/{reference}")
        record = {"files": read_archive(data, "source.tar.gz", folder)}
        write_cache(path, record)
    # GitHub may compress an archive differently later, so the text is pinned and not the archive.
    _check_pin(source, files_hash(record["files"]))
    return record["files"]


def _need_network(offline: bool, what: str) -> None:
    if offline:
        raise ArchiveError(f"{what} is not in the cache")


def _check_pin(source: tuple[str, str, str], digest: str) -> None:
    expected = pins().get("github", {}).get(pin_name(source), digest)
    if digest != expected:
        raise ArchiveError(f"content of {pin_name(source)} is not the expected one")
