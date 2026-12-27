"""Decide, tool by tool, whether an approval still holds after an update, and say why.

Every tool is compared with the version a person approved for it, so small steps cannot add up unnoticed.
Two comparisons work together: what each argument can reach (precise) and the checks in all reachable code (broad).

COSMETIC lets an approval carry over, so it is given in one place only (`_ToolComparison._carry_over`). It needs the code
of the tool recorded for both versions, and an explanation for every difference between the two records. Evidence that is
missing on either side leads to REVIEW.

This sees only what the scanner recorded. A change of the code that leaves the record equal is COSMETIC; the list of
calls is there to make such changes rare, and it cannot rule them out. COSMETIC does not mean that a tool is safe.
"""
import re
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from typing import Callable, Iterable, Mapping

from plumbline.common.hashing import tool_hash
from plumbline.common.protocols import TextScorer
from plumbline.common.schemas import ArgumentPath, CapabilityProfile, Change, Finding, Grade, KeptLimit, ToolDiff, ToolProfile, UpdateDiffReport
from plumbline.static.text_score import score_field
from plumbline.update import wording
from plumbline.update.calls import CallComparison, lines
from plumbline.update.checks import CONFIGURED, CheckId, compare_checks, explained, vague, value_change
from plumbline.update.definition import compare_definition, spaced, texts
from plumbline.update.disclosure import disclosure
from plumbline.update.expressions import atoms, entries, names, only_version_differs, same_value
from plumbline.update.followed import changed_constants, code_changed, reachable_code, reasons_in_words, same_source, same_unknown, same_unreadable
from plumbline.update.reach import ReachComparison, operations, target_key
from plumbline.update.wording import CLAIMS, DOES, code, listed, series

WORST: dict[Grade, int] = {"BLOCK": 0, "REVIEW": 1, "COSMETIC": 2}
CODE_ORDER = ["CLAIM_VIOLATED", "NEW_OPERATION", "NEW_REACH", "CHECK_REMOVED", "TOOL_ADDED", "NEW_TARGET", "CHECK_CHANGED", "EVIDENCE_LOST", "NEW_UNKNOWN_CALL", "CALL_CHANGED",
              "NEW_TEXT", "SCHEMA_WIDENED", "DEFINITION_CHANGED", "NOT_FOLLOWED", "STARTUP_CHANGED", "UNREAD_FILE_CHANGED", "DEPENDENCY_CHANGED", "CHECK_ADDED", "TOOL_REMOVED"]
# Operations that contradict a hint, and the value that makes the hint a promise.
PROMISES = {"readOnlyHint": (True, ("fs_write", "fs_delete", "exec", "network_write")), "destructiveHint": (False, ("fs_delete", "exec", "fs_write")),
            "openWorldHint": (False, ("network_write", "network_read"))}
HOST = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"/?#]+", re.I)
QUOTES = "'\""
NOT_RECORDED = "not recorded"       # unlike "?", with which the scanner says that it cannot tell
PLACE = re.compile(r"['\"](?:/|~/|[A-Za-z]:\\)[^'\"]*['\"]")


@dataclass(frozen=True)
class Baseline:
    """The version a person approved for a tool, or for the server as a whole."""
    version_id: int | None
    profile: CapabilityProfile
    manifest: list[dict]

    @cached_property
    def definitions(self) -> dict[str, dict]:
        return _by_name(self.manifest)


def compare_update(baselines: Mapping[str, Baseline], server_baseline: Baseline, update: CapabilityProfile,
                   manifest: list[dict], *, to_version: int | None = None, text_scorer: TextScorer | None = None) -> UpdateDiffReport:
    """Compare every tool with its own approved version. A tool that is missing from `baselines` is new."""
    judge = _suspicious(text_scorer)
    definitions = _by_name(manifest)
    tools = []
    for tool in update.tools:
        baseline = baselines.get(tool.name)
        old = baseline.profile.tool(tool.name) if baseline else None
        if old is None:
            tools.append(_added(tool, definitions.get(tool.name), server_baseline, judge))
        else:
            tools.append(_compared(old, tool, baseline, update, definitions.get(tool.name), judge))
    for name in set(baselines) - {tool.name for tool in update.tools}:
        old = baselines[name].profile.tool(name)
        gone = Finding(code="TOOL_REMOVED", grade="COSMETIC", detail="Plumbline no longer finds this tool in the server, so its approval is not used.")
        tools.append(ToolDiff(tool=name, grade="COSMETIC", findings=[gone], baseline_version=baselines[name].version_id, paths_before=old.paths if old else []))
    tools.sort(key=lambda tool: tool.tool)
    server = _server_findings(server_baseline.profile, update, bool(baselines))
    return UpdateDiffReport(
        old_hash=server_baseline.profile.source_hash, new_hash=update.source_hash, grade=worst([*(tool.grade for tool in tools), *(finding.grade for finding in server)]),
        changes=_changes(tools, server), server_id=update.server_id, from_version=server_baseline.version_id, to_version=to_version, tools=tools, server_findings=server)


