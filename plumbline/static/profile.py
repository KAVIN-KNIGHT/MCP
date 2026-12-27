"""Turn what was followed for one tool into the record that is stored and compared."""
import ast
import re
from typing import NamedTuple

from plumbline.common.schemas import ArgumentLimit, ArgumentPath, Observed, Sink
from plumbline.static.checks import Checks, listed
from plumbline.static.digest import Decided, Digests, is_log, short_hash
from plumbline.static.flow import Flow, Reached, Summary
from plumbline.static.library import SQL_TEXT, sounds_secret
from plumbline.static.names import Names
from plumbline.static.origin import Item, Origins, Trace
from plumbline.static.source import FUNCTIONS, Class, Function, Module, last_name

TEXT_LENGTH = 40
_VERSION = re.compile(r"(^|_)version(_|$)", re.I)
# "<configured: ...>" that does not name where the value comes from. An environment variable does.
_VAGUE = re.compile(r"<configured: (?!os\.environ\[|sys\.)")
# Loggers, locks and empty containers say nothing about what a tool may do.
_NO_SETTING = re.compile(r"<configured: (\w+\.)*(\w*log(ger|ging)?\w*\(|(threading|asyncio|contextvars|weakref|itertools)\.\w+\(|(dataclasses\.)?field\(default_factory=(dict|list|set)\)|(collections\.)?(deque|defaultdict|OrderedDict)\(|importlib\.import_module\()", re.I)
_FROM_PERSON = re.compile(r"<configured: (os\.environ\[('[^']*'|\"[^\"]*\")\]|path of \S+)>")
_PATTERN_CALLS = ("compile", "match", "search", "fullmatch", "sub", "findall", "finditer", "split")


class Collected(NamedTuple):
    functions: dict[Function, dict[int, bool]]      # with the tests decided by the tool name
    tables: dict[int, object]
    fixed: list[Reached]
    reached: list[Reached]
    problems: list[str]
    unresolved: list[str]
    working: set[Function] = set()                  # functions that reach an operation or an unknown call
    edges: dict[Function, dict[tuple, tuple]] = {}  # called function -> calls, each with the function it stands in
    summaries: list[Summary] = []
    sites: dict[Reached, dict[tuple, tuple]] = {}   # operations whose target is not written out -> the same for the operation


def collect(root: Summary, without: set[Function] | frozenset = frozenset()) -> Collected:
    """Everything below one call, each followed function once, except below the functions in `without`."""
    order, stack, seen = [], [root], {root}
    callers: dict[Summary, list[Summary]] = {}
    while stack:
        summary = stack.pop()
        order.append(summary)
        for child in summary.children:
            callers.setdefault(child, []).append(summary)
            if child not in seen and child.function not in without:
                seen.add(child)
                stack.append(child)
    functions: dict[Function, dict[int, bool | None]] = {}
    tables, fixed, problems, unresolved = {}, set(), set(), set()
    edges: dict[Function, dict[tuple, tuple]] = {}
    places: dict[object, dict[tuple, tuple]] = {}
    vague: set[tuple] = set()
    for summary in order:
        for child, calls in summary.children.items():
            if child.function is not None:
                edges.setdefault(child.function, {}).update({(id(summary.function), key): (summary.function, node) for key, node in calls.items()})
        for key, nodes in summary.sites.items():
            entry = summary.fixed.get(key) if len(key) == 4 else key
            places.setdefault(entry, {}).update({(id(summary.function), number): (summary.function, node) for number, node in nodes.items()})
        vague |= summary.vague
        if summary.function is not None:
            decided = functions.setdefault(summary.function, {})
            for node, outcome in summary.decided.items():
                decided[node] = outcome if decided.get(node, outcome) == outcome else None
        tables.update(summary.tables)
        fixed.update(summary.fixed.values())
        problems.update(summary.problems)
        unresolved.update(summary.unresolved)
    stack = [summary for summary in order if summary.fixed or summary.reached]
    active = set(stack)
    while stack:
        for caller in callers.get(stack.pop(), ()):
            if caller not in active:
                active.add(caller)
                stack.append(caller)
    kept = {function: {node: outcome for node, outcome in decided.items() if outcome is not None} for function, decided in functions.items()}
    sites = {entry: places[entry] for entry in fixed if not entry.fixed or entry.target is None or _VAGUE.search(entry.target)}
    sites.update({entry: places[key] for key, entry in root.reached.items() if entry.opaque or key in vague})
    return Collected(kept, tables, sorted(fixed, key=_order), sorted(root.reached.values(), key=_order), sorted(problems), sorted(unresolved),
                     {summary.function for summary in active if summary.function is not None}, edges, order, sites)


