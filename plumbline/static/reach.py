"""One analysis of one server version: everything the scanner asks for, behind a small interface."""
from functools import cached_property
from pathlib import Path

from plumbline.common.schemas import Observed
from plumbline.static.checks import Checks
from plumbline.static.digest import Digests
from plumbline.static.discover import Discovery, Tool, call_tool, original
from plumbline.static.flow import Flow, TooLarge
from plumbline.static.listing import Listing
from plumbline.static.names import Names
from plumbline.static.origin import Origins, Trace
from plumbline.static.profile import Code, Collected, collect, observed_of, printable
from plumbline.static.source import Program
from plumbline.static.values import Func

DEPTH = 45
STEPS_PER_TOOL = 1_000_000
STEPS_FOR_ALL = 4_000_000       # when the tools of a server have used this together, each further one gets STEPS_AFTER
STEPS_AFTER = 100_000


class Analyzer:
    """Follows the code of one server. Never imports or runs it."""

    def __init__(self, root: Path | None = None, max_depth: int = DEPTH, files: dict[str, str] | None = None):
        self.program = Program.from_folder(Path(root)) if files is None else Program(files)
        self.names = Names(self.program)
        self.digests = Digests(self.names)
        self.checks = Checks(self.names, self.digests)
        self.origins = Origins(self.names, self.digests)
        self.flow = Flow(self.program, self.names, self.digests, self.checks, max_depth)
        self.flow.literals = self.origins.literals
        self.listing = Listing(self.flow, self.names, self.origins)
        self.code = Code(self.flow, self.names, self.digests, self.checks)
        self.code.trace = Trace(self.origins, {}, {})
        self.discovery = Discovery(self.flow)
        self.used = 0                                           # steps spent on tools so far

    @property
    def parse_errors(self) -> list[str]:
        return self.program.problems

    @cached_property
    def tools(self) -> list[Tool]:
        return self.discovery.run()

    def follow(self, tool: Tool) -> Collected:
        """Everything one call of a tool can reach."""
        flow = self.flow
        home = tool.module or next(iter(self.program.modules.values()))
        act = flow.top_level(home)
        flow.stack.append(act)
        before = flow.steps
        flow.budget, flow.unfinished = before + (STEPS_PER_TOOL if self.used < STEPS_FOR_ALL else STEPS_AFTER), []
        try:
            call_tool(flow, tool, act)
        except (TooLarge, RecursionError):
            self._broken(act, "SIZE_LIMIT", home.name, "more code than one analysis follows")
        except Exception as error:                              # one tool that trips the analyzer must not hide the others
            self._broken(act, "ANALYSIS_FAILED", home.name, type(error).__name__)
        finally:
            flow.stack.clear()
            flow.draft.clear()
            self.used += flow.steps - before
        found = collect(act.summary)
        for value in (*tool.handlers, *tool.dispatchers):       # the tool's own code is always on record
            function = original(value)
            if function is not None:
                found.functions.setdefault(function, {})
        return found

    def reasons(self, problems: list[str], home) -> list[str]:
        """Why code was not followed, each with a digest of the local code that may stand behind it."""
        return [f"{reason} [behind:{self.origins.behind(self.flow.behind.get(reason, ()), home)}]" for reason in problems]

    def calls(self, found: Collected) -> list[str] | None:
        """Everything the tool calls, or None when that is not the whole list."""
        if any(problem.startswith(("SIZE_LIMIT", "ANALYSIS_FAILED", "DEPTH_LIMIT")) for problem in found.problems):
            return None
        try:
            texts = self.listing.everything(found.summaries, found.functions)
            return None if texts is None else [printable(text) for text in texts]
        except Exception:                                       # nothing is better than a list that looks complete
            return None

    def _broken(self, act, code: str, place: str, text: str) -> None:
        """Keep what was reached before the analysis stopped, and say that it is not everything."""
        for summary in self.flow.unfinished:
            if summary is not act.summary:
                act.summary.children.setdefault(summary, {})[id(None)] = None
                for entry in summary.reached.values():
                    self.flow._add(act.summary, entry)
        act.summary.problems[f"{code} {place}: {text}"] = None
        act.summary.unresolved[f"{code}: {text}"] = None

    def analyze(self, entry: str) -> Observed:
        """The operations one function can reach, called with unknown arguments."""
        function = self.program.functions.get(entry)
        if function is None:
            return Observed(unresolved_calls=1 + len(self.parse_errors), unresolved_evidence=[*self.parse_errors, f"HANDLER_UNRESOLVED: {entry}"])
        observed = observed_of(self.follow(self.tool_for(entry)))
        observed.unresolved_evidence = [*self.parse_errors, *observed.unresolved_evidence]
        observed.unresolved_calls = len(observed.unresolved_evidence)
        return observed

    def tool_for(self, entry: str, name: str = "") -> Tool | None:
        """A tool served by a function known by its name."""
        function = self.program.functions.get(entry)
        if function is None:
            return None
        flow = self.flow
        if function.outer is None and function.owner is None:
            handler = flow.module_value(function.module, function.name)
        else:
            handler = flow.pool.of(flow.pool.atom(Func, function, None, None, None))
        return Tool(name or function.name, handlers=[handler], module=function.module)