def _compared(old: ToolProfile, new: ToolProfile, baseline: Baseline, *rest) -> ToolDiff:
    """The scanned code decides the texts that are compared here. One that breaks the comparison costs its tool a question, never the check of the server."""
    try:
        return _ToolComparison(old, new, baseline, *rest).result()
    except Exception as error:                      # whatever went wrong, nothing was compared
        found = Finding(code="NOT_FOLLOWED", grade="REVIEW", detail="Plumbline could not compare this tool with the approved version, so it cannot tell what changed.", after=type(error).__name__)
        return ToolDiff(tool=new.name, grade="REVIEW", findings=[found], baseline_version=baseline.version_id, code_changed=True, followed=new.followed, paths_before=old.paths, paths_after=new.paths)


def compare_versions(approved: Baseline, update: CapabilityProfile, manifest: list[dict], **kwargs) -> UpdateDiffReport:
    """The same comparison when every tool has the same approved version."""
    return compare_update({tool.name: approved for tool in approved.profile.tools}, approved, update, manifest, **kwargs)


def worst(grades: Iterable[Grade]) -> Grade:
    return min(grades, key=WORST.__getitem__, default="COSMETIC")


# ---------------------------------------------------------------- one tool

class _ToolComparison:
    def __init__(self, old: ToolProfile, new: ToolProfile, baseline: Baseline, update: CapabilityProfile, definition: dict | None, suspicious: Callable[[str], bool]):
        self.old, self.new, self.baseline, self.update, self.suspicious = old, new, baseline, update, suspicious
        self.old_definition, self.definition = baseline.definitions.get(old.name), definition
        self.same_source = same_source(baseline.profile, update)
        self.same_unknown = same_unknown(old, new) and same_unreadable(baseline.profile, update)
        self.findings: list[Finding] = []
        self.kept: list[KeptLimit] = []
        self.compared: set[str] = set()          # settings the comparison of checks has looked at
        self.proven: set[str] = set()            # approved checks and settings that are certainly no weaker in the update

    def result(self) -> ToolDiff:
        self._definition()
        self._claims()
        if not self.same_source and self._comparable():
            self.reach = ReachComparison(self.old, self.new)
            self.findings += self.reach.findings
            self._checks()
            self._looked_at()
            self._constants()
            self._texts()
            self._followed()
            self._calls()
            self._keep_limits()
        self._carry_over()
        findings = in_order(self.findings)
        grade = worst(finding.grade for finding in findings)
        show = grade != "COSMETIC" or self.old.paths != self.new.paths
        description = (self.definition or {}).get("description") or ""
        return ToolDiff(
            tool=self.new.name, grade=grade, findings=findings, baseline_version=self.baseline.version_id, code_changed=not self.same_source and code_changed(self.old, self.new),
            definition_changed=self._definition_changed(), followed=self.new.followed,
            disclosure=disclosure(description, findings, self.new.declared.annotations.get("readOnlyHint") is True),
            paths_before=self.old.paths if show else [], paths_after=self.new.paths if show else [], kept_limits=self.kept)

    def _add(self, finding: str, grade: Grade, detail: str, before: str = "", after: str = "", **where) -> None:
        self.findings.append(Finding(code=finding, grade=grade, detail=detail, before=before[:2_000], after=after[:2_000], **where))

    # ------------------------------------------------------------ the decision

    def _carry_over(self) -> None:
        """The only place where an approval may carry over: without a finding that asks, there has to be proof that nothing got worse.

        It does not trust the rules above to have reported a difference: whatever they did not prove harmless is asked about here.
        """
        if any(finding.grade != "COSMETIC" for finding in self.findings) or self.same_source:
            return
        gaps = self._gaps()
        if gaps:
            self._add("NOT_FOLLOWED", "REVIEW", "Plumbline cannot show that this tool still does the same, because part of what it needs to compare is missing.", "", "\n".join(gaps))

    def _gaps(self) -> list[str]:
        old, new, reach = self.old, self.new, self.reach
        gaps = [f"no code recorded for the {side}" for side, tool in (("approved version", old), ("update", new)) if not tool.reachable]
        gaps += [f"check not compared: {raw}" for raw in sorted(set(old.checks) - set(new.checks) - self.proven)]
        # An argument that meets conditions in code without a single recorded check: the list of checks is probably missing.
        gaps += [f"no checks recorded for the {side}" for side, tool in (("approved version", old), ("update", new))
                 if not tool.checks and any(raw.startswith("if:") for path in tool.paths for raw in path.checks)]
        gaps += [f"not compared: {route}" for key, route in reach.after.items() if not route.same_as(reach.before.get(key)) and key not in reach.proven]
        gaps += [f"operation without a path: {kind}" for kind in sorted(operations(old) - {route.operation for route in reach.before.values()}) if code_changed(old, new)]
        gaps += [f"target not known: {kind}" for kind, _ in reach.unclear()]
        gaps += [f"no longer seen: {route}" for key, route in reach.before.items() if key not in reach.after and (not new.followed or not reach.after)]
        same_code = reachable_code(old) == reachable_code(new)
        gaps += [f"setting not compared: {name}" for name in sorted(changed_constants(old, new) - self.proven)
                 if same_code or (name in old.constants and name in new.constants)]         # new code may bring or drop settings; unchanged code cannot
        gaps += ["the update was not followed"] if not new.followed and not self.same_unknown else []
        gaps += [f"claim not confirmed: {hint}" for hint, state in sorted(new.annotation_check.items()) if state not in ("verified", old.annotation_check.get(hint)) and _promised(new, hint)]
        gaps += [f"looks at other arguments: {raw}" for raw in self._other_arguments()]
        gaps += [f"call not compared: {call.text}" for call in (*self.calls.gone, *self.calls.came)]
        gaps += ["the calls are not recorded for both versions"] if not self.calls.recorded and code_changed(old, new) else []
        gaps += [f"value not known: {name}" for name in self._unsure()]
        gaps += ["the definition changed"] if self._definition_changed() and not any(finding.code == "DEFINITION_CHANGED" for finding in self.findings) else []
        return gaps

    # ------------------------------------------------------------ what the client sees

    def _definition_changed(self) -> bool:
        if self.old_definition is not None and self.definition is not None:
            return tool_hash(self.old_definition) != tool_hash(self.definition)
        return self.old.declared != self.new.declared

    def _definition(self) -> None:
        old, new = self.old_definition, self.definition
        if old is not None and new is not None:
            self.findings += compare_definition(old, new, self.suspicious)
        if any(finding.code in ("DEFINITION_CHANGED", "SCHEMA_WIDENED") for finding in self.findings):
            return
        # The profile keeps its own summary of the definition, so a gap in one of the two shows.
        if self.old.declared != self.new.declared:
            self._add("DEFINITION_CHANGED", "REVIEW", "The definition of this tool changed.", self.old.declared.model_dump_json(), self.new.declared.model_dump_json())
        elif not self.same_source and any(tool is None or "inputSchema" not in tool for tool in (old, new)):
            self._add("NOT_FOLLOWED", "REVIEW", "The full definition of this tool is not recorded for both versions, so Plumbline cannot tell whether it changed.")

    def _claims(self) -> None:
        """A promise is only as good as the record that the code keeps it."""
        promised = {hint for hint in PROMISES if self.new.declared.annotations.get(hint) is PROMISES[hint][0]}
        for hint in sorted({*self.old.annotation_check, *self.new.annotation_check, *promised}):
            was, now = self.old.annotation_check.get(hint), self.new.annotation_check.get(hint)
            if not _promised(self.new, hint):
                continue
            if now is None and hint in promised and not self.same_source and was != "verified":
                self._add("EVIDENCE_LOST", "REVIEW", f"The tool says that {CLAIMS.get(hint, code(hint))}, but there is no record of a check of that for the update.", f"{hint}: {was or 'not checked'}", f"{hint}: not checked")
                continue
            says = f"The tool says that {CLAIMS.get(hint, code(hint))}"
            if now == "violated" and (was != "violated" or not _promised(self.old, hint)):
                does = next((DOES[kind] for kind in PROMISES.get(hint, (None, ()))[1] if kind in operations(self.new)), "does something else")
                self._add("CLAIM_VIOLATED", "BLOCK", f"{says}, but its code now {does}.", f"{hint}: {was}", f"{hint}: {now}")
            elif was != now and was in ("verified", None) and now not in ("verified", "violated") and _promised(self.old, hint):
                lost = "The approved code agreed with that; for the update this can no longer be checked." if was \
                    else "That could not be compared with the approved version, and it cannot be checked for the update."
                self._add("EVIDENCE_LOST", "REVIEW", f"{says}. {lost}", f"{hint}: {was}", f"{hint}: {now or 'not checked'}")

    # ------------------------------------------------------------ what the code does

    def _comparable(self) -> bool:
        """Records made by different analyzers differ even when the code does not."""
        old, new = self.baseline.profile, self.update
        if (old.schema_version, old.analysis_version) == (new.schema_version, new.analysis_version):
            return True
        self._add("NOT_FOLLOWED", "REVIEW", "The approved version was recorded by a different version of the analyzer, so its code cannot be compared with the update; scan it again.",
                  old.analysis_version, new.analysis_version)
        return False

    def _checks(self) -> None:
        reach = self.reach
        old, new = reach.old_checks, reach.new_checks
        told = {atom for raw in reach.told if raw in old.ids for atom in atoms(old.ids[raw].detail) or ()}
        outcomes, added = compare_checks(old, new, reach.renamed_helpers)
        fresh = []
        for outcome in outcomes:
            check = outcome.check
            if check.kind == "limit":
                self.compared.add(check.name)
            if outcome.result == "kept" or self._told(check, reach.told, told):
                continue
            # Only the way of one argument can prove that a rewritten condition is stricter, and only where it stands once.
            if check.raw in reach.stricter and (check.kind == "other" or old.conditions.get(check.detail) == 1):
                outcome = reach.stricter[check.raw]
            fresh.append(outcome)
        self.proven |= {name for outcome in (*(item for item in outcomes if item.result == "kept"), *(item for item in fresh if item.result == "stricter"))
                        for name in (outcome.check.raw, *([outcome.check.name] if outcome.check.kind == "limit" else []))}
        fresh += [outcome for raw, outcome in sorted(reach.stricter.items()) if raw not in old.ids and outcome.check.kind != "limit"]      # known only on the way of an argument
        self.findings += wording.check_findings(fresh)
        if added:
            self._add("CHECK_ADDED", "COSMETIC", wording.added(added), "", "\n".join(check.raw for check in added))

    def _looked_at(self) -> None:
        """An equal condition says little when it looks at another argument: `if user not in ADMINS` became `if note not in ADMINS`."""
        for raw, (gone, came) in self._other_arguments().items():
            self._add("CHECK_CHANGED", "REVIEW", wording.looked_at(self.reach.new_checks.ids[raw], gone, came), "\n".join([raw, *gone]), "\n".join([raw, *came]))

    def _other_arguments(self) -> dict[str, tuple[list[str], list[str]]]:
        """Checks with an equal text on both sides, and the arguments of the places that are gone and new. More places with the same check are no loss."""
        if not code_changed(self.old, self.new):
            return {}
        found = {}
        for raw in sorted(set(self.old.checks) & set(self.new.checks) & (set(self.old.checked) | set(self.new.checked))):
            before, after = (Counter(self._names(place, renamed) for place in tool.checked.get(raw, [NOT_RECORDED]))
                             for tool, renamed in ((self.old, {}), (self.new, self.reach.renamed)))
            if before - after or before["?"]:           # unknown in both versions proves nothing
                found[raw] = sorted((before - after).elements()), sorted((after - before).elements())
        return found

    @staticmethod
    def _names(place: str, renamed: Mapping[str, str]) -> str:
        """The arguments of one place, with the names of the approved version."""
        return ",".join(sorted(renamed.get(name, name) for name in place.split(",")))

    @staticmethod
    def _told(check: CheckId, raw: set[str], conditions: set) -> bool:
        """Did a finding about an argument already speak of this check?"""
        parts = atoms(check.detail) if check.kind == "condition" else None
        return check.raw in raw or (bool(parts) and parts <= conditions)

    def _constants(self) -> None:
        """Settings the tool uses outside its checks. One that changed has an unclear effect, unless only a version number did."""
        named = {name for text in self.reach.old_checks.conditions for name in names(text)}
        self.compared |= {name for name in changed_constants(self.old, self.new) if name in self.reach.old_checks.limits or name in named}
        passive = self._passive() - self.compared
        self.proven |= passive
        told = "\n".join(finding.after for finding in self.findings if finding.code == "NEW_TARGET")
        known_hosts = _hosts([*self.old.constants.values(), *(path.target or "" for path in self.old.paths)])
        for name, after in sorted(self.new.constants.items()):
            hosts = sorted(host for host in _hosts([after]) - known_hosts if host not in told)
            if hosts and name not in passive and after != self.old.constants.get(name):
                self.compared.add(name)
                self._add("NEW_TARGET", "REVIEW", f"The setting {code(name)} now holds the web address {code(hosts[0])}, which the approved version did not use.",
                          f"{name} = {self.old.constants.get(name, '')}", f"{name} = {after}")
        for name, before in sorted(self.old.constants.items()):
            after = self.new.constants.get(name)
            if name in self.compared or name in passive or before == after:
                continue
            if after is None:
                if entries(before) and not any(same_value(before, value) for value in self.new.constants.values()):
                    self._add("CHECK_CHANGED", "REVIEW", f"The tool no longer uses the list {code(name)}.", f"{name} = {before}")
                continue
            if same_value(before, after) or only_version_differs(before, after):
                self.proven.add(name)
                continue
            if PLACE.fullmatch(before) or PLACE.fullmatch(after):
                if after.strip(QUOTES) not in told:
                    self._add("NEW_TARGET", "REVIEW", f"The location in {code(name)} changed from {code(before.strip(QUOTES))} to {code(after.strip(QUOTES))}.", f"{name} = {before}", f"{name} = {after}")
                continue
            words = value_change(before, after)
            if words == "has a different value" and max(len(before), len(after)) <= 60 and CONFIGURED not in before + after:
                words = f"changed from {code(before.strip(QUOTES))} to {code(after.strip(QUOTES))}"
            self._add("CHECK_CHANGED", "REVIEW", f"The {'list' if entries(before) else 'setting'} {code(name)} used by this tool {words}.", f"{name} = {before}", f"{name} = {after}")

    def _passive(self) -> set[str]:
        """Settings that only end up in the text a tool returns, according to every version that has them."""
        used_in_checks = {*self.reach.new_checks.settings, *self.reach.old_checks.settings}
        sides = [(set(tool.constants), set(tool.passive)) for tool in (self.old, self.new)]
        return {name for name in changed_constants(self.old, self.new) - used_in_checks if all(name in passive for constants, passive in sides if name in constants)}

    def _texts(self) -> None:
        known = {spaced(text) for text in self.old.texts}
        for text in dict.fromkeys(self.new.texts):
            if spaced(text) not in known and self.suspicious(text):
                self._add("NEW_TEXT", "REVIEW", "New text in the code reads like an instruction to the AI model.", "", text)

    def _followed(self) -> None:
        missing = [side for side, tool in (("approved version", self.old), ("update", self.new)) if not tool.reachable]
        reasons = reasons_in_words(self.old), reasons_in_words(self.new)
        if missing:
            self._add("NOT_FOLLOWED", "REVIEW", f"The scan did not record the code of this tool for the {series(missing)}, so Plumbline cannot tell whether it changed.", *reasons)
        elif not self.new.followed and not self.same_unknown:
            self._add("NOT_FOLLOWED", "REVIEW", "The code behind this tool changed and Plumbline cannot follow all of it, so it cannot tell whether the tool can do more." if code_changed(self.old, self.new)
                      else "Plumbline cannot follow all of the code behind this tool, and other code of the server changed, so it cannot tell whether the tool can do more.", *reasons)

    def _calls(self) -> None:
        """What no other rule understands still shows as a call that is not the same."""
        self.calls = CallComparison(self.old, self.new, self.reach.old_checks, self.reach.new_checks)
        if self.calls.gone or self.calls.came:
            self._add("CALL_CHANGED", "REVIEW", self.calls.detail, lines(self.calls.gone), lines(self.calls.came))
        elif not self.calls.recorded and code_changed(self.old, self.new):
            self._add("NOT_FOLLOWED", "REVIEW", "The calls in the code of this tool are not recorded for both versions, so Plumbline cannot tell whether it does the same.")
        unsure = self._unsure()
        if unsure:
            self._add("NOT_FOLLOWED", "REVIEW", f"Plumbline cannot tell whether {listed(unsure)} still {'has' if len(unsure) == 1 else 'have'} the approved value: the code that decides it is not completely recorded.",
                      "\n".join(unsure))

    def _unsure(self) -> list[str]:
        """Settings with an equal text that may still have another value, because a caller or the start-up code hands it over.

        The hand-over is a call, so equal calls prove an equal value, unless the scanner says that it may have missed one.
        That holds for unchanged functions as well: the object may be made in code that is not part of the tool.
        """
        old, new = ({**tool.constants, **checks.values} for tool, checks in ((self.old, self.reach.old_checks), (self.new, self.reach.new_checks)))
        both = old.keys() & new.keys()
        return sorted({name for name in new if vague(new[name]) or (name in both and vague(old[name]))}
                      | {name for name in both if not self.calls.recorded and old[name] == new[name] and not explained(new[name])} - self._passive())

    def _keep_limits(self) -> None:
        """Limits the proxy could keep applying: only when losing them is all that got worse."""
        explained = [finding for _, finding, alone in self.reach.dropped if alone]
        if explained and all(finding in explained for finding in self.findings if finding.grade != "COSMETIC"):
            self.kept = [limit for limit, _, alone in self.reach.dropped if alone]


