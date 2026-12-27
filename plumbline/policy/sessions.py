"""Optional, bounded memory of one session, to notice a read that is followed by a send.

Off by default (experiment E10). It can only add a question for a person. It looks at what Plumbline knows about each
tool and at copied text, so it does not notice text that was encoded, translated or summarised in between, tools whose
operations are not known, or anything outside the last few calls. Kept in memory only; result text is never logged.
"""
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

READS = {"fs_read", "credential_read"}
SENDS = {"network_write"}
FETCHES = {"network_read"}
MAX_TEXT = 200_000
MAX_MARKS = 20_000

_WORD = re.compile(r"[^\s\"'`<>(){}\[\],;]+")
_PLAIN = re.compile(r"[A-Za-z][a-z]*")     # an ordinary word is not evidence that text was copied


@dataclass
class _Read:
    call: int
    marks: set[str] = field(default_factory=set)


class SessionHistory:
    def __init__(self, window: int):
        self.window = window
        self.calls = 0
        self.reads: deque[_Read] = deque(maxlen=window)

    def signals(self, operations: Iterable[str], arguments: object) -> tuple[str, ...]:
        """Questions this call raises, given what ran before. Looks only; `ran` records the call."""
        operations = set(operations)
        recent = [read for read in self.reads if self.calls - read.call <= self.window]
        if not recent or not operations & (SENDS | FETCHES):
            return ()
        marks = text_marks(strings(arguments))
        copied = any(read.marks & marks for read in recent)
        if operations & SENDS:
            return ("READ_THEN_SEND", "RESULT_TEXT_IN_ARGUMENTS") if copied else ("READ_THEN_SEND",)
        # A plain fetch after a read is ordinary; it matters when the address carries what was read.
        return ("RESULT_TEXT_IN_ARGUMENTS",) if copied else ()

    def ran(self, operations: Iterable[str]) -> object | None:
        """Record a call that was let through. Returns a handle for its result when the tool reads."""
        self.calls += 1
        if not set(operations) & READS:
            return None
        read = _Read(self.calls - 1)
        self.reads.append(read)
        return read

    @staticmethod
    def result(read: object | None, texts: Iterable[str]) -> None:
        if isinstance(read, _Read):
            read.marks = text_marks(texts)


def text_marks(texts: Iterable[str]) -> set[str]:
    """Pieces of text that are unlikely to appear twice by chance: long mixed words, and runs of five words."""
    marks: set[str] = set()
    left = MAX_TEXT
    for text in texts:
        words = _WORD.findall(text[:left].casefold() if left > 0 else "")
        original = _WORD.findall(text[:left] if left > 0 else "")
        left -= len(text)
        marks.update(word for word, raw in zip(words, original) if len(word) >= 12 and not _PLAIN.fullmatch(raw))
        marks.update(" ".join(words[at:at + 5]) for at in range(len(words) - 4))
        if len(marks) > MAX_MARKS or left <= 0:
            break
    return marks


def strings(value: object, depth: int = 0) -> list[str]:
    """Every text inside a JSON value."""
    if isinstance(value, str):
        return [value]
    if depth > 20:
        return []
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings(item, depth + 1)]
    return [text for item in value for text in strings(item, depth + 1)] if isinstance(value, list) else []
