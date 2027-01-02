"""What people approved for the code that is running: states, definitions and limits.

Read through the service and kept in memory. When the code on disk changes while the server runs, the process may hold
code of both versions, so a tool must be allowed in each of them.
"""
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from plumbline.common.protocols import Service
from plumbline.common.schemas import ToolState, UpdateDiffReport, VersionRecord
from plumbline.confine.limits import Limits, NoLimits
from plumbline.confine.limits import limits as approved_limits
from plumbline.policy import limits
from plumbline.policy.engine import worst
from plumbline.proxy.definitions import Change, TooDeep, Tool, changes, contradictions, parameters, same, tool_digest, unseen_texts, worth_showing
from plumbline.proxy.responses import UNCHECKED, TextCheck
from plumbline.proxy.texts import Text

MAX_AGE_S = 0.25        # how old states may get when the store cannot say whether something changed
MOST_SHOWN = 200_000    # characters one question can show; a definition that needs more can only be denied
LONGEST_NAME = 120


@dataclass(frozen=True)
class Match:
    """Is a served definition one that was recorded for this version?"""
    ok: bool
    version_id: int = 0
    first: bool = False                     # it is not recorded yet
    accepted: bool = False                  # it does not fit, but a person said yes to exactly this definition
    changes: tuple[Change, ...] = ()        # what contradicts the scan, or differs from the recorded definition
    unseen: tuple[Text, ...] = ()           # other texts that only the server knows
    beyond_scan: tuple[str, ...] = ()       # parts with any text the scan did not see, for the log
    flagged: tuple[Text, ...] = ()          # those that read like an instruction, or could not be checked

    @property
    def parts(self) -> list[str]:
        """Names of what does not fit, for the log."""
        return list(dict.fromkeys([change.part[:80] for change in self.changes] + [text.place[:80] or text.text for text in self.flagged]))


@dataclass
class _Version:
    version_id: int
    scanned: dict[str, Tool]
    served: dict[str, Tool]
    states: dict[str, ToolState] = field(default_factory=dict)
    diff: UpdateDiffReport | None = None


