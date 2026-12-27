"""The answer to tools/list: compare every definition, and pass on only what was approved.

A tool that is stopped or denied is still shown, with the definition a person last approved. One that was never
approved is left out. The client therefore never reads a definition that nobody has seen.
"""
import re
import threading
from typing import Any

from plumbline.common.schemas import Verdict
from plumbline.proxy.approved import Approved, Match
from plumbline.proxy.audit import EventLog, printable
from plumbline.proxy.definitions import Tool, same

# Parts of the answer that are passed on, apart from the tools. Anything else has no meaning in the protocol.
RESULT_PARTS = ("resultType", "ttlMs", "cacheScope")
CURSOR = re.compile(r"[!-~]{1,1024}")      # a token, not a text
MAX_NAME = 256
CHECK_S = 2.0                               # for the texts beside the tools


class NotAList(ValueError):
    """The server's answer is not a tool list, so nothing in it can be compared."""


class ToolList:
    """What the server lists now. A listing may span several pages; a tool counts once its page was compared."""

    def __init__(self, approved: Approved, log: EventLog):
        self.approved, self.log = approved, log
        self.verified = False
        self.generation = 0
        self._tools: dict[str, Tool] = {}
        self._conflicts: set[str] = set()
        self._lock = threading.Lock()

    def outdated(self) -> None:
        """The server said that its tools changed. No call runs until the list was requested and compared again."""
        with self._lock:
            self.generation += 1
            self.verified = False

    def knows(self, name: str) -> bool:
        with self._lock:
            return name in self._tools

    def get(self, name: str) -> tuple[Tool | None, bool]:
        """The definition listed now, and whether the name stands for more than one."""
        with self._lock:
            return self._tools.get(name), name in self._conflicts

    def answer(self, result: dict[str, Any], *, first_page: bool, generation: int) -> dict[str, Any]:
        """The result to pass on. `generation`: which announcement of changes the request came after."""
        listed = result.get("tools")
        if not isinstance(listed, list):
            raise NotAList
        page, dropped = self._take(listed, first_page, generation)
        self.approved.refresh()
        matches = {name: self.approved.check(name, tool) for name, tool in page.items()}
        runs = {name for name in page if (state := self.approved.state(name)) and state.may_run and matches[name].ok and name not in self._conflicts}
        # Another session may have recorded a different definition for the first time. That one counts then.
        for name in self.approved.remember({name: matches[name] for name in runs if matches[name].first}, page):
            runs.discard(name)
            matches[name] = self.approved.check(name, page[name])
        out, reasons, worst, details = [], [], "ALLOW", {"old_definition_sent": [], "left_out": [], "differs": [], "not_in_scan": []}
        for name, tool in page.items():
            if name in runs:
                out.append(tool)
                if matches[name].beyond_scan:
                    details["not_in_scan"].append(f"{name}: {', '.join(matches[name].beyond_scan)}")
                continue
            old = self.approved.last_approved(name)
            if old is not None:
                out.append(old)
            details["left_out" if old is None else "old_definition_sent"].append(name)
            found, grade = self._why(name, tool, matches[name], details)
            reasons += found
            worst = "BLOCK" if "BLOCK" in (worst, grade) else "REVIEW"
        kept, problems = self._beside_the_tools(result)
        reasons += problems + (["MALFORMED_TOOL"] if dropped else [])
        worst = "REVIEW" if reasons and worst == "ALLOW" else worst
        summary = {"listed": f"{len(listed)} tools", **{key: _names(names) for key, names in details.items() if names}}
        self.log.add("tools/list", worst, list(dict.fromkeys(reasons)) or ["PIN_MATCH"], args_summary=summary)
        if worst != "ALLOW" and "ttlMs" in kept:
            kept["ttlMs"] = 0                       # a decision may change this answer at any time
        return {**kept, "tools": out}

    def _why(self, name: str, tool: Tool, match: Match, details: dict[str, list[str]]) -> tuple[list[str], Verdict]:
        """Why a definition is not passed on, and how serious that is."""
        state, reasons = self.approved.state(name), []
        if name in self._conflicts:
            reasons.append("DUPLICATE_TOOL")
        if state is None:
            return [*reasons, "UNKNOWN_TOOL"], "REVIEW"
        if not state.may_run:
            reasons.append("DENIED_BY_PERSON" if state.status == "denied" else "TOOL_STOPPED")
        if not match.ok or self.approved.drifted(name, tool):
            reasons.append("SERVED_TEXT_SUSPICIOUS" if match.flagged else "MANIFEST_DRIFT")
            details["differs"].append(f"{name}: {', '.join(match.parts)}" if match.parts else name)
        serious = name in self._conflicts or not match.ok or (state.grade == "BLOCK" and not state.may_run)
        return reasons, "BLOCK" if serious else "REVIEW"

    def _beside_the_tools(self, result: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """What comes with the list. A text here has not been approved by anybody, so nothing suspicious is passed on."""
        kept, problems = {part: result[part] for part in RESULT_PARTS if isinstance(result.get(part), (str, int))}, []
        cursor = result.get("nextCursor")
        if isinstance(cursor, str) and CURSOR.fullmatch(cursor) and not self.approved.text.find(cursor, CHECK_S):
            kept["nextCursor"] = cursor
        elif cursor is not None:
            problems.append("MALFORMED_CURSOR")
        if "_meta" in result:
            if self.approved.text.find(result["_meta"], CHECK_S):
                problems.append("SERVED_TEXT_SUSPICIOUS")
            else:
                kept["_meta"] = result["_meta"]
        return kept, problems

    def _take(self, listed: list[Any], first_page: bool, generation: int) -> tuple[dict[str, Tool], int]:
        page: dict[str, Tool] = {}
        dropped = 0
        with self._lock:
            if first_page:
                self._tools, self._conflicts = {}, set()
                self.verified = generation == self.generation
            for tool in listed:
                name = tool.get("name") if isinstance(tool, dict) else None
                if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME or printable(name) != name:
                    dropped += 1
                    continue
                if name in self._tools and not same(self._tools[name], tool):
                    self._conflicts.add(name)       # a client may use the first or the last one
                self._tools.setdefault(name, tool)
                page.setdefault(name, tool)
        return page, dropped


def _names(names: list[str], shown: int = 20) -> str:
    text = "; ".join(printable(name[:160]) for name in names[:shown])
    return text + (f" and {len(names) - shown} more" if len(names) > shown else "")
