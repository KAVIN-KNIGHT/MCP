"""What code a tool can reach, and which parts of it could not be followed, in a form that survives moved files."""
import hashlib
import re
from collections import Counter
from typing import Mapping, NamedTuple

from plumbline.common.schemas import CapabilityProfile, ToolProfile


# Written by the scanner at the end of a reason: a digest of the local code that may stand behind the unknown part.
_BEHIND = re.compile(r"\s*\[behind:([0-9a-f]+)\]$")
_NOTHING = hashlib.sha256(b"").hexdigest()          # the scanner found no code that may stand behind it, which is no proof that there is none


class Unknown(NamedTuple):
    """Something that could not be followed. `digest` is that of the function it stands in, "" when that code is not recorded."""
    reason: str
    digest: str


def same_source(old: CapabilityProfile, new: CapabilityProfile) -> bool:
    return bool(old.source_hash) and old.source_hash == new.source_hash


def short(name: str) -> str:
    return re.split(r"[.:/]", name)[-1]


def reachable_code(tool: ToolProfile) -> Counter[tuple[str, str]]:
    """Function names and digests, without the modules they stand in: moving a file changes nothing."""
    return Counter((short(name), digest) for name, digest in tool.reachable.items())


def changed_constants(old: ToolProfile, new: ToolProfile) -> set[str]:
    return {name for name in {*old.constants, *new.constants} if old.constants.get(name) != new.constants.get(name)}


def code_changed(old: ToolProfile, new: ToolProfile) -> bool:
    """Without recorded code on both sides the answer is yes, because nobody can say no."""
    return not old.reachable or not new.reachable or reachable_code(old) != reachable_code(new) or bool(changed_constants(old, new))


def unknowns(tool: ToolProfile) -> set[Unknown]:
    found = set()
    for reason in tool.not_followed:
        name = _function_in(reason, tool.reachable)
        found.add(Unknown(reason.replace(name, short(name)), tool.reachable[name]) if name else Unknown(reason, ""))
    return found


def _function_in(reason: str, functions: Mapping[str, str]) -> str | None:
    """The longest function name a reason mentions, for example server.run in "DYNAMIC server.run: handler"."""
    best = ""
    for word in re.split(r"[\s(),;=\[\]]+", reason):
        while len(word) > len(best):
            if word in functions:
                best = word
                break
            word = word[:max(word.rfind("."), word.rfind(":"), 0)]
    return best or None


def same_unknown(old: ToolProfile, new: ToolProfile) -> bool:
    """Is what cannot be followed the same as in the approved version?

    Three things have to be equal: all recorded code and settings, because a changed caller can hand something else to the
    unknown part; the function it stands in; and the local code that may stand behind it. A reason without a digest of that
    code, or with a digest of nothing, proves nothing, because something else in the server did change.
    """
    before, after = unknowns(old), unknowns(new)
    return not code_changed(old, new) and not old.followed and bool(after) and after <= before and all(item.digest and _known_behind(item.reason) for item in after)


def _known_behind(reason: str) -> bool:
    found = _BEHIND.search(reason)
    return found is not None and not _NOTHING.startswith(found[1])


def same_unreadable(old: CapabilityProfile, new: CapabilityProfile) -> bool:
    """Are the files that could not be read the same ones? Any of them may stand behind an unknown part, and no digest of that part covers them."""
    return old.unread == new.unread and set(new.parse_errors) <= set(old.parse_errors) and all(re.search(r" #[0-9a-f]+$", error) for error in new.parse_errors)


def reasons_in_words(tool: ToolProfile, most: int = 10) -> str:
    """Why parts could not be followed, one per line, without the digests."""
    return "\n".join(dict.fromkeys(_BEHIND.sub("", reason) for reason in tool.not_followed[:most]))