class Approved:
    def __init__(self, service: Service, store: Any, server_id: str, version: VersionRecord, text: TextCheck):
        self.service, self.store, self.server_id, self.text = service, store, server_id, text
        self._lock = threading.RLock()
        self._known: dict[int, _Version] = {}
        self._running: list[_Version] = []                  # oldest first; the last one is on disk now
        self._mark: Any = None
        self._read_at = 0.0
        self.run_also(version)

    # ------------------------------------------------------------ versions and states

    @property
    def version_id(self) -> int:
        return self._running[-1].version_id

    def run_also(self, version: VersionRecord) -> None:
        """This version's code may be in the running process from now on."""
        with self._lock:
            chosen = self._version(version.version_id)
            self._running = [item for item in self._running if item is not chosen] + [chosen]
            self.refresh(force=True)

    def _version(self, version_id: int) -> _Version:
        if version_id not in self._known:
            self._known[version_id] = _Version(version_id, _by_name(self.service.manifest(self.server_id, version_id)),
                                               _by_name(self.store.served_manifest(self.server_id, version_id)))
        return self._known[version_id]

    def refresh(self, force: bool = False) -> bool:
        """Read the states again if a decision, scan or comparison was added since. True when they were read."""
        with self._lock:
            ask = getattr(self.store, "state_mark", None)
            mark = ask(self.server_id) if ask else None
            if not force and (mark == self._mark if ask else time.monotonic() - self._read_at < MAX_AGE_S):
                return False
            for version in self._running:
                version.states = self._states(version.version_id)
                version.diff = self.service.diff(self.server_id, version.version_id)
            self._mark, self._read_at = mark, time.monotonic()
            return True

    def _states(self, version_id: int) -> dict[str, ToolState]:
        states, server = self.service.states(self.server_id, version_id), self.service.server_state(self.server_id, version_id)
        if server.status != "denied":
            return states
        # The start-up code has run for every tool, so a tool that was approved after the denial does not run either.
        return {name: state.model_copy(update={"status": "denied", "reasons": server.reasons}) for name, state in states.items()}

    def state(self, name: str) -> ToolState | None:
        with self._lock:
            return worst([version.states.get(name) for version in self._running])

    def asks_in(self, name: str) -> int:
        """The version a person has to decide about before this tool can run."""
        with self._lock:
            waiting = [version.version_id for version in self._running if (state := version.states.get(name)) and not state.may_run]
            return waiting[-1] if waiting else self.version_id

    def knows(self, name: str) -> bool:
        """Does a tool with this name exist in the code?"""
        with self._lock:
            return any(name in version.scanned or name in version.states for version in self._running)

    def stopped(self) -> list[str]:
        with self._lock:
            return sorted(name for name in self._running[-1].states if (state := self.state(name)) is None or not state.may_run)

    # ------------------------------------------------------------ definitions

    def check(self, name: str, served: Tool) -> Match:
        with self._lock:
            matches = [self._check(version, name, served) for version in reversed(self._running)]
            found = next((match for match in matches if match.ok), matches[0])
            if found.ok or self.store.answered_yes(self.server_id, found.version_id, name, definition_subject(served)) is None:
                return found
            # A yes counts only when the question showed everything it accepts.
            return replace(found, ok=True, first=True, accepted=True) if _question(found, served)[1] else found

    def _check(self, version: _Version, name: str, served: Tool) -> Match:
        number, known, scanned = version.version_id, version.served.get(name), version.scanned.get(name)
        if known is not None and same(served, known):
            return Match(True, number)
        if scanned is None:
            return Match(False, number, changes=(Change("tool", "listed by the server", "not in the code"),))
        state = version.states.get(name)
        if known is None and state and state.status == "carried" and state.approved_version not in (None, number):
            # The approval comes from an older version, and with it everything the server said about the tool then.
            older = self._version(state.approved_version)
            if same(older.scanned.get(name), scanned):
                known = older.served.get(name)
        try:
            differs = tuple(changes(served, known) if known is not None else contradictions(served, scanned))
        except TooDeep:
            return Match(False, number, first=True, flagged=(UNCHECKED,))
        new = unseen_texts(served, known if known is not None else scanned)
        flagged = tuple(self.text.find(new)) if known is None or differs else ()
        return Match(not differs and not flagged, number, first=True, changes=differs, unseen=tuple(worth_showing(new, scanned)), flagged=flagged,
                     beyond_scan=tuple(sorted({str(text.path[0]) for text in new if text.path and not text.is_name})))

    def last_approved(self, name: str) -> Tool | None:
        """The definition a person last approved, as it was served then, or as the scan saw it."""
        with self._lock:
            state = self._running[-1].states.get(name) or self._running[0].states.get(name)
            if state is None or state.approved_version is None:
                return None
            version = self._version(state.approved_version)
            return version.served.get(name) or version.scanned.get(name)

    def drifted(self, name: str, served: Tool) -> bool:
        """Does it differ from what a person last approved?"""
        last = self.last_approved(name)
        if last is None or same(served, last):
            return False
        with self._lock:
            state = self._running[-1].states.get(name)
            recorded = state is not None and state.approved_version is not None and name in self._version(state.approved_version).served
        try:
            return recorded or bool(contradictions(served, last))
        except TooDeep:
            return True

    def question(self, name: str, served: Tool) -> list[str]:
        """What a person is asked about a definition that does not fit: everything a yes to it accepts."""
        return _question(self.check(name, served), served)[0]

    def remember(self, accepted: dict[str, Match], served: dict[str, Tool]) -> set[str]:
        """Record definitions that were accepted for the first time. From now on they have to stay exactly the same.

        Returns the tools for which another session recorded a different definition meanwhile. That one counts.
        """
        refused: set[str] = set()
        with self._lock:
            for number, by_person in {(match.version_id, match.accepted) for match in accepted.values()}:
                tools = {name: served[name] for name, match in accepted.items() if (match.version_id, match.accepted) == (number, by_person)}
                taken = set(self.store.add_served_definitions(self.server_id, number, list(tools.values()), replace=by_person))
                recorded = _by_name(self.store.served_manifest(self.server_id, number)) if taken else {}
                version = self._version(number)
                version.served = {**version.served, **{name: recorded.get(name, tool) if name in taken else tool for name, tool in tools.items()}}
                refused |= taken
        return refused

    # ------------------------------------------------------------ arguments

    def argument_names(self, name: str) -> set[str]:
        with self._lock:
            return set().union(*(parameters(tool) for version in self._running for tool in (version.scanned.get(name), version.served.get(name)) if tool))

    def kept_limit(self, name: str, arguments: dict, source: Path | None) -> tuple[Literal["", "inside", "outside"], str]:
        """Do approved limits make up for what stopped this tool, and are these arguments inside them?"""
        with self._lock:
            stopping = [version for version in self._running if (state := version.states.get(name)) and not state.may_run]
            if not stopping:
                return "", ""
            for version in stopping:
                state, diff = version.states[name], version.diff
                if state.status != "stopped" or diff is None or not limits.covers(diff.tool(name), state.kept_limits, diff.server_findings):
                    return "", ""
        if set(arguments) - self.argument_names(name):
            return "outside", "UNKNOWN_ARGUMENT"
        for version in stopping:
            problem = limits.check_arguments(version.states[name].kept_limits, arguments, source=source)
            if problem:
                return "outside", problem
        return "inside", ""

    def confined(self, name: str, source: Path) -> Limits:
        """What a stopped tool may reach while it waits: what its approved version could. Raises NoLimits if that is not enough."""
        with self._lock:
            if len(self._running) != 1:
                raise NoLimits("the code changed while the server was running")
            version = self._running[0]
            state, diff = version.states.get(name), version.diff.tool(name) if version.diff else None
            if state is None or state.status != "stopped" or diff is None or state.approved_version is None or diff.baseline_version != state.approved_version:
                raise NoLimits("there is no approved version of this tool to take limits from")
            old, new = (self.service.profile(self.server_id, number) for number in (state.approved_version, version.version_id))
            return approved_limits(old.tool(name) if old else None, new.tool(name) if new else None, diff, version.diff.server_findings, source)

    def operations(self, name: str) -> set[str]:
        """What the scan found this tool doing. Empty also when the scan could not tell."""
        found: set[str] = set()
        with self._lock:
            for version in self._running:
                profile = self.service.profile(self.server_id, version.version_id)
                tool = profile.tool(name) if profile else None
                if tool:
                    found |= {sink.kind for sink in tool.observed.sinks} | {path.operation for path in tool.paths if path.operation}
        return found


