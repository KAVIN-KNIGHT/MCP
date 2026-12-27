"""Which code does a server command run?

An approval is for the code in one folder, so the command has to run that code and not merely name the folder. This can
be shown for a Python script, module or program that is one of the checked files. A file that lies in the folder without
being checked, such as a script in its virtual environment, does not count. Other programs, such as uv or a host that
loads a folder, decide by themselves what they run.
"""
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping, Sequence

from plumbline.common.hashing import source_files, unread_files

PYTHON = re.compile(r"(?:python|pypy)w?[\d.]*t?(?:\.exe)?", re.I)
TAKE_A_VALUE = "cmWX"
IGNORE_SETTINGS = {"I", "E"}            # with these, Python does not read PYTHONPYCACHEPREFIX
NOT_FROM_A_FILE = {*sys.builtin_module_names, "zipimport", "__hello__", "__phello__"}


@dataclass(frozen=True)
class Runs:
    place: Literal["inside", "outside", "unclear"]
    what: str                           # in words, for the person who started it
    python: bool = False                # the command starts Python itself
    ignores_settings: bool = False      # a Python that is started some other way ignores the environment


def what_runs(command: Sequence[str], folder: Path, working: Path | None = None, environment: Mapping[str, str] | None = None) -> Runs:
    working, environment = working or Path.cwd(), os.environ if environment is None else environment
    program, arguments = command[0], list(command[1:])
    if PYTHON.fullmatch(os.path.basename(program)):
        return _python(program, arguments, folder, working, environment)
    found = os.path.join(working, program) if os.path.dirname(program) else shutil.which(program)
    ignores = _python_that_ignores(arguments) or found is not None and _first_line_ignores(found)
    if found is not None and is_checked(found, folder):
        return Runs("inside", f"the program {program}", ignores_settings=ignores)
    return Runs("unclear", f"{program} decides by itself what it runs", ignores_settings=ignores)


def _python(program: str, arguments: list[str], folder: Path, working: Path, environment: Mapping[str, str]) -> Runs:
    kind, value, options = python_target(arguments)
    if kind == "script":
        script = os.path.join(working, value)
        inside = is_checked(os.path.join(script, "__main__.py") if os.path.isdir(script) else script, folder)
        return Runs("inside" if inside else "outside", f"the script {value}", python=True)
    if kind != "module":
        return Runs("outside", "code given in the command itself" if kind == "code" else "whatever it reads from its input", python=True)
    # Python looks in the working folder first, unless it is told not to.
    if not options & {"I", "P"} and not environment.get("PYTHONSAFEPATH") and value.partition(".")[0] not in NOT_FROM_A_FILE:
        start = os.path.join(working, *value.split("."))
        if any(is_checked(place, folder) for place in (os.path.join(start, "__main__.py"), start + ".py") if os.path.isfile(place)):
            return Runs("inside", f"the module {value}", python=True)
    return Runs("unclear", f"the module {value} is not in that folder", python=True)


def python_target(arguments: Sequence[str]) -> tuple[Literal["script", "module", "code", "input"], str, set[str]]:
    """What Python runs with these arguments, and the single-letter options before it."""
    options: set[str] = set()
    position = 0
    while position < len(arguments):
        word = arguments[position]
        position += 1
        if word == "-":
            break
        if word == "--" or not word.startswith("-"):
            script = word if word != "--" else arguments[position] if position < len(arguments) else ""
            return ("script", script, options) if script else ("input", "", options)
        if word.startswith("--"):
            position += word == "--check-hash-based-pycs"
            continue
        for place, letter in enumerate(word[1:], 2):
            if letter in TAKE_A_VALUE:
                value = word[place:]
                if not value:
                    value = arguments[position] if position < len(arguments) else ""
                    position += 1
                if letter == "c":
                    return "code", "", options
                if letter == "m":
                    return "module", value, options
                break
            options.add(letter)
    return "input", "", options


def is_checked(path: str, folder: Path) -> bool:
    """Is this one of the files that the hash of the folder covers?"""
    place = os.path.abspath(path)
    own = os.path.normcase(os.path.join(os.path.realpath(os.path.dirname(place)), os.path.basename(place)))
    if not lies_in(own, folder):
        return False
    root = Path(os.path.realpath(folder))
    return own in {os.path.normcase(str(file)) for file in (*source_files(root), *(root / name for name in unread_files(root)))}


def lies_in(path: str | Path, folder: Path) -> bool:
    """Is this file or folder in the folder, by its own place or by what it links to?"""
    root, place = os.path.normcase(os.path.realpath(folder)), os.path.abspath(path)
    own = os.path.join(os.path.realpath(os.path.dirname(place)), os.path.basename(place))
    return any(os.path.normcase(found) == root or os.path.normcase(found).startswith(root.rstrip(os.sep) + os.sep) for found in (own, os.path.realpath(place)))


def _python_that_ignores(arguments: Sequence[str]) -> bool:
    """Does the command start a Python further on, for example `uv run python -I server.py`, that ignores the environment?"""
    return any(PYTHON.fullmatch(os.path.basename(word)) and python_target(arguments[position + 1:])[2] & IGNORE_SETTINGS for position, word in enumerate(arguments))


def _first_line_ignores(program: str) -> bool:
    try:
        with open(program, "rb") as file:
            first = file.readline(512)
    except OSError:
        return False
    return first.startswith(b"#!") and _python_that_ignores(first[2:].decode("utf-8", "replace").split())


def names_folder(command: Sequence[str], folder: Path) -> bool:
    """Does any argument name this folder or something in it? That alone does not show that its code runs."""
    parts = (part for argument in command[1:] for part in (argument, argument.rpartition("=")[2]))
    return any(part and not part.startswith("-") and os.path.exists(part) and lies_in(part, folder) for part in parts)
