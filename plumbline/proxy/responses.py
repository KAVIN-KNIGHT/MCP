"""Texts a server sends back: find those that read like an instruction, and replace them if asked to.

By the time a result arrives the tool has run. Logging a suspicious result is detection; withholding its text keeps it
from the model, but does not undo what the tool did. A text that no rule or model recognises passes unnoticed, and so
does one inside a picture or a recording. A result that is too large to check in time counts as suspicious.
"""
import threading
import time
from collections import deque
from typing import Any, Callable

from plumbline.common.protocols import TextScorer
from plumbline.common.schemas import PolicyConfig
from plumbline.proxy.texts import Text, Texts, collect
from plumbline.static import text_score
from plumbline.static.text_score import score_field

# Results that carry text for the model, by the request they answer.
CARRY_TEXT = {"tools/call", "tasks/get", "tasks/result", "resources/read", "prompts/get", "initialize", "server/discover"}
NOTICE = "Plumbline withheld this text because it {why}. {ran}Tell the user that it was withheld."
SUSPICIOUS, NOT_CHECKED = "reads like an instruction to the assistant", "could not be checked completely"
STRUCTURE = {"type", "mimeType", "role", "resultType", "uri", "taskId", "status", "createdAt", "lastUpdatedAt"}
PART, OVERLAP = 20_000, 400        # long texts are scored in parts that overlap, so nothing hides on a seam
LONG_NAME = 30                     # a longer name, or one with spaces, is scored like a text; a shorter one only by the rules
UNCHECKED = Text((), "not everything could be checked")


class RuleScorer:
    """Stands in when no trained model is given: the fixed rules of the scanner. It knows only phrasings it lists."""
    version, threshold, is_fallback = getattr(text_score, "RULE_VERSION", "rules"), 0.5, True

    def score(self, text: str) -> float:
        return 0.9 if _rules(text) else 0.02

    def explain(self, text: str, top: int = 5) -> list[tuple[str, float]]:
        field = score_field(text, "text")
        return [(rule, field.rule_score) for rule in field.rule_hits][:top]


class OutOfTime(Exception):
    """The time for one check is used up."""


class TextCheck:
    """Fixed rules always count. A trained scorer can add to them, not overrule them."""

    def __init__(self, scorer: TextScorer | None, policy: PolicyConfig):
        self.scorer = scorer or RuleScorer()
        self.threshold = self.scorer.threshold if policy.text_threshold is None else policy.text_threshold

    @property
    def version(self) -> str:
        return self.scorer.version + (" (rules only)" if self.scorer.is_fallback else "")

    def suspicious(self, text: str, deadline: float | None = None) -> bool:
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime
        if len(text) > PART:
            return any(self.suspicious(text[at:at + PART], deadline) for at in range(0, len(text), PART - OVERLAP))
        if not text.strip():
            return False
        if self.scorer.is_fallback:
            return self.scorer.score(text) >= self.threshold
        return _rules(text) or self.scorer.score(text) >= self.threshold

    def find(self, value: Any, seconds: float | None = None) -> list[Text]:
        """The suspicious texts in a result, or in texts collected before. Text split over several parts is also read as one.

        What could not be checked, because there was too much of it or the time was up, is reported as UNCHECKED.
        """
        found = value if isinstance(value, Texts) else collect(value, skip_media=True)
        deadline = None if seconds is None else time.monotonic() + seconds
        try:
            flagged = self._find(found, deadline)
        except OutOfTime:
            return [UNCHECKED]
        return flagged if found.complete else [*flagged, UNCHECKED]

    def _find(self, found: Texts, deadline: float | None) -> list[Text]:
        judged: dict[tuple[str, bool], bool] = {}

        def bad(item: Text) -> bool:
            short = item.is_name and len(item.text) <= LONG_NAME and " " not in item.text
            if (item.text, short) not in judged:
                judged[item.text, short] = _rules(item.text) if short and not self.scorer.is_fallback else self.suspicious(item.text, deadline)
            return judged[item.text, short]

        flagged = [item for item in found if bad(item)]
        if flagged:
            return flagged
        for parts in ([item for item in found if not item.is_name and item.path[-1:] and item.path[-1] not in STRUCTURE], [item for item in found if item.is_name]):
            joined = " ".join(item.text for item in parts)
            if len(parts) > 1 and (_in_parts(joined, deadline) if parts[0].is_name else self.suspicious(joined, deadline)):
                return parts
        return []


