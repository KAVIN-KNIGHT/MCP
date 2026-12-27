"""An approved limit the proxy can keep applying while an updated tool waits for a decision.

The update dropped a folder or list check. Until a person decides, a call may still run when its argument stays inside
the limit the approved code had. Only the argument in the request is checked, so this cannot see:

- a path or command the server builds itself, from configuration, a default value or another argument;
- a link created between this check and the server's own use of the path, or a hard link inside the folder;
- text the server decodes in a way not tried here (percent-encoding, backslashes and look-alike characters are tried);
- whether the server joins a bare name to the folder, unless the scan saw it do so. Without that, names that could mean
  another place are refused.

It narrows what a stopped tool can do. It does not make the update safe.
"""
import ntpath
import os
import re
import unicodedata
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import unquote

from plumbline.common.schemas import ArgumentLimit, Finding, KeptLimit, ToolDiff

MAX_TEXT = 4096
# A folder next to the server's code, written with a placeholder because the code may move.
SERVER_FOLDER = re.compile(r"(?:<server>|<source>|\$\{?SERVER\}?|\{server\}|\{source\})(?:[/\\]|$)", re.I)
# What a kept limit can make up for. Anything else the update did keeps the tool stopped.
LIMIT_LOST = {"CHECK_REMOVED", "CHECK_CHANGED", "NEW_REACH"}
ONLY_READS = {"fs_read", "credential_read", "network_read"}

_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|file:", re.I)
_VARIABLE = re.compile(r"\$\{?\w|%[A-Za-z_]\w*%")
_UNSEEN = {"Cc", "Cf", "Zl", "Zp"}      # control and invisible characters, including NUL


def can_apply(limit: ArgumentLimit) -> bool:
    """A folder taken from configuration, or a whole drive, restricts nothing the proxy could check."""
    if limit.kind == "values":
        return bool(limit.values)
    parts = _parts(SERVER_FOLDER.sub("server/", (limit.folder or "").strip()))
    return any(not re.fullmatch(r"[A-Za-z]:", part) for part in parts)


def covers(diff: ToolDiff | None, kept: Sequence[KeptLimit], server_findings: Sequence[Finding] = ()) -> bool:
    """Do the kept limits make up for everything the update did to this tool?

    A tool that also gained an operation, or whose new code could not be followed, stays stopped: a limit on one
    argument says nothing about the rest of the new code.
    """
    if diff is None or not kept or not all(can_apply(item.limit) for item in kept):
        return False
    if any(finding.grade != "COSMETIC" for finding in server_findings):
        return False
    limited = {item.argument for item in kept}
    texts = [text for item in kept if (text := _squash(item.limit.source))]
    lost = [finding for finding in diff.findings if finding.grade != "COSMETIC"]
    for finding in lost:
        if finding.code not in LIMIT_LOST:
            return False
        if finding.argument is None:
            # The broad comparison names no argument, so the lost check must be the kept one.
            if not any(text in _squash(finding.before) for text in texts):
                return False
        elif finding.argument not in limited:
            return False
    return bool(lost)


def check_arguments(kept: Sequence[KeptLimit], arguments: Mapping[str, object], *, source: Path | None = None,
                    working: Path | None = None) -> str:
    """Empty when every kept limit holds for these arguments, otherwise a code for the first one that does not."""
    if not kept:
        return "NO_KEPT_LIMIT"
    folded = [name.casefold() for name in arguments]
    for item in kept:
        # Some servers match names in any letter case, so "Name" next to "name" could decide the target unseen.
        if folded.count(item.argument.casefold()) > 1:
            return "AMBIGUOUS_ARGUMENT"
        if item.argument not in arguments:
            return "ARGUMENT_NOT_VISIBLE"
        value = arguments[item.argument]
        for entry in value if isinstance(value, list) and value else [value]:
            problem = check_value(item, entry, source=source, working=working)
            if problem:
                return problem
    return ""


