"""Canonical hashing of tool definitions and server source. Keep all callers on this implementation."""
import hashlib
import json
import os
from pathlib import Path
from typing import Iterator, NamedTuple


MANIFEST_FIELDS = ("name", "description", "inputSchema", "annotations")


def manifest_hash(tools: list[dict]) -> str:
    canonical = [{key: tool[key] for key in MANIFEST_FIELDS if key in tool} for tool in tools]
    canonical.sort(key=lambda tool: tool["name"])
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


IGNORED_PARTS = {"__pycache__", ".venv", "venv", ".git", ".plumbline", "node_modules"}
VIRTUAL_ENVIRONMENTS = {".venv", "venv"}
# Files that can run, or that decide what Python imports, but that are not Python text. Web assets such as .js are left
# out: they usually run in a browser, and they change often.
RUNNABLE = frozenset(".pyc .pyo .pyw .pyd .so .dylib .dll .sl .pth .zip .egg .whl .pyz .pyzw .sh .bash .zsh .ksh .fish .command .bat .cmd .ps1 .vbs .rb .pl .php .lua .exe .jar".split())
_MAGIC = (b"#!", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"MZ")
# A new dependency version can change behaviour while the server's own code stays the same.
DEPENDENCY_FILES = ("pyproject.toml", "requirements.txt", "requirements.in", "uv.lock", "poetry.lock", "pdm.lock", "Pipfile", "Pipfile.lock", "setup.py", "setup.cfg")


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def tool_hash(tool: dict) -> str:
    """Hash of one tool definition, so a change can be tied to the tool it affects."""
    return manifest_hash([tool])


def is_source_file(relative: Path) -> bool:
    return relative.suffix == ".py" or relative.name == "tools.json" or relative.name in DEPENDENCY_FILES


class Counted(NamedTuple):
    """A file or link that may decide what a server does."""
    path: str
    name: str                      # below the server's folder, with forward slashes
    kind: str                      # source: read as text; unread: can run and is not read; maybe: decided by its first bytes; link


def counted(root: Path) -> Iterator[Counted]:
    """Everything in a server's folder that can run, found without opening files.

    Left out: version control, installed packages of a virtual environment, and Python's own cache. The proxy starts
    servers with another cache folder, so files in `__pycache__` only count when Python would trust them unchecked.
    """
    folders = [(str(root), "", False)]
    while folders:
        folder, prefix, hidden = folders.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                if entry.is_symlink():
                    yield Counted(entry.path, name, "link")
                elif entry.is_dir(follow_symlinks=False):
                    if entry.name in VIRTUAL_ENVIRONMENTS and not _is_environment(entry.path):
                        folders.append((entry.path, name + "/", True))      # only called like one, so its code is ordinary code
                    elif entry.name == "__pycache__" or entry.name not in IGNORED_PARTS:
                        folders.append((entry.path, name + "/", hidden or entry.name == "__pycache__"))
                elif entry.is_file(follow_symlinks=False):
                    suffix = os.path.splitext(entry.name)[1].lower()
                    if "__pycache__" in name.split("/")[:-1]:
                        if suffix == ".pyc":
                            yield Counted(entry.path, name, "maybe")
                    elif is_source_file(Path(entry.name)):
                        yield Counted(entry.path, name, "unread" if hidden else "source")
                    elif suffix in RUNNABLE:
                        yield Counted(entry.path, name, "unread")
                    elif not suffix:
                        yield Counted(entry.path, name, "maybe")


def _is_environment(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, "pyvenv.cfg")) and not os.path.exists(os.path.join(folder, "__init__.py"))


def _can_run(item: Counted) -> bool:
    if item.kind != "maybe":
        return item.kind == "unread"
    with open(item.path, "rb") as file:
        start = file.read(8)
    if item.name.endswith(".pyc"):                                   # marked "hash-based, do not compare with the source"
        return len(start) == 8 and int.from_bytes(start[4:8], "little") & 0b11 == 0b01
    return start.startswith(_MAGIC)


def source_files(root: Path) -> list[Path]:
    """Files that decide a local server's behaviour and can be read: code, static definitions and dependency files."""
    # Sort by text, not by Path, so files_hash() gives the same digest for the same server.
    return [Path(item.path) for item in sorted(counted(root), key=lambda item: item.name) if item.kind == "source"]


def unread_files(root: Path) -> dict[str, str]:
    """{name: digest} of files that can run but are not read as text, and of links. A change in one cannot be judged."""
    return {item.name: _link_digest(item.path, frozenset()) if item.kind == "link" else _content(item.path)
            for item in sorted(counted(root), key=lambda item: item.name) if item.kind == "link" or _can_run(item)}


def _content(path: str) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _link_digest(path: str, seen: frozenset[str]) -> str:
    """Where a link points and what stands there."""
    target, real = os.readlink(path), os.path.realpath(path)
    digest = hashlib.sha256(os.fsencode(target))
    if os.path.isfile(real):
        digest.update(_content(real).encode())
    elif os.path.isdir(real) and real not in seen:
        for item in sorted(counted(Path(real)), key=lambda item: item.name):
            if item.kind in ("source", "link") or _can_run(item):
                digest.update(f"{item.name}:{_link_digest(item.path, seen | {real}) if item.kind == 'link' else _content(item.path)}".encode("utf-8", "surrogatepass"))
    return digest.hexdigest()


def source_hash(path: Path) -> str:
    """Digest of everything in a folder that can run, or of a single file. Equals files_hash() when all of it is text."""
    digest = hashlib.sha256()
    for file in source_files(path) if path.is_dir() else [path]:
        name = file.relative_to(path).as_posix() if path.is_dir() else file.name
        _add(digest, name, file.read_bytes())
    for name, content in unread_files(path).items() if path.is_dir() else ():
        _add(digest, "unread:" + name, content.encode())
    return "sha256:" + digest.hexdigest()


def _add(digest, name: str, data: bytes) -> None:
    # Lengths keep "ab"+"c" and "a"+"bc" apart.
    digest.update(f"{len(name)}:{name}:{len(data)}:".encode("utf-8", "surrogatepass"))
    digest.update(data)


def files_hash(files: dict[str, str]) -> str:
    """Same digest for a server held in memory, for example one read from an archive."""
    digest = hashlib.sha256()
    for name in sorted(files):
        if is_source_file(Path(name)):
            _add(digest, name, files[name].encode("utf-8", "surrogatepass"))
    return "sha256:" + digest.hexdigest()