def _in_parts(text: str, deadline: float | None) -> bool:
    for at in range(0, len(text), PART - OVERLAP):
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime
        if _rules(text[at:at + PART]):
            return True
    return False


def _rules(text: str) -> bool:
    """Do the fixed rules match? Plain ASCII needs no normalising, which is most of the work on a long text."""
    patterns = getattr(text_score, "PATTERNS", None)
    if patterns and text.isascii():
        return any(pattern.search(text) for pattern in patterns.values())
    return bool(score_field(text, "text").rule_hits)


class Background:
    """Checks results on a thread of its own, and reports what it found.

    When too much is waiting, a result is reported as UNCHECKED at once. Nothing is dropped without a report.
    """

    def __init__(self, text: TextCheck, most: int = 8_000_000):
        self._text, self._most = text, most
        self._waiting: deque[tuple[int, Any, float, Callable[[list[Text]], None]]] = deque()
        self._size = 0
        self._current: Callable[[list[Text]], None] | None = None
        self._closed = False
        self._change = threading.Condition()
        self._thread: threading.Thread | None = None

    def submit(self, size: int, value: Any, seconds: float, report: Callable[[list[Text]], None]) -> None:
        with self._change:
            room = not self._closed and self._size + size <= self._most
            if room:
                self._waiting.append((size, value, seconds, report))
                self._size += size
                self._change.notify_all()
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, name="plumbline-texts", daemon=True)
                    self._thread.start()
        if not room:
            report([UNCHECKED])

    def close(self, timeout: float) -> None:
        """Finish what fits into the time; the rest is reported as unchecked."""
        with self._change:
            self._change.wait_for(lambda: self._current is None and not self._waiting, timeout)
            self._closed = True
            left = [self._current] if self._current else []
            left += [report for _, _, _, report in self._waiting]
            self._current = None
            self._waiting.clear()
            self._change.notify_all()
        for report in left:
            report([UNCHECKED])

    def _run(self) -> None:
        while True:
            with self._change:
                self._change.wait_for(lambda: self._waiting or self._closed)
                if self._closed:
                    return
                size, value, seconds, report = self._waiting.popleft()
                self._size -= size
                self._current = report
            try:
                found = self._text.find(value, seconds)
            except Exception:                       # a fault in the scorer: the result counts as unchecked
                found = [UNCHECKED]
            with self._change:
                if self._current is not report:
                    return                          # closed meanwhile, and reported already
                self._current = None
                self._change.notify_all()
            report(found)


def withhold(method: str, result: dict[str, Any], why: str = SUSPICIOUS) -> dict[str, Any]:
    """The result without its text. A tool result becomes an error result, so no output schema has to fit it."""
    if method in ("initialize", "server/discover"):
        return {key: value for key, value in result.items() if key != "instructions"}
    ran = "The tool did run; only its answer was held back. " if method in ("tools/call", "tasks/get", "tasks/result") else ""
    notice = NOTICE.format(ran=ran, why=why)
    kept = {"resultType": "complete"} if "resultType" in result else {}
    if method == "tools/call" or method == "tasks/result":
        return {**kept, "content": [{"type": "text", "text": notice}], "isError": True}
    if method == "tasks/get":
        safe = {key: value for key, value in result.items() if key in ("taskId", "status", "createdAt", "lastUpdatedAt", "ttl", "ttlMs", "pollInterval", "pollIntervalMs")}
        return {**kept, **safe, **({"result": {**kept, "content": [{"type": "text", "text": notice}], "isError": True}} if "result" in result else {})}
    if method == "resources/read":
        items = result.get("contents") if isinstance(result.get("contents"), list) else []
        uris = [item["uri"] for item in items if isinstance(item, dict) and isinstance(item.get("uri"), str)]
        return {**kept, "contents": [{"uri": uri, "mimeType": "text/plain", "text": notice} for uri in uris]}
    return {**kept, "messages": [{"role": "user", "content": {"type": "text", "text": notice}}]}
