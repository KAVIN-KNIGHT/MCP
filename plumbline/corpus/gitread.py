"""Read the files of one commit from a local clone that is not trusted.

A clone brings its own `.git/config`, hooks and attributes, and Git can be told there to run programs. Only
`git cat-file` is used, with every way out closed:
  - no checkout, status, diff, filters, hooks, pager or file-system monitor;
  - no network. Most clones here are partial, and Git would fetch a missing file on demand from the address in the
    clone's own config, which may name a program (`ext::`). `protocol.allow=never` alone does not stop that,
    because the clone can allow a single protocol again; the two environment variables below do.
Every object is checked against its hash, so the text is what the commit names, whatever the clone contains.

An object that is missing from a partial clone is an error, never a reason to fetch. The one exception is opt-in:
`mark_missing` puts a line with the object id in the place of a missing dependency file, so that a change of the file
stays visible although its content does not. Missing code is always an error.
"""
import hashlib
import os
import re
import subprocess
from pathlib import Path

from plumbline.common.hashing import DEPENDENCY_FILES
from plumbline.corpus.archives import MAX_FILE, MAX_TEXT, ArchiveError, decode, is_test, is_wanted, safe_path

MISSING = "# Not in the local clone. Git object {}\n"
MAX_TREES = 20_000
TIMEOUT_S = 60
OPTIONS = ("--no-pager", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.allow=never")
CLOSED = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "",            # an empty list allows no protocol, whatever the clone's config says
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C",
}


class GitReadError(ArchiveError):
    """The commit cannot be read completely from this clone."""


def is_mark(text: str) -> bool:
    """Whether this is a mark for a missing dependency file and not its content."""
    return text.startswith(MISSING.split("{")[0])


def commit_files(repo: Path, commit: str, mark_missing: bool = False) -> dict[str, str]:
    """{path: text} of the source and dependency files in one commit, with the same rules as for archives."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise GitReadError(f"not a full commit id: {commit[:80]!r}")
    git_dir = Path(repo) / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        raise GitReadError(f"not a clone with its own .git folder: {repo}")
    header = _objects(git_dir, {commit}, "commit")[commit]
    tree = re.match(rb"tree ([0-9a-f]+)\n", header)
    if not tree:
        raise GitReadError(f"commit {commit[:12]} names no tree")
    blobs = _source_blobs(git_dir, tree[1].decode())
    required = {blob for path, blob in blobs.items() if not (mark_missing and path.rsplit("/", 1)[-1] in DEPENDENCY_FILES)}
    content = _objects(git_dir, set(blobs.values()), "blob", optional=set(blobs.values()) - required)
    files = {path: decode(content[blob], path) if blob in content else MISSING.format(blob) for path, blob in sorted(blobs.items())}
    return {path: text for path, text in files.items() if not is_test(path, text)}


def _source_blobs(git_dir: Path, root: str) -> dict[str, str]:
    """{path: object id} of the wanted files, found level by level from the root folder."""
    blobs, level, seen = {}, [("", root)], 0
    while level:
        seen += len(level)
        if seen > MAX_TREES:
            raise GitReadError(f"commit has more than {MAX_TREES:,} folders")
        trees = _objects(git_dir, {tree for _, tree in level}, "tree")
        entries = [(prefix, *entry) for prefix, tree in level for entry in _entries(trees[tree], len(root) // 2)]
        level = []
        for prefix, mode, raw_name, target in entries:
            name = raw_name.decode("utf-8", "surrogateescape")
            path = safe_path(prefix + name)
            if mode == b"40000":
                if is_wanted(f"{path}/x.py"):              # nothing below an excluded folder is wanted
                    level.append((path + "/", target))
            elif is_wanted(path) and mode != b"160000":    # 160000: another repository, not part of this one
                if mode == b"120000" or not name.isprintable():
                    raise GitReadError(f"source file is a link or has an unusual name: {path[:80]!r}")
                blobs[path] = target
    return blobs


def _entries(tree: bytes, id_size: int):
    """(mode, name, object id) of each entry in a raw tree object."""
    position = 0
    while position < len(tree):
        space, end = tree.index(b" ", position), tree.index(b"\0", position)
        yield tree[position:space], tree[space + 1:end], tree[end + 1:end + 1 + id_size].hex()
        position = end + 1 + id_size


def _objects(git_dir: Path, ids: set[str], kind: str, optional: frozenset[str] | set[str] = frozenset()) -> dict[str, bytes]:
    """The raw objects, read in one go and checked against their ids. Only `optional` ones may be missing."""
    lines = _git(git_dir, "--batch-check", ids).decode().splitlines()
    sizes = {line.split()[0]: int(line.split()[2]) for line in lines if re.fullmatch(rf"[0-9a-f]+ {kind} \d+", line)}
    missing = sorted(ids - set(sizes) - optional)
    if missing:
        raise GitReadError(f"{len(missing)} {kind} objects are not in the local clone, for example {missing[0][:12]}")
    if max(sizes.values(), default=0) > MAX_FILE or sum(sizes.values()) > MAX_TEXT:
        raise GitReadError(f"{kind} objects are larger than allowed: {max(sizes.values()):,} bytes in one, {sum(sizes.values()):,} together")
    output, position, found = _git(git_dir, "--batch", set(sizes)), 0, {}
    for name, size in sorted(sizes.items()):
        start = output.index(b"\n", position) + 1
        data = output[start:start + size]
        position = start + size + 1
        digest = hashlib.new("sha1" if len(name) == 40 else "sha256", b"%s %d\0" % (kind.encode(), size), usedforsecurity=False)
        digest.update(data)
        if digest.hexdigest() != name:
            raise GitReadError(f"{kind} {name[:12]} does not match its id")
        found[name] = data
    return found


def _git(git_dir: Path, mode: str, ids: set[str]) -> bytes:
    """`git cat-file` for the ids in sorted order."""
    if not ids:
        return b""
    request = "".join(f"{name}\n" for name in sorted(ids)).encode()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")} | CLOSED
    try:
        # --git-dir also stops Git from looking for a repository in the folders above.
        result = subprocess.run(["git", *OPTIONS, f"--git-dir={git_dir}", "cat-file", mode],
                                input=request, capture_output=True, env=environment, cwd=git_dir, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitReadError(f"git did not run: {error}") from error
    if result.returncode:
        raise GitReadError(f"git cat-file failed: {result.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return result.stdout