def printable(text: str | None) -> str | None:
    """Text that can be stored: a lone surrogate, which no file can hold, is written out as an escape."""
    return text if text is None or text.isascii() else text.encode("utf-8", "backslashreplace").decode("utf-8")


def _order(entry: Reached) -> tuple:
    return entry.argument or "", entry.kind or "", entry.call, entry.target or "", entry.file, entry.line, entry.fixed


def to_path(entry: Reached) -> ArgumentPath:
    if entry.argument is None:
        return ArgumentPath(operation=entry.kind, call=entry.call, reach="fixed" if entry.fixed else "unknown", target=printable(entry.target), file=entry.file, line=entry.line)
    strict = [check for check in entry.checks if check.strict]
    limits = sorted((check.limit for check in entry.checks if check.limit), key=lambda limit: (limit[0], limit[1] or "", limit[2], limit[3]))
    chosen = next((limit for limit in limits if limit[1] or limit[2]), limits[0] if limits else None)
    return ArgumentPath(
        argument=printable(entry.argument), operation=entry.kind, call=entry.call, reach="limited" if strict else "unknown" if entry.opaque else "open",
        checks=sorted({printable(check.text) for check in entry.checks}), file=entry.file, line=entry.line,
        limit=ArgumentLimit(kind=chosen[0], folder=printable(chosen[1]), values=[printable(value) for value in chosen[2]], source=printable(chosen[3]), joined=len(chosen) > 4 and chosen[4]) if chosen else None)


def paths_of(found: Collected, origins: Origins) -> list[ArgumentPath]:
    """Every operation with its target. A target that cannot be read gets the digest of the code that decides it."""
    trace = Trace(origins, found.functions, found.edges)
    paths = []
    for entry in (*found.fixed, *found.reached):
        path = to_path(entry)
        if entry in found.sites and not found.problems:         # with code missing, a caller could be missing too
            path.origin = trace.of(found.sites[entry].values())
        paths.append(path)
    return paths


def observed_of(found: Collected) -> Observed:
    """The Review 1 record: operations with their place, and every call that was not resolved."""
    sinks, arguments = {}, {}
    for entry in (*found.fixed, *found.reached):
        if entry.kind is not None:
            sinks[(entry.file, entry.line, entry.kind)] = Sink(kind=entry.kind, file=entry.file, line=entry.line, host_hint=_host(entry.target))
            if entry.argument:
                arguments.setdefault(entry.argument, set()).add(entry.kind)
    return Observed(sinks=[sinks[key] for key in sorted(sinks)], param_to_sink={name: sorted(kinds) for name, kinds in sorted(arguments.items())},
                    unresolved_calls=len(found.unresolved), unresolved_evidence=found.unresolved, analyzed_functions=sorted({function.key for function in found.functions if not function.is_lambda}))


def _host(target: str | None) -> str | None:
    match = re.match(r"[a-z][a-z0-9+.-]*://([^/?#\s{}]+)", target or "", re.I)
    return match.group(1).rpartition("@")[2] if match else None