def check_value(item: KeptLimit, value: object, *, source: Path | None = None, working: Path | None = None) -> str:
    if not can_apply(item.limit):
        return "LIMIT_NOT_LITERAL"
    if not isinstance(value, str):
        return "NOT_TEXT"
    if item.limit.kind == "values":
        return "" if value in item.limit.values else "NOT_IN_LIST"
    working = working or Path.cwd()
    folder = place(item.limit.folder or "", source, working)
    if folder is None:
        return "LIMIT_NOT_LITERAL"
    return check_text(value, folder) or check_links(value, folder, None if item.limit.joined else working, only_reads=item.operation in ONLY_READS)


def place(folder: str, source: Path | None, working: Path) -> Path | None:
    """Where the approved folder is on this machine. A folder next to the code moves with the code."""
    marker = SERVER_FOLDER.match(folder)
    if marker:
        return None if source is None else Path(os.path.normpath(source / folder[marker.end():]))
    return Path(os.path.normpath(working / folder))


def check_text(value: str, folder: Path) -> str:
    """First look: the text alone, without touching the disk."""
    if not value.strip():
        return "EMPTY"
    if len(value) > MAX_TEXT:
        return "TOO_LONG"
    root = _parts(folder.as_posix())
    for text in _spellings(value):
        if any(unicodedata.category(letter) in _UNSEEN for letter in text):
            return "CONTROL_CHARACTER"
        if text.startswith("~"):
            return "HOME_SHORTCUT"
        if _VARIABLE.search(text):
            return "VARIABLE"
        drive = ntpath.splitdrive(text)[0]
        if _SCHEME.match(text) or text.startswith("//") or (drive and drive.casefold() != folder.drive.casefold()):
            return "OUTSIDE_FOLDER"
        parts = _parts(text)
        if drive or text.startswith("/"):
            if [part.casefold() for part in parts[:1]] == [folder.drive.casefold()]:
                parts[0] = root[0]                   # c: and C: are one drive
            if parts[:len(root)] != root:            # whole names, so /notes-evil is not inside /notes
                return "OUTSIDE_FOLDER"
            parts = parts[len(root):]
        depth = 0
        for part in parts:
            if part != ".." and not part.strip(" ."):    # Windows drops trailing dots and spaces: ".. " is ".."
                return "OUTSIDE_FOLDER"
            depth += -1 if part == ".." else 1
            if depth < 0:
                return "OUTSIDE_FOLDER"
    return ""


def check_links(value: str, folder: Path, working: Path | None, *, only_reads: bool) -> str:
    """Second look, possible because the server is local: where the path ends up once links are followed.

    `working`: where a bare name could also lead. None when the code is known to join names to the folder.
    """
    try:
        here = folder.is_dir()
        root = os.path.realpath(folder)
        for text in _spellings(value):
            if here:
                target = Path(os.path.join(folder, text))
                if not target.is_relative_to(folder):
                    return "LINK_OUTSIDE_FOLDER"
                # Windows can collapse link/.. before realpath follows the
                # link. Check each prefix so an outside link cannot disappear
                # during that normalisation and revive an approved limit.
                prefix = folder
                for part in target.relative_to(folder).parts:
                    prefix = prefix / part
                    if not _inside(os.path.realpath(prefix), root):
                        return "LINK_OUTSIDE_FOLDER"
            if working is None or os.path.isabs(text):
                continue
            # The server may use a bare name as it is instead of joining it to the folder. Reading a name that does
            # not exist in the working folder does nothing; writing one would create it there.
            direct = os.path.join(working, text)
            if not _inside(os.path.realpath(direct), root) and (not only_reads or os.path.lexists(direct)):
                return "AMBIGUOUS_PATH"
    except (OSError, ValueError):
        return "UNREADABLE_PATH"
    return ""


def _spellings(value: str) -> set[str]:
    """The text as a server might read it after decoding or normalising it."""
    found = {value}
    for _ in range(3):
        found |= {other for text in found for other in (unquote(text), unicodedata.normalize("NFKC", text), text.replace("\\", "/"))}
    return found


def _parts(text: str) -> list[str]:
    return [part for part in text.replace("\\", "/").split("/") if part not in ("", ".")]


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _squash(text: str) -> str:
    return "".join(text.split())