def definition_subject(served: Tool) -> str:
    """Names one definition in the store, so that a yes counts for this one and no other."""
    return f"definition:{tool_digest(served)}"


def _question(match: Match, served: Tool) -> tuple[list[str], bool]:
    """The reasons to show, and whether they are complete. The screens refuse a yes when a part is cut or left out."""
    lines = [("SERVED_TEXT_SUSPICIOUS", f"This text in the {_name(text.place)} reads like an instruction", text.text) for text in match.flagged if text is not UNCHECKED]
    for change in match.changes:
        lines.append(("MANIFEST_DRIFT", f"The running server now gives this {_name(change.part)}", change.now))
        lines.append(("MANIFEST_DRIFT", f"Before, or in the code, the {_name(change.part)} was", change.before))
    shown = {text for _, _, text in lines}
    lines += [("MANIFEST_DRIFT", f"The code does not have this {_name(text.place)}", text.text) for text in match.unseen if text.text not in shown]
    end, room, reasons = f"(definition {tool_digest(served)})", MOST_SHOWN, []
    missing = sum(text is UNCHECKED for text in match.flagged) + sum(len(change.part) > LONGEST_NAME for change in match.changes)
    complete = not missing
    for position, (code, label, text) in enumerate(lines):
        room -= len(code) + len(label) + len(end) + 10
        if room < 100:
            missing, complete = missing + len(lines) - position, False
            break
        if len(text) > room:
            text, complete = f"{text[:room]}… ({len(text) - room:,} more characters)", False
        room -= len(text)
        reasons.append(f"{code}: {label}: {text} {end}")
    return reasons + ([f"MANIFEST_DRIFT: {missing} more parts are not shown {end}"] if missing else []), complete


def _by_name(tools: list[Tool] | None) -> dict[str, Tool]:
    return {tool["name"]: tool for tool in tools or [] if isinstance(tool, dict) and isinstance(tool.get("name"), str)}


def _name(part: str) -> str:
    """A place inside a definition, on one line and without what separates the parts of a reason."""
    return " ".join(part.replace(":", " ").split())[:LONGEST_NAME] or "the definition"
