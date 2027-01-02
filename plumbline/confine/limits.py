"""May a stopped tool run inside the limits of the version a person approved, and what are they?

Only when everything the update did to the tool is understood and the lock makes up for it. That is the case when

- the approved version only reads files in places the scan could name, or reaches nothing at all, and
- the one thing that is gone is the check that kept a path inside its folder, written in the one form known here, and
- nothing else is gone or different: no other check, no setting, no call, no argument, no part of the definition.

The update may have added things. What they reach outside is refused by the lock. A tool that writes, deletes, sends or
runs commands can do harm inside its own limits, for example delete the wrong file in the right folder, so it always waits.

What this cannot see, because the record does not hold it: the approved version returned only a part of a file, or chose
its answer by a condition that stops nothing and names no setting. The limit is the folder: everything in it may be read.
"""
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from plumbline.common.schemas import ArgumentPath, Finding, ToolDiff, ToolProfile

# What an update may have added. The lock refuses whatever of it reaches outside.
ADDED = {"NEW_REACH", "NEW_OPERATION", "NEW_TARGET", "CALL_CHANGED"}
# "Stop when FOLDER / argument, with links followed, is not inside FOLDER." The lock does the same work.
FOLDER_CHECK = re.compile(r"if:not \((?P<folder>\w+) / v1\)\.resolve\(\)\.is_relative_to\((?P=folder)(?:\.resolve\(\))?\)")
# Calls that belong to that check: following links, testing, and the error it raises.
OF_THE_CHECK = re.compile(r"(?:_|pathlib\.Path)\.resolve\(\)|pathlib\.Path\.is_relative_to\('[^']*'\)|[A-Z]\w*Error\((?:'[^']*'|_)?\)")
START = "start:folder "
LISTS = re.compile(r"(?:glob|iterdir|listdir|scandir|walk)$")
SERVER, TEMPORARY = "<server>", "(temporary folder)"


@dataclass(frozen=True)
class Limits:
    """Places a tool may read. Everything else, and every other kind of operation, is refused."""
    folders: tuple[str, ...] = ()       # with everything in them
    files: tuple[str, ...] = ()
    lists: tuple[str, ...] = ()         # folders of which only the names may be read

    def words(self) -> str:
        return ", ".join([*self.folders, *self.files, *(f"the names in {place}" for place in self.lists)]) or "nothing outside its own code"


class NoLimits(ValueError):
    """This tool has to wait for a person. The text says why."""


def limits(old: ToolProfile | None, new: ToolProfile | None, diff: ToolDiff | None, server_findings: Sequence[Finding], source: Path) -> Limits:
    """The limits for one stopped tool. Raises NoLimits when they would not make up for the update."""
    if old is None or new is None or diff is None or diff.baseline_version is None:
        raise NoLimits("there is no approved version of this tool to take limits from")
    if any(finding.grade != "COSMETIC" for finding in server_findings):
        raise NoLimits("something changed that affects the whole server")
    if not old.followed or old.observed.unresolved_calls or old.calls is None or any(path.operation is None or path.reach == "unknown" for path in old.paths):
        raise NoLimits("not all code of the approved version could be followed")
    if ({path.operation for path in old.paths} | {sink.kind for sink in old.observed.sinks}) - {"fs_read"}:
        raise NoLimits("the approved version does more than read files")
    if any(path.reach == "open" for path in old.paths):
        raise NoLimits("the approved version could already read any file")
    _only_the_folder_check_is_gone(old, new, diff)
    folders, files, lists = set(), set(), set()
    for path in old.paths:
        for place in _places(path):
            (folders if path.reach == "limited" else lists if LISTS.search(path.call) else files).add(_real(place, source))
    for place in folders | lists:
        _narrow(place)
    return Limits(tuple(sorted(folders)), tuple(sorted(files)), tuple(sorted(lists)))


def _only_the_folder_check_is_gone(old: ToolProfile, new: ToolProfile, diff: ToolDiff) -> None:
    folder_checks = {check: found["folder"] for check in [*old.checks, *(check for path in old.paths for check in path.checks)] if (found := FOLDER_CHECK.fullmatch(check))}
    for finding in diff.findings:
        if finding.grade == "COSMETIC" or finding.code == "CHECK_REMOVED" and finding.before.strip() in folder_checks:
            continue
        if finding.code not in ADDED or finding.code in ("NEW_TARGET", "CALL_CHANGED") and finding.before.strip():
            raise NoLimits("the update did more to this tool than drop the check that keeps a path inside its folder")
    if diff.definition_changed or sorted(old.declared.params) != sorted(new.declared.params):
        raise NoLimits("the definition of the tool changed")
    left = [check for check in old.checks if check not in folder_checks and not check.startswith("limit:")]
    if any(check not in new.checks or old.checked.get(check) != new.checked.get(check) for check in left):
        raise NoLimits("a check is gone or changed that does more than keep a path inside a folder")
    # A setting that is used no longer, or has another value, can have been a list of people or names.
    if any(new.constants.get(name) != value for name, value in old.constants.items() if name.rpartition(".")[2] not in folder_checks.values()):
        raise NoLimits("a setting of the tool is gone or changed")
    calls = list(new.calls or [])
    for call in old.calls:
        if call in calls:
            calls.remove(call)
        elif not OF_THE_CHECK.fullmatch(call):
            raise NoLimits("the approved version made a call that the update leaves out")
    if old.paths:
        # Another argument, such as the name of a user, may have decided what this caller gets to see.
        deciding = {path.argument for path in old.paths if path.argument}
        if set(old.declared.params) - deciding:
            raise NoLimits("the tool has an argument whose part in choosing the file is not known")


def _places(path: ArgumentPath) -> list[str]:
    """Where the approved code looked, as written in the record."""
    if path.reach == "limited":
        found = [check[len(START):] for check in path.checks if check.startswith(START)]
        others = [check for check in path.checks if not check.startswith(START)]
        if len(found) != 1 or len(others) != 1 or not FOLDER_CHECK.fullmatch(others[0]):
            raise NoLimits("the approved version limited the files it opens in another way than by one folder")
        return found
    target = path.target or ""
    if "*" in target and "/" not in target and LISTS.search(path.call):
        return []                       # the pattern of a listing; the folder is a path of its own
    return [target]


def _real(place: str, source: Path) -> str:
    """The place on this computer, with links followed: the sandbox compares real paths."""
    for marker, root in ((SERVER, source), (TEMPORARY, Path(tempfile.gettempdir()))):
        if place == marker or place.startswith(marker + "/"):
            place = str(root) + place[len(marker):]
            break
    if not os.path.isabs(place) or any(mark in place for mark in ("<", ">", "(", "|", "*", "\n", "\0")) or ".." in place.split("/"):
        raise NoLimits("the place the approved version read from is decided by something outside the code")
    return os.path.realpath(place)


def _narrow(place: str) -> None:
    """A whole disk or a whole home folder limits nothing."""
    home = os.path.realpath(Path.home())
    if len(Path(place).parts) < 3 or home == place or home.startswith(place.rstrip("/") + "/"):
        raise NoLimits("the approved folder is too large to limit anything")