class Code:
    """Constants and texts in the code a tool can reach."""

    def __init__(self, flow: Flow, names: Names, digests: Digests, checks: Checks):
        self.flow, self.names, self.digests, self.checks = flow, names, digests, checks
        self._used: dict[tuple, tuple] = {}
        self._values: dict[tuple[Module, str], str | None] = {}
        self._definitions: dict[tuple[Module, str], bool] = {}
        self.trace: Trace | None = None                         # set by the analyzer; follows what decides a setting

    def sealed(self, text: str, name: str, home, near: Module | None = None) -> str:
        """`<configured: 5 #1a2b3c4d5e6f7a8b>`: the digest of all code that decides a value which other code may set, or
        of the whole module and all it imports when it cannot be narrowed down. What the person sets in the environment stays as it is."""
        if not text.startswith("<configured:") or _FROM_PERSON.fullmatch(text) or _NO_SETTING.match(text) or _VERSION.search(name.rpartition(".")[2]) or self._says_all(text, name, home):
            return text
        attribute = name.rpartition(".")[2]
        item = Item("variable", home, attribute) if isinstance(home, Module) else Item("attribute", home, attribute) if home is not None else None
        module = home if isinstance(home, Module) else home.module if home is not None else near
        return f"{text[:-1]} #{(self.trace.setting(item) if item is not None else '') or self.trace.origins.behind(('near',), module) or '?'}>"

    def _says_all(self, text: str, name: str, home) -> bool:
        """`<configured: int(os.environ.get('LIMIT', '5'))>` in one place only: the text shows all the code that decides it."""
        attribute = name.rpartition(".")[2]
        if isinstance(home, Module):
            once = len(home.touched.get(attribute, ())) == 1 and not home.writers.get(attribute) and attribute not in self.trace.origins.index.stores
        else:
            once = home is not None and len(self.trace.origins.index.stores.get(attribute, ())) + sum(len(cls.values.get(attribute, ())) for cls in self.trace.origins.holders(attribute)) == 1
        try:
            tree = ast.parse(text[len("<configured: "):-1], mode="eval") if once else None
        except (SyntaxError, ValueError):
            return False
        return tree is not None and all(node.id in ("os", "int", "float", "bool", "str", "len", "set", "frozenset", "tuple", "list") for node in ast.walk(tree) if isinstance(node, ast.Name)) and any(
            isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv") for node in ast.walk(tree))

    def home(self, name: str, function: Function):
        """The module or class that a name in a condition of this function belongs to."""
        first, _, rest = name.partition(".")
        if first in ("self", "cls") and rest and "." not in rest:
            return self.digests.owner(function)
        ref = self.names.dotted(ast.parse(name, mode="eval").body, function, function.module) if all(part.isidentifier() for part in name.split(".")) else None
        if ref is not None and ref.kind == "constant" and ref.name == name.rpartition(".")[2]:
            return ref.target
        holder = self.trace.origins.owner(ast.parse(name, mode="eval").body.value, function, function.module) if rest and all(part.isidentifier() for part in name.split(".")) else None
        return holder if isinstance(holder, Class) else None

    def used(self, function: Function, decided: Decided) -> tuple[list[tuple], list[str]]:
        """Constants (name, module or class, node) and literal texts in one function."""
        key = (function, tuple(sorted(decided.items())))
        if key not in self._used:
            constants, texts = [], []
            for statement in self.digests.pruned(function, decided):
                self._walk(statement, function, constants, texts, decided)
            self._used[key] = constants, texts
        return self._used[key]

    def _walk(self, node: ast.AST, function: Function, constants: list, texts: list, decided: Decided) -> None:
        stack = [node]
        while stack:
            item = stack.pop()
            if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
                continue
            if isinstance(item, ast.stmt) and is_log(item):
                texts_before = len(texts)
                for child in ast.iter_child_nodes(item):
                    self._walk(child, function, constants, texts, decided)
                del texts[texts_before:]
                continue
            if id(item) in decided and isinstance(item, ast.expr):
                continue
            if isinstance(item, ast.Name):
                if isinstance(item.ctx, ast.Load):
                    ref = self.names.resolve(item.id, function, function.module)
                    if ref.kind == "constant":
                        constants.append((ref.name, ref.target, item))
                continue
            if isinstance(item, ast.Attribute):
                ref = self.names.dotted(item, function, function.module)
                if ref.kind == "constant":
                    constants.append((ref.name, ref.target, item))
                    continue
                self._class_constant(item, function, constants)
            elif isinstance(item, ast.Constant):
                if isinstance(item.value, str) and len(item.value) >= TEXT_LENGTH:
                    texts.append(item.value)
                continue
            elif isinstance(item, ast.JoinedStr):
                texts.append("".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in item.values))
                stack.extend(part for part in item.values if not isinstance(part, ast.Constant))
                continue
            elif isinstance(item, ast.Call) and last_name(item) in _PATTERN_CALLS and item.args and isinstance(item.args[0], ast.Constant):
                stack.extend([item.func, *item.args[1:], *(keyword.value for keyword in item.keywords)])
                continue
            stack.extend(ast.iter_child_nodes(item))

    def _class_constant(self, item: ast.Attribute, function: Function, constants: list) -> None:
        if not isinstance(item.value, (ast.Name, ast.Attribute)):
            return
        owner = self.digests.owner(function) if isinstance(item.value, ast.Name) and item.value.id in ("self", "cls") else None
        if owner is None:
            ref = self.names.dotted(item.value, function, function.module)
            owner = ref.target if ref.kind == "class" else None
        if owner is not None and not self.flow.is_enum(owner) and not self.flow.is_model(owner):
            holder = next((cls for cls in self.names.ancestry(owner)[0] if item.attr in cls.values), None)
            if holder is not None:
                constants.append((f"{holder.name}.{item.attr}", holder, item))

    def value(self, name: str, home) -> str | None:
        """Text of a constant, or None when it is not data: a lock, a client, a logger, a version number, a tool list."""
        key = (home, name)
        if key not in self._values:
            if isinstance(home, Module):
                text = None if self._defines_tools(home, name) else self.checks.constant_text(home, name)
            else:
                text = self.checks.value_text(home.values[name.rpartition(".")[2]][-1], home.module)
            if text is not None and (_VERSION.search(name) or name == "__all__" or _NO_SETTING.match(text)):
                text = None
            if text is not None and sounds_secret(name) and text.startswith(("'", '"')) and len(text) > 10:
                text = f"'#{short_hash(text)} (hidden)'"        # a secret in the code must not end up in reports
            self._values[key] = text
        return self._values[key]

    def _defines_tools(self, module: Module, name: str) -> bool:
        """Tool definitions are compared as definitions, not as constants of every tool that reads the list."""
        for statement in module.touched.get(name, ()):
            for node in ast.walk(statement):
                if isinstance(node, ast.Call) and last_name(node) in ("Tool", "ToolAnnotations", "FastMCP", "MCPServer", "Server", "getLogger"):
                    return True
                if isinstance(node, ast.Dict) and {key.value for key in node.keys if isinstance(key, ast.Constant)} & {"inputSchema", "input_schema"}:
                    return True
        return False

    def entry(self, home: Module, name: str, key) -> str | None:
        """One entry of a table that a tool only reads under its own name."""
        for statement in home.touched.get(name, ()):
            value = statement.value if isinstance(statement, (ast.Assign, ast.AnnAssign)) else None
            if isinstance(value, ast.Dict):
                for item, entry in zip(value.keys, value.values):
                    known = item.value if isinstance(item, ast.Constant) else None
                    if known == key:
                        return self.checks.value_text(entry, home) or ast.unparse(entry)[:200]
        return None

    def gather(self, found: Collected, limits: dict[str, str]) -> tuple[dict[str, str], list[str]]:
        """Constants by name, and texts long enough to carry instructions."""
        values: dict[str, dict] = {}
        texts: set[str] = set()
        for function in sorted(found.functions, key=lambda item: item.key):
            constants, literals = self.used(function, found.functions[function])
            texts.update(literals)
            for name, home, node in constants:
                if id(node) in found.tables and isinstance(home, Module):
                    entry = self.entry(home, name, found.tables[id(node)])
                    if entry is not None:
                        values.setdefault(f"{name}[{found.tables[id(node)]}]", {})[home.name] = entry
                    continue
                text = self.value(name, home)
                text = self.sealed(text, name, home) if text is not None else None
                if text is not None:
                    values.setdefault(name, {})[getattr(home, "name", "")] = text
                    if "configured" not in text and text[:1] in "'\"" and len(text) >= TEXT_LENGTH:
                        try:
                            texts.add(ast.literal_eval(text))
                        except (ValueError, SyntaxError):
                            pass
        result = {}
        for name, homes in values.items():
            if len(set(homes.values())) == 1:
                result[name] = next(iter(homes.values()))
            else:                                               # several modules use the same name for different things
                result.update({f"{home}.{name}": text for home, text in homes.items()})
        result.update(limits)
        for name in limits:                                     # the short name belongs to the limit; other modules keep their own
            for home, text in values.get(name, {}).items():
                if text != limits[name]:
                    result[f"{home}.{name}"] = text
        kept = {" ".join(text.split()) if len(text) < 60 else text for text in texts if len(text.strip()) >= TEXT_LENGTH and " " in text.strip() and not SQL_TEXT.match(text)}
        return dict(sorted(result.items())), sorted(printable(text[:4_000]) for text in kept)


