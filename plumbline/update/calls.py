"""Compare the calls in the code of a tool: the safety net below the other comparisons.

The other rules look at what the scanner understands: operations, checks, settings. This one looks at every call, also
one that nobody understands. The scanner writes each call as a Python expression with everything the code fixes:

    await httpx.get(_, follow_redirects=True)      `_` is a value the code does not fix
    server.is_admin(_['user'])                     the arguments of the tool that flow into a value
    asyncio.to_thread(_.unlink)                    a function that is handed over keeps its name

A local function has its name from `reachable`. The order of calls is not recorded, so a call that only moved is no
difference. A difference is explained, and not asked about, in these cases only:

    it stands in a condition that differs too      the comparison of checks has looked at that condition
    a helper was split out or written back in      every call inside a local function is in the list by itself
    a known operation is gone, or repeated as is   the comparison of operations has looked at it
    it cannot change what the tool does            see `_harmless` and `_IGNORED`
"""
import ast
import builtins
import re
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from typing import Iterable, Mapping

from plumbline.common.schemas import ToolProfile
from plumbline.update.checks import CheckSet
from plumbline.update.expressions import call_names, parse
from plumbline.update.followed import short
from plumbline.update.wording import code

# They look at a value or write it as text, and neither the value nor anything else changes.
_LOOKING = frozenset(("len", "isinstance", "issubclass", "bool", "callable", "hasattr", "type", "repr", "str", "enumerate", "inspect.isawaitable", "functools.wraps"))
_TRIMMING = frozenset(f"_.{name}" for name in ("strip", "lstrip", "rstrip", "splitlines"))         # `_`: no argument of the tool is in it
_COLLECTING = frozenset(("[].append", "[].extend"))     # the same list can be written as a comprehension; what goes in is compared where it is used
_HANDLE = frozenset(f"io.file.{name}" for name in ("read", "readline", "readlines", "close"))        # of a file that `open` opened, which is an operation
_METADATA = frozenset([*(f"pathlib.Path.{name}" for name in ("exists", "is_file", "is_dir", "stat")), *(f"os.path.{name}" for name in ("exists", "isfile", "isdir", "getsize"))])
_STOPPING = frozenset(("httpx.Response.raise_for_status", "requests.Response.raise_for_status"))      # do nothing or raise
# How bytes become text, and whether the output of a program is kept: they do not decide what is read, sent or run.
_IGNORED = frozenset(("encoding", "errors", "newline", "text", "universal_newlines", "capture_output"))
# Log lines go where the person who runs the server sends them.
_LOGGING = re.compile(r"logging\.(?:\w+\.)*(?:debug|info|warning|warn|error|exception|critical|log|getLogger|isEnabledFor)")
_RELEASE = re.compile(r"(?<![\w.])v?\d+(?:\.\d+){1,3}[\w.+-]*")
_ERRORS = frozenset(name for name, value in vars(builtins).items() if isinstance(value, type) and issubclass(value, BaseException))
_OPTIONS = {("follow_redirects", "True"): "now follows redirects", ("allow_redirects", "True"): "now follows redirects", ("verify", "False"): "no longer checks the certificate of the server",
            ("shell", "True"): "now runs its command in a shell"}
SHOWN = 3


@dataclass(frozen=True)
class Call:
    text: str                                       # as recorded, local names as in the update
    name: str = ""                                  # "" when the text cannot be read
    awaited: bool = False
    arguments: tuple[tuple[str, str], ...] = ()     # name or position, and what is handed over

    @property
    def fixes(self) -> bool:
        """Does the code fix any of the arguments, or could it, because the text cannot be read?"""
        return not self.name or any(not _open(value) for _, value in self.arguments)


    @property
    def only_passes_on(self) -> bool:
        """Nothing fixed is handed over, except in front of or behind an argument of the tool: that part is compared on the way of the argument."""
        return bool(self.name) and all(_open(value) or _joined(value) for _, value in self.arguments)


def _joined(value: str) -> bool:
    node, parts = parse(value), []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts, node = [node.right, *parts], node.left
    texts = [part for part in [node, *parts] if not (isinstance(part, ast.Constant) and isinstance(part.value, str))]
    return bool(texts) and all(isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name) and part.value.id == "_" for part in texts)


def _open(value: str) -> bool:
    """Nothing in this argument is fixed by the code."""
    return re.fullmatch(r"\*{0,2}_(?:\[[^\[\]]*\])?", value) is not None


def _harmless(call: Call, arriving: bool) -> bool:
    """Building an error, a look at a value, or a log line. An error class of the server is reachable code with calls of its own."""
    name = call.name
    if name in _LOOKING or name in _ERRORS or short(name or ".").endswith(("Error", "Exception")) or _LOGGING.fullmatch(name) or _chooses_function(name):
        return True
    if name in (_TRIMMING | _COLLECTING | _HANDLE) and not call.fixes:
        return True
    if name == "sorted" and all(place.isdigit() for place, _ in call.arguments):
        return True                                     # the same values in another order; the values stand in calls of their own
    return arriving and (name in _STOPPING or (name in _METADATA and not call.fixes))        # one that is gone may have been a check