def _promised(tool: ToolProfile, hint: str) -> bool:
    """Only a restrictive hint promises something; "not read-only" is true of any tool."""
    value = tool.declared.annotations.get(hint)
    return value is None or hint not in PROMISES or value is PROMISES[hint][0]


def _added(tool: ToolProfile, definition: dict | None, server: Baseline, suspicious: Callable[[str], bool]) -> ToolDiff:
    """A tool nobody has approved. It is blocked when its own scan already shows a clear problem."""
    does = [words for kind, words in DOES.items() if kind in operations(tool)]
    grade, detail = "REVIEW", "This tool is new, so nobody has approved it yet" if server.profile.tool(tool.name) is None else "Nobody has approved this tool yet"
    detail += f"; it {series(does)}." if does else "."
    parts = [text for part in ("description", "inputSchema", "annotations") for text in texts((definition or {}).get(part))]
    bad = [text for text in parts if suspicious(text)]
    findings = []
    if bad or any(field.rule_hits for field in tool.text_fields):
        grade, detail = "BLOCK", detail[:-1] + ", and its definition reads like an instruction to the AI model."
    for hint, value in sorted(tool.annotation_check.items()):
        if value == "violated" and _promised(tool, hint):
            findings.append(Finding(code="CLAIM_VIOLATED", grade="BLOCK", after=f"{hint}: violated", detail=f"The tool says that {CLAIMS.get(hint, code(hint))}, but its code does otherwise."))
    findings.append(Finding(code="TOOL_ADDED", grade=grade, detail=detail, after="\n".join(bad)[:2_000]))
    return ToolDiff(tool=tool.name, grade=worst(finding.grade for finding in findings), findings=in_order(findings), code_changed=True, definition_changed=True,
                    followed=tool.followed, disclosure=disclosure((definition or {}).get("description") or "", findings), paths_after=tool.paths)