def reachable_of(found: Collected, digests: Digests, tool: str, served: set[Function]) -> dict[str, str]:
    """Reachable functions with the digest of the part that serves this tool."""
    result = {}
    for function, decided in found.functions.items():
        if function.is_lambda:
            continue
        digest = digests.own(function, decided)
        sliced = function in served or (decided and digest != digests.own(function))
        result[f"{function.key}[{tool}]" if sliced else function.key] = digest
    return dict(sorted(result.items()))


def checks_of(found: Collected, digests: Digests, checks: Checks, entries: set[Function], code: Code) -> tuple[list[str], dict[str, str], dict[str, list[str]]]:
    """The checks in reachable code, the limits among them, and the tool arguments that each condition looks at.

    A condition is a check when it can stop an operation or limit what reaches it. So every raise counts, and every
    early return of the tool itself or of a function that reaches an operation: `if not confirm: return` stops it as
    well as an error does. What stands on an argument's way always counts.
    """
    texts, presence, helpers, limits = [], set(), {}, {}
    asked: dict[tuple, set[str]] = {}
    for summary in found.summaries:
        for number, labels in summary.asked.items():
            asked.setdefault((summary.function, number), set()).update(labels)
    checked: dict[str, list[str]] = {}
    on_the_way = {check.text for entry in found.reached for check in entry.checks if check.text.startswith("if:")}
    for function in sorted(found.functions, key=lambda item: item.key):
        if function.is_lambda:
            continue
        facts, others = checks.facts(function, found.functions[function])
        texts += others
        for condition, ending in facts:
            text = f"if:{condition.text}"
            if ending == "raise" or function in entries or text in on_the_way or function in found.working:
                texts.append(text)
                if not condition.strict:
                    presence.add(text)
                used = {f"{helper.name}#{digests.helper(helper)}": None for helper in condition.helpers}
                helpers.update(used)
                places = [asked.get((function, id(origin))) for origin in condition.origins]
                shown = "?" if None in places or not places else ",".join(sorted(set().union(*places)))
                for name in (text, *(f"helper:{helper}" for helper in used)):
                    checked.setdefault(name, []).append(shown)
                for name, value in condition.limits:
                    value = code.sealed(value, name, code.home(name, function), function.module)
                    limits[name] = value if limits.get(name, value) == value else " | ".join(sorted({*limits[name].split(" | "), value}))
    for text in on_the_way - set(texts):
        checked[text] = [",".join(sorted({entry.argument for entry in found.reached if any(check.text == text for check in entry.checks)}))]
    texts += sorted(on_the_way - set(texts))
    limits = {name: value if len(value) < 1_600 else value[:1_500] for name, value in limits.items()}
    result = [printable(text) for text in listed(texts, presence, helpers, limits)]
    kept = {printable(text): sorted(map(printable, places)) for text, places in checked.items()}
    return result, limits, {text: kept.get(text, ["?"]) for text in result if text.startswith(("if:", "helper:"))}