def _chooses_function(name: str) -> bool:
    """`{'read': server.read}.get(...)`: the function that is chosen is reachable code, and compared as such."""
    node = parse(name) if name.startswith("{") and name.endswith("}.get") else None
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Dict) and bool(node.value.values) and all(isinstance(value, ast.Attribute) for value in node.value.values)


class _Standard(ast.NodeTransformer):
    """One way to write a call: local names as in the update, tables in order, no release number in a user agent."""

    def __init__(self, names: Mapping[str, str] = {}, modules: Mapping[str, str] = {}):
        self.names, self.modules, self.agent = names, modules, False

    def _new(self, node: ast.expr) -> ast.expr | None:
        name = ast.unparse(node)
        if name in self.names:
            return ast.parse(self.names[name], mode="eval").body
        module = next((module for module in self.modules if name.startswith(module + ".")), None)
        return ast.parse(self.modules[module] + name[len(module):], mode="eval").body if module else None

    def visit_Attribute(self, node: ast.Attribute) -> ast.expr:
        return self._new(node) or self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> ast.expr:
        """The order of a written table decides nothing but the order of what comes out of it."""
        self.generic_visit(node)
        if all(isinstance(key, ast.Constant) for key in node.keys):
            pairs = sorted(zip(node.keys, node.values), key=lambda pair: ast.unparse(pair[0]))
            node.keys, node.values = [key for key, _ in pairs], [value for _, value in pairs]
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        """`name/1.2.3` as a user agent only tells the other side which release is calling."""
        return ast.Constant(_RELEASE.sub("<version>", node.value)) if self.agent and isinstance(node.value, str) else node

    def visit_keyword(self, node: ast.keyword) -> ast.keyword:
        if node.arg == "headers" and isinstance(node.value, ast.Dict):
            for place, key in enumerate(node.value.keys):
                if isinstance(key, ast.Constant) and str(key.value).lower() == "user-agent":
                    node.value.values[place] = self._agent(node.value.values[place])
        elif node.arg in ("user_agent", "user_agent_extra"):
            node.value = self._agent(node.value)
        return self.generic_visit(node)

    def _agent(self, node: ast.expr) -> ast.expr:
        self.agent = True
        try:
            return self.visit(node)
        finally:
            self.agent = False

    def visit_Name(self, node: ast.Name) -> ast.expr:
        return self._new(node) or node


def read(text: str, standard: _Standard | None = None) -> Call:
    node = parse(text)
    node = (standard or _Standard()).visit(node) if node is not None else None
    outer = node.value if isinstance(node, ast.Await) else node
    if not isinstance(outer, ast.Call):
        return Call(text)
    arguments = [(str(place), ast.unparse(item)) for place, item in enumerate(outer.args, 1)]
    outer.keywords = [word for word in outer.keywords if word.arg not in _IGNORED]
    arguments += sorted((word.arg or "**", ("" if word.arg else "**") + ast.unparse(word.value)) for word in outer.keywords)
    if ast.unparse(outer.func) == "pathlib.Path.relative_to":       # raises where the other one says no; whether anybody listens is compared as a check
        outer.func = ast.Attribute(outer.func.value, "is_relative_to")
    return Call(ast.unparse(node), ast.unparse(outer.func), isinstance(node, ast.Await), tuple(arguments))


