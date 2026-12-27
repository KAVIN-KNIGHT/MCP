"""Is the code on disk still the code that was checked?

The hash is taken before the server starts, but the server reads its files afterwards, and may read some of them later.
So the files are looked at again before a tool list and before a call: first cheaply (size, times, file number), and
only if something moved with a new hash. What this cannot see: installed packages outside the folder, files the server
downloads, and a file that was changed, loaded and put back between two looks.
"""
import os
import threading
import time
from pathlib import Path
from typing import Sequence

from plumbline.common.hashing import counted, source_hash
from plumbline.proxy.command import what_runs

RECENT_NS = 2_000_000_000       # a file changed this recently may change again without its time moving
QUICK_S = 0.0005                # a look this short is taken every time; after a longer one, wait SHARE times as long
SHARE = 4

Look = dict[str, tuple[int, ...]]


def find_source(command: Sequence[str], source: str | Path | None) -> Path | None:
    """The folder with the server's code: the one given, otherwise the last command argument if it is a folder."""
    if source is not None:
        return Path(source)
    return Path(command[-1]) if command and os.path.isdir(command[-1]) else None


def mentions(command: Sequence[str], source: Path) -> bool:
    """Is it certain that the command runs code from this folder? Naming the folder as an argument is not enough."""
    return what_runs(command, source).place == "inside"


class SourceWatch:
    """The hash of the code on disk. Cheap to ask again while no file moved."""

    def __init__(self, root: Path):
        self.root = root
        self._digest = ""
        self._seen: Look = {}
        self._at_launch: Look | None = None
        self._taken_ns = 0
        self._next_look = 0.0
        self._lock = threading.RLock()

    def measure(self) -> str:
        """Hash the code now. The cheap picture is taken first, so a change during hashing is noticed next time."""
        with self._lock:
            if not self.root.is_dir():
                raise FileNotFoundError(f"{self.root} is not a folder")
            self._taken_ns, self._seen, self._digest = time.time_ns(), _look(self.root), ""
            self._digest = source_hash(self.root)
            return self._digest

    def current(self) -> str:
        """The hash of the code on disk now. Raises OSError when it cannot be read."""
        with self._lock:
            started = time.perf_counter()
            if self._digest and started < self._next_look:
                return self._digest
            if not self._digest or _look(self.root) != self._seen or self._recent():
                return self.measure()
            spent = time.perf_counter() - started
            self._next_look = started + (1 + SHARE) * spent if spent > QUICK_S else 0.0
            return self._digest

    def launching(self) -> None:
        """Remember how the code files looked right before the server was started."""
        with self._lock:
            self._at_launch = _code(self._seen)

    def touched_since_launch(self) -> bool:
        """Was a code file written since then, even if it reads the same again? Then other code may have been loaded."""
        with self._lock:
            try:
                return self._at_launch is not None and _code(_look(self.root)) != self._at_launch
            except OSError:
                return True

    def _recent(self) -> bool:
        """Was a file changed so shortly before the picture that a second change could look the same?"""
        return any(self._taken_ns - max(entry[1], entry[2]) < RECENT_NS for entry in self._seen.values() if entry)


def _look(root: Path) -> Look:
    """Size, times and file number of every file that counts for the hash, also of what stands behind a link."""
    seen: Look = {}
    folders, visited = [("", str(root))], {os.path.realpath(root)}
    while folders:
        prefix, folder = folders.pop()
        for item in counted(Path(folder)):
            name = prefix + item.name
            seen[f"{item.kind}:{name}"] = _status(item.path, follow=False)
            if item.kind == "link":
                seen[f"target:{name}"] = _status(item.path, follow=True)
                real = os.path.realpath(item.path)
                if os.path.isdir(real) and real not in visited:
                    visited.add(real)
                    folders.append((name + "/", real))
    return seen


def _code(look: Look) -> Look:
    """Without files that have no suffix: a server may keep its data in one, and write it when it starts."""
    return {name: status for name, status in look.items() if not name.startswith("maybe:")}


def _status(path: str, follow: bool) -> tuple[int, ...]:
    try:
        status = os.stat(path, follow_symlinks=follow)
    except OSError:
        return ()                       # a link to nothing, or a file that has just gone
    return status.st_size, status.st_mtime_ns, status.st_ctime_ns, status.st_ino