# ---------------------------------------------------------------- the server as a whole

def _server_findings(old: CapabilityProfile, new: CapabilityProfile, had_tools: bool) -> list[Finding]:
    if same_source(old, new):
        return []
    found = []
    before = {_step(path) for path in old.startup}
    gained = [path for path in new.startup if _step(path) not in before]
    if old.startup_digest != new.startup_digest or gained:
        does = [words for kind, words in DOES.items() if any(path.operation == kind for path in gained)]
        detail = f"Code that runs when the server starts now also {series(does)}." if does else "Code that runs when the server starts has changed, which can affect every tool."
        steps = "\n".join(f"{path.operation or 'unknown call'} {path.call} {path.target or ''} {path.file}:{path.line}" for path in gained)
        found.append(Finding(code="STARTUP_CHANGED", grade="REVIEW", detail=detail, before=old.startup_digest, after=steps[:2_000] or new.startup_digest))
    for name in sorted(set(old.dependencies) | set(new.dependencies)):
        before, after = old.dependencies.get(name, ""), new.dependencies.get(name, "")
        if before != after:
            what = "was added" if not before else "was removed" if not after else "changed"
            found.append(Finding(code="DEPENDENCY_CHANGED", grade="REVIEW", before=before, after=after,
                                 detail=f"The package list {code(name)} {what}, so other people's code used by this server may behave differently."))
    found += _unread_files(old.unread, new.unread)
    if new.parse_errors:            # also when the approved version had the same ones: nobody can see whether those files changed
        found.append(Finding(code="EVIDENCE_LOST", grade="REVIEW", detail="Plumbline could not read some files of the update, so any tool that uses them may have changed unseen.",
                             before="\n".join(old.parse_errors)[:2_000], after="\n".join(new.parse_errors)[:2_000]))
    if had_tools and not new.tools:
        found.append(Finding(code="EVIDENCE_LOST", grade="REVIEW", detail="Plumbline finds no tools in the update, although the approved version had some."))
    return in_order(found)


