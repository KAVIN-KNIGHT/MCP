"""The lock around a limited tool: rules for the sandbox of macOS. Everything is refused unless a rule here allows it.

The system applies the rules, not the server's own Python, so code that wants to get out cannot switch them off. Only
macOS is supported. Elsewhere available() is False, and a stopped tool stays stopped.

`sandbox-exec` is marked as deprecated by Apple, but it is what other programs use for the same purpose, too. If it is
missing or refuses to work, no limited tool starts.
"""
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from plumbline.common.hashing import source_files
from plumbline.confine.limits import Limits, NoLimits

PROGRAM = "/usr/bin/sandbox-exec"
GUARD = Path(__file__).with_name("guard.py")
# What every program needs to start. No user data lies here.
SYSTEM = ("/usr/lib", "/usr/share", "/System/Library", "/System/Volumes/Preboot/Cryptexes", "/Library/Apple/System/Library", "/private/var/db/dyld", "/private/var/db/timezone")
VALUES = ("hw.machine", "hw.ncpu", "hw.pagesize", "kern.osrelease", "kern.ostype", "kern.version", "kern.hostname")
DEVICES = ("/dev/null", "/dev/random", "/dev/urandom", "/dev/zero")


@dataclass(frozen=True)
class Python:
    """The Python that runs the server, found without running it."""
    program: str                # as in the command, so a virtual environment stays in use
    real: str
    folders: tuple[str, ...]    # its library, and that of the virtual environment
    files: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()      # what may be started: this Python, and the program it may hand over to


def available() -> bool:
    return sys.platform == "darwin" and os.access(PROGRAM, os.X_OK)


def find_python(program: str) -> Python:
    """Only the library and a few named files are opened, never the whole place Python is installed in: it can hold anything."""
    found = program if os.path.dirname(program) else shutil.which(program)
    if not found or not os.path.isfile(found):
        raise NoLimits("the Python that starts the server was not found")
    place, folders, files = os.path.abspath(found), [], []
    real = os.path.realpath(place)
    environment = Path(place).parent.parent
    homes = [Path(real).parent.parent] + ([Path(os.path.realpath(environment))] if (environment / "pyvenv.cfg").is_file() else [])
    for home in homes:
        folders += [os.path.realpath(library) for library in home.glob("lib/python3.*") if library.is_dir()]
        files += [str(file) for file in (home / "pyvenv.cfg", home / "Python", *home.glob("lib/libpython3*")) if file.is_file()]
    # On macOS some Pythons are a small starter, which turns into the program inside this bundle.
    bundle = Path(real).parent.parent / "Resources" / "Python.app" / "Contents"
    inner = [str(bundle / "MacOS" / "Python")] if (bundle / "MacOS" / "Python").is_file() else []
    return Python(place, real, tuple(folders), tuple([real, *files, *inner, *(str(bundle / "Info.plist") for _ in inner)]), tuple([real, *inner]))


def readable(limits: Limits, python: Python, source: Path) -> dict[str, list[str]]:
    """What may be read: {"folders": with everything in them, "files": single ones, "look": folders whose list of names may be read}."""
    root = Path(os.path.realpath(source))
    files = [str(Path(file)) for file in source_files(root)]
    here = os.path.realpath(os.getcwd())        # Python looks here for a module it is told to run
    look = {str(root), *([here] if here == str(root) or here.startswith(f"{root}{os.sep}") else []), *limits.lists, *(str(parent) for file in files for parent in Path(file).parents if parent == root or root in parent.parents)}
    return {"folders": sorted({*SYSTEM, *python.folders, *limits.folders}), "files": sorted({*files, *DEVICES, str(GUARD), *python.files, *limits.files}), "look": sorted(look)}


def rules(places: dict[str, list[str]], python: Python) -> str:
    """The rule set. Every path is written as a quoted text, so no name of a file can add a rule."""
    above = sorted({str(parent) for group in places.values() for place in group for parent in Path(place).parents})
    lines = [
        "(version 1)", "(deny default)",
        # Not every value: with some, a program reads the environment of others, and passwords are often in it.
        f"(allow sysctl-read (sysctl-name {' '.join(map(_quoted, VALUES))}))", "(deny process-info*)", "(allow process-info* (target self))", "(allow signal (target self))",
        *(f"(allow process-exec (literal {_quoted(program)}))" for program in python.programs),
        *(f"(allow file-read* (subpath {_quoted(place)}))" for place in places["folders"]),
        *(f"(allow file-read* (literal {_quoted(place)}))" for place in [*places["files"], *places["look"]]),
        *(f"(allow file-read-metadata (literal {_quoted(place)}))" for place in sorted({*above, *_steps(python.program)})),
        '(allow file-read-data (literal "/"))',          # names in the top folder; no program starts without it
        '(allow file-write-data (literal "/dev/null"))',
    ]
    return "\n".join(lines)


def _steps(path: str) -> set[str]:
    """Every folder and link the system passes on its way to this file."""
    seen: set[str] = set()
    place, left = "/", list(Path(os.path.abspath(path)).parts[1:])
    for _ in range(1_000):              # links that lead in a circle end here
        if not left:
            break
        part = left.pop(0)
        place = os.path.normpath(os.path.join(place, part))
        seen.add(place)
        if os.path.islink(place):
            target = os.readlink(place)
            if os.path.isabs(target):
                place, target = "/", target[1:]
            else:
                place = os.path.dirname(place)
            left = [word for word in target.split("/") if word] + left
    return seen


def command(rule_set: str, inner: Sequence[str]) -> list[str]:
    return [PROGRAM, "-p", rule_set, *inner]


def _quoted(text: str) -> str:
    if any(ord(letter) < 32 for letter in text):
        raise NoLimits("a path contains a control character")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