def _moved(old: Mapping[str, str], new: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Local functions and modules under their names in the update. A function keeps its name, or is recognised by equal code."""
    def readable(name: str) -> bool:
        return all(part.isidentifier() for part in name.split("."))

    gone, came = [name for name in old if name not in new and readable(name)], [name for name in new if name not in old and readable(name)]
    names: dict[str, str] = {}
    for same in (lambda a, b: old[a] == new[b] and short(a) == short(b), lambda a, b: old[a] == new[b], lambda a, b: short(a) == short(b)):
        for name in gone:
            found = [other for other in came if other not in names.values() and same(name, other)]
            if name not in names and len(found) == 1 and sum(same(other, found[0]) for other in gone if other not in names) == 1:
                names[name] = found[0]
    modules: dict[str, set[str]] = {}
    for before, after in names.items():
        a, b = before.split("."), after.split(".")
        while len(a) > 1 and len(b) > 1 and a[-1] == b[-1]:
            a, b = a[:-1], b[:-1]
        if a != b and before.split(".")[-1] == after.split(".")[-1]:
            modules.setdefault(".".join(a), set()).add(".".join(b))
    still = tuple(new)
    return names, {before: next(iter(after)) for before, after in modules.items() if len(after) == 1 and not any(name.startswith(before + ".") for name in still)}


class CallComparison:
    """`gone` and `came` hold the calls that differ and that nothing explains. `recorded` is False when there is nothing to compare."""

    def __init__(self, old: ToolProfile, new: ToolProfile, old_checks: CheckSet, new_checks: CheckSet):
        self.old, self.new = old, new
        self.recorded = old.calls is not None and new.calls is not None
        self.gone: list[Call] = []
        self.came: list[Call] = []
        if not self.recorded:
            return
        names, modules = _moved(old.reachable, new.reachable)
        before, after = Counter(read(text, _Standard(names, modules)) for text in old.calls or ()), Counter(read(text) for text in new.calls or ())
        known, now = {names.get(name, name) for name in _functions(old)}, _functions(new)
        self.gone = self._unexplained(before - after, after, _differing(old_checks, new_checks), known - now, old, arriving=False)
        self.came = self._unexplained(after - before, before, _differing(new_checks, old_checks), now - known, new, arriving=True)

    @staticmethod
    def _unexplained(differ: Counter[Call], other: Counter[Call], conditions: Counter[str], functions: set[str], tool: ToolProfile, arriving: bool) -> list[Call]:
        """`conditions` counts the calls that the comparison of checks has seen, `functions` are the local ones that only this version has."""
        operations, there = {path.call for path in tool.paths if path.operation}, {call.name for call in other}
        found, seen = [], Counter(conditions)
        for call in sorted(differ.elements(), key=lambda call: (call.name, call.text)):
            if call.name and (_harmless(call, arriving) or (call.name in functions and call.only_passes_on)):
                continue
            if call.name in operations and (call in other or (call.name not in there and (call.only_passes_on or not arriving))):
                continue
            if call.name and seen[short(call.name)]:
                seen[short(call.name)] -= 1
                continue
            found.append(call)
        return found

    # ------------------------------------------------------------ in words

    @cached_property
    def words(self) -> list[str]:
        """One sentence part for each difference, and first those that say what became of a call."""
        pairs, single, came = [], [], list(self.came)
        for call in self.gone:
            same = [other for other in came if call.name and other.name == call.name]
            other = max(same, key=lambda other: len(set(other.arguments) & set(call.arguments)), default=None)
            if other is None:
                single.append(f"{_named(call)} is no longer called" if call.name else f"{code(call.text[:120])} is gone")
            else:
                came.remove(other)
                pairs.append(_difference(call, other))
        return list(dict.fromkeys([*pairs, *(f"{_named(call)} is called, which the approved version did not do" if call.name else f"{code(call.text[:120])} is new" for call in came), *single]))

    @property
    def detail(self) -> str:
        more = len(self.words) - SHOWN
        return "The calls in the code of this tool are not the same: " + "; ".join(self.words[:SHOWN]) + (f"; and {more} more" if more > 0 else "") + "."


def _functions(tool: ToolProfile) -> set[str]:
    """Local functions, and classes of which the constructor is known."""
    return {*tool.reachable, *(name.removesuffix(".__init__") for name in tool.reachable)}


def _differing(checks: CheckSet, others: CheckSet) -> Counter[str]:
    """Names called in conditions that the other version does not have in this form, and in the settings these conditions name."""
    found: Counter[str] = Counter()
    for text, places in checks.conditions.items():
        for _ in range(min(places - others.conditions.get(text, 0), 100)):
            found.update(call_names(text))
    for name, conditions in checks.settings.items():
        if any(text not in others.conditions for text in conditions) and others.values.get(name) != checks.values.get(name):
            found.update(call_names(checks.values.get(name, "")))
    return found


def _named(call: Call) -> str:
    fixed = ", ".join(value if place.isdigit() else f"{place}={value}" for place, value in call.arguments if not _open(value))
    return code(f"{call.name}({fixed})" if fixed and len(fixed) <= 80 else call.name)


def _difference(old: Call, new: Call) -> str:
    name, before, after = code(new.name), dict(old.arguments), dict(new.arguments)
    if old.awaited and not new.awaited:
        return f"{name} is no longer awaited, so it may not have run when the tool goes on"
    if new.awaited and not old.awaited:
        return f"{name} is now awaited"
    differ = [place for place in dict.fromkeys([*after, *before]) if before.get(place) != after.get(place)]
    for place in differ:
        was, now = before.get(place), after.get(place)
        if (place, now) in _OPTIONS:
            return f"{name} {_OPTIONS[place, now]}"
        if not place.isdigit() and was is None:
            return f"{name} got the option {code(f'{place}={now}'[:120])}"
        if not place.isdigit() and now is None:
            return f"{name} lost the option {code(f'{place}={was}'[:120])}"
        if was is None or now is None:
            return f"{name} is called with {'more' if was is None else 'fewer'} arguments"
        return f"{name} is now called with {_value(now)} instead of {_value(was)}" + ("" if place.isdigit() else f" as {code(place)}")
    return f"{name} is called in another way"


def _value(value: str) -> str:
    """For example `write`, or the argument `path`."""
    flows = re.fullmatch(r"_\[(.+)\]", value)
    if flows:
        return "the argument " + code(flows[1].strip("()").replace("'", ""))
    return "a value the code computes" if _open(value) else code(value.strip("'\"")[:120])


def lines(calls: Iterable[Call]) -> str:
    return "\n".join(call.text for call in calls)[:2_000]