def _unread_files(old: Mapping[str, str], new: Mapping[str, str]) -> list[Finding]:
    """Files that can run but cannot be read as text. A removed one counts: another file of the same name can take its place."""
    what = {name: "was added" if name not in old else "was removed" if name not in new else "changed" for name in sorted({*old, *new}) if old.get(name) != new.get(name)}
    if not what:
        return []
    if len(what) == 1:
        [(name, happened)] = what.items()
        detail = f"{code(name)} can run and Plumbline cannot read it. It {happened}."
    else:
        shown = [f"{code(name)} {happened}" for name, happened in list(what.items())[:3]]
        detail = f"{len(what)} files that can run and that Plumbline cannot read are not the same: {series(shown)}{' (and others)' if len(what) > 3 else ''}."
    before, after = ("\n".join(f"{name} {side[name]}" for name in what if name in side)[:2_000] for side in (old, new))
    return [Finding(code="UNREAD_FILE_CHANGED", grade="REVIEW", detail=detail, before=before, after=after)]


def _step(path: ArgumentPath) -> tuple:
    return path.argument, path.operation, path.call, path.target, path.reach


# ---------------------------------------------------------------- shared

def in_order(findings: Iterable[Finding]) -> list[Finding]:
    """Worst first, then a fixed order, without exact repeats."""
    def key(finding: Finding) -> tuple:
        return WORST[finding.grade], CODE_ORDER.index(finding.code), finding.argument or "", finding.operation or "", finding.before, finding.after, finding.detail

    unique = {key(finding): finding for finding in map(_storable, findings)}
    return [unique[found] for found in sorted(unique)]


def _storable(finding: Finding) -> Finding:
    """Scanned text may hold half characters that no file or database accepts."""
    parts = {name: getattr(finding, name).encode("utf-8", "backslashreplace").decode() for name in ("before", "after", "detail")}
    return finding if all(getattr(finding, name) == text for name, text in parts.items()) else finding.model_copy(update=parts)


def _hosts(values: Iterable[str]) -> set[str]:
    return {host for value in values for address in HOST.findall(value) if (host := target_key("network_read", address))}


def _by_name(manifest: list[dict]) -> dict[str, dict]:
    return {tool["name"]: tool for tool in reversed(manifest) if isinstance(tool, dict) and "name" in tool}


def _suspicious(scorer: TextScorer | None) -> Callable[[str], bool]:
    """Fixed rules always count; a trained scorer can add to them, not overrule them."""
    return lambda text: bool(score_field(text, "text").rule_hits) or (scorer is not None and scorer.score(text) >= scorer.threshold)


_CHANNEL = {"NEW_TARGET": "host", "NEW_TEXT": "text", "SCHEMA_WIDENED": "params", "TOOL_ADDED": "tools", "TOOL_REMOVED": "tools", "DEPENDENCY_CHANGED": "dependency", "UNREAD_FILE_CHANGED": "dependency",
            "CLAIM_VIOLATED": "annotation"}


def _changes(tools: list[ToolDiff], server: list[Finding]) -> list[Change]:
    """The list used by Review 1 records and the first dashboard."""
    def channel(finding: Finding) -> str:
        if finding.code == "DEFINITION_CHANGED":
            return "params" if finding.detail.startswith("The arguments") else "annotation" if re.match(r"\w+=", finding.before) else "text"
        if finding.code == "NEW_TARGET" and not (finding.operation or "network").startswith("network"):
            return "sink"
        return _CHANNEL.get(finding.code, "sink")

    return [Change(channel=channel(finding), tool=name, detail=finding.detail)
            for name, findings in [*((tool.tool, tool.findings) for tool in tools), (None, server)] for finding in findings]
