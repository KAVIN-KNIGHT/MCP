"""Calls: into local functions, which are followed, and into libraries, whose operations are looked up in library.py."""
import ast
import re
from typing import NamedTuple

from plumbline.static import library as known
from plumbline.static.listing import parameters
from plumbline.static.source import MUTATORS, Function, last_name, own_nodes, root_name
from plumbline.static.values import (
    Args, Atom, Cls, Const, Ext, Func, Hook, Lib, Map, Mod, Obj, Partial, Request, Seq, Super, Text, Unknown, Value, constants, contents, literal_text, pieces, single,
)

_HOOK_METHODS = ("tool", "add_tool", "register_tool", "call_tool", "list_tools", "add_tools")
_TOOL_CLASSES = ("Tool", "FunctionTool", "StructuredTool")
_COPIES = ("list", "tuple", "set", "frozenset", "sorted", "dict", "collections.OrderedDict", "collections.deque", "collections.ChainMap")
_KEEP_PATH = ("resolve", "absolute", "expanduser", "as_posix", "with_suffix", "with_stem", "relative_to", "samefile")
_PATH_TEXT = ("os.path.abspath", "os.path.realpath", "os.path.normpath", "os.path.expanduser", "os.path.expandvars", "os.path.normcase", "os.fspath", "os.fsdecode", "os.path.dirname", "urllib.parse.unquote")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://[^/?#]+[/?#]", re.I)


class Given(NamedTuple):
    """The arguments of a call. star and spread stand for `*x` and `**x` whose content is not known one by one."""
    positional: list[Value]
    keywords: dict[str, Value]
    star: Value | None = None
    spread: Value | None = None
    nodes: tuple = ()
    keynodes: dict = {}

    def get(self, position: int | None, *names: str) -> Value | None:
        if position is not None and 0 <= position < len(self.positional):
            return self.positional[position]
        return next((self.keywords[name] for name in names if name in self.keywords), None)

    def all(self) -> list[Value]:
        return [*self.positional, *self.keywords.values(), *(part for part in (self.star, self.spread) if part is not None)]


class Calls:
    @staticmethod
    def given(positional: list[Value], keywords: dict[str, Value] | None = None) -> Given:
        return Given(positional, keywords or {})

    # ------------------------------------------------------------ the call expression

    def x_Call(self, node: ast.Call, act) -> Value:
        function = node.func
        if isinstance(function, ast.Attribute):
            self.named_reads.add(id(function.value))
            owner = self.ev(function.value, act)
            if function.attr == "relative_to" and node.args and owner.labels and act.function is not None and not self.checks.swallowed(node, act.function):
                self.folder_raise(node, act)
            given = self.arguments(node, act)
            if function.attr == "get" and given.positional and given.positional[0].tool:
                self.table_use(function.value, given.positional[0], act)
            return self.call_method(owner, function.attr, given, act, node)
        if isinstance(function, ast.Name) and function.id == "super" and act.function is not None:
            return self._super(node, act)
        target = self.ev(function, act)
        return self.apply(target, self.arguments(node, act), act, node)

    def arguments(self, node: ast.Call, act) -> Given:
        positional, nodes, keywords, keynodes, star, spread = [], [], {}, {}, None, None
        for item in node.args:
            value = self.bake(self.ev(item, act), act)
            if isinstance(item, ast.Starred):
                known_items, element = self.iterate(value)
                if known_items is not None and star is None:
                    positional += known_items
                    nodes += [None] * len(known_items)
                else:
                    star = element if star is None else self.pool.join(star, element)
            elif star is not None:
                star = self.pool.join(star, value)
            else:
                positional.append(value)
                nodes.append(item)
        for item in node.keywords:
            value = self.bake(self.ev(item.value, act), act)
            if item.arg is not None:
                keywords[item.arg] = value
                keynodes[item.arg] = item.value
                continue
            table = single(self.opened(value), Map)
            if table is not None:
                keywords.update({name: entry for name, entry, _ in table.entries if isinstance(name, str)})
                rest = [part for part in (table.spread, self.pool.map((), table.more) if table.more is not None else None) if part is not None]
            else:
                rest = [value]
            for part in rest:
                spread = part if spread is None else self.pool.join(spread, part)
        return Given(positional, keywords, star, spread, tuple(nodes), keynodes)

    def _super(self, node: ast.Call, act) -> Value:
        function = act.function
        while function is not None and function.owner is None:
            function = function.outer
        receiver = self.lookup(function.parameters[0].arg, act) if function is not None and function.parameters else self.pool.nothing
        if function is None or single(receiver, (Obj, Cls)) is None:
            return self.pool.of(self.pool.atom(Ext, "super"))
        return self.pool.of(self.pool.atom(Super, receiver, function.owner))

    # ------------------------------------------------------------ calling a value

    def apply(self, target: Value, given: Given, act, node: ast.AST | None = None) -> Value:
        """Call something: every function the value may be is followed."""
        pool = self.pool
        called = [atom for atom in target.atoms if not (isinstance(atom, Const) and atom.value is None)]
        results = self.each(act, [lambda atom=atom: self._apply_one(atom, given, act, node) for atom in called]) if called else []
        if not target.atoms:                                    # a function taken from data
            self.problem("DYNAMIC_CALL", act, self.shown(node), self.as_value(node))
            results.append(self.outside("", given, act, node, record=False))
        return pool.join(*results) if results else pool.nothing

    def _apply_one(self, atom: Atom, given: Given, act, node) -> Value:
        pool = self.pool
        if isinstance(atom, Func):
            return self.call_function(atom, given, act, node)
        if isinstance(atom, Cls):
            return self.create(atom, given, act, node)
        if isinstance(atom, Ext):
            return self.library(atom.name, given, act, node)
        if isinstance(atom, Hook):
            return self.hooked(atom, given, act, node)
        if isinstance(atom, Partial):
            merged = Given([*atom.args, *given.positional], {**dict(atom.keywords), **given.keywords}, given.star, given.spread, (None,) * len(atom.args) + given.nodes, given.keynodes)
            return self.apply(atom.target, merged, act, node)
        if isinstance(atom, Obj):
            return self.call_method(pool.of(atom), "__call__", given, act, node)
        if isinstance(atom, Lib):
            return self.library(atom.type, given, act, node) if atom.type != "data" else self.call_unknown(pool.atom(Unknown, "data", ""), given, act, node)
        if isinstance(atom, Unknown):
            return self.call_unknown(atom, given, act, node)
        self.problem("DYNAMIC_CALL", act, self.shown(node), self.as_value(node))        # plain data is not a function
        return pool.nothing

    def call_unknown(self, atom: Unknown, given: Given, act, node) -> Value:
        self.note(act, node, f"?.{atom.note.rpartition('.')[2]}" if atom.note and atom.kind in ("undefined", "missing", "named", "env") else "?", given)
        if atom.kind in ("computed", "undefined", "missing"):
            code = {"computed": "DYNAMIC_CALL", "undefined": "UNDEFINED_NAME", "missing": "MISSING_CODE"}[atom.kind]
            self.problem(code, act, atom.note or self.shown(node), self.computed_on.get(atom.note, self.as_value(node)) if atom.kind == "computed" else ())
        elif atom.kind == "data":
            self.problem("DYNAMIC_CALL", act, self.shown(node), self.as_value(node))
        elif atom.kind in ("named", "env"):                     # client.close, whatever client is: a library call with a name
            return self.outside(f"?.{atom.note.rpartition('.')[2]}", given, act, node)
        else:
            self.unresolved("DYNAMIC_CALL", act, node, self.shown(node))
        return self.outside(f"?.{atom.note}" if atom.note else "", given, act, node, record=atom.kind not in ("param", "data"))

    def _finishes(self, function: Function, node) -> bool:
        """Has the function run when the call returns? A coroutine runs when it is awaited, a generator when it is iterated:
        a check in one that nobody waits for stops nothing."""
        if isinstance(function.node, ast.AsyncFunctionDef) and isinstance(node, ast.Call) and id(node) not in self.awaited:
            return False
        if function.is_lambda or function.decorated_with("contextmanager", "asynccontextmanager"):
            return True
        if not hasattr(function.node, "yields"):
            function.node.yields = any(isinstance(child, (ast.Yield, ast.YieldFrom)) for child in own_nodes(function.node))
        return not function.node.yields

    def by_name(self, target, given: Given) -> Given:
        """Positional arguments under the names of the parameters they fill."""
        places = parameters(self.names, target) if given.star is None else []
        named = {name: value for name, value in zip(places, given.positional) if name not in given.keywords}
        return given._replace(positional=given.positional[len(places):], keywords={**named, **given.keywords}, nodes=given.nodes[len(places):]) if named else given

    def _with_defaults(self, function: Function, bound: bool, given: Given) -> Given:
        """The arguments of a call and the fixed defaults it leaves in place: rate("go") with n=5."""
        if given.star is not None or given.spread is not None:
            return given
        spec = function.node.args
        ordered = [arg.arg for arg in [*spec.posonlyargs, *spec.args]]
        defaults = dict(zip(reversed(ordered), reversed(spec.defaults))) | {arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None}
        filled = {*ordered[:len(given.positional) + bound], *given.keywords}
        given = self.by_name(function, given)
        left = {name: self.pool.const(node.value) for name, node in defaults.items() if name not in filled and isinstance(node, ast.Constant) and node.value is not None and node.value is not ...}
        return given._replace(keywords={**given.keywords, **left}) if left else given

    @staticmethod
    def as_value(node: ast.AST | None) -> tuple[str]:
        """An unknown object is called: any function used as a value may be behind it, or a method of this name."""
        return (f"value:{last_name(node) if isinstance(node, (ast.Call, ast.Attribute)) and not isinstance(getattr(node, 'func', None), ast.Subscript) else ''}",)

    def shown(self, node: ast.AST | None) -> str:
        """The called expression without names of local variables."""
        target = node.func if isinstance(node, ast.Call) else node
        if target is None:
            return "call"
        parts = [child.attr for child in ast.walk(target) if isinstance(child, ast.Attribute)]
        if isinstance(target, ast.Subscript):
            return f"function chosen from a table{' .' + parts[0] if parts else ''}"
        return "." + parts[0] if parts else "a function passed in as a value"

    def call_function(self, atom: Func, given: Given, act, node) -> Value:
        summary = self.invoke(atom, given, act, node)
        if atom.function.decorated_with("singledispatch"):
            for name in self.program.functions.values():
                if any(last_name(item) == "register" and root_name(item) == atom.function.name for item in name.decorators):
                    self.absorb(self.run_unknown(name), act, False)
        labels = [label for value in given.all() for label, _, _ in value.deep]
        return self.pool.with_weak(summary.result, labels) if labels else summary.result

    def invoke(self, atom: Func, given: Given, act, node):
        """Follow a local function and take over what it shows."""
        function = atom.function
        if not hasattr(function.node, "defines"):               # add("read", "Reads a note", ...) that builds a tool definition
            function.node.defines = any(isinstance(child, ast.Dict) and {key.value for key in child.keys if isinstance(key, ast.Constant)} & {"inputSchema", "input_schema"} for child in own_nodes(function.node))
        if not function.node.defines and not (function.name == "__init__" and isinstance(node, ast.Call) and last_name(node) != "__init__"):       # listed as the class
            self.note(act, node, function.key, self._with_defaults(function, atom.receiver is not None, given))
        if len(self.stack) > self.max_depth:
            self.problem("DEPTH_LIMIT", act, function.key)
            summary = self._cut(act, function, {str(position): value for position, value in enumerate(given.all())})
            summary.children.clear()
            return summary
        values, sources = self.bind(function, atom.receiver, given, atom.frame)
        receiver = function.parameters[0].arg if atom.receiver is not None and function.parameters else None
        summary = self.run(function, values, atom.frame, receiver, function.owner)
        self.absorb(summary, act, self._finishes(function, node), node)
        for name, value in summary.changed.items():
            if sources.get(name) is not None:
                self.write_back(sources[name], value, act)
        if summary.receiver is not None and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            self.write_back(node.func.value, summary.receiver, act)
        if not summary.returns and not function.decorated_with("overload") and self._finishes(function, node):
            act.stopped = True                                  # it always raises
        return summary

    def bind(self, function: Function, receiver: Value | None, given: Given, frame) -> tuple[dict[str, Value], dict[str, ast.expr]]:
        """Which parameter gets which value, and the expression each value came from."""
        pool, spec, values, sources = self.pool, function.node.args, {}, {}
        positional, nodes, keywords = list(given.positional), list(given.nodes) + [None] * len(given.positional), dict(given.keywords)
        if receiver is not None:
            positional.insert(0, receiver)
            nodes.insert(0, None)
        ordered = [*spec.posonlyargs, *spec.args]
        defaults = dict(zip(reversed([arg.arg for arg in ordered]), reversed(spec.defaults)))
        defaults.update({arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None})
        for position, arg in enumerate(ordered):
            if position < len(positional):
                values[arg.arg], sources[arg.arg] = positional[position], nodes[position]
        for arg in [*ordered, *spec.kwonlyargs]:
            name = arg.arg
            if name in values:
                continue
            if name in keywords:
                values[name], sources[name] = keywords.pop(name), given.keynodes.get(name)
            elif given.star is not None and arg in ordered:
                values[name] = given.star
            elif given.spread is not None:
                values[name] = self.item(given.spread, pool.const(name), self.stack[-1] if self.stack else None)
                if name in defaults and single(given.spread, Args) is None:
                    values[name] = pool.join(values[name], self.default(function, defaults[name], frame))
            elif name in defaults:
                values[name] = self.default(function, defaults[name], frame)
            else:
                values[name] = pool.nothing
        if spec.vararg:
            values[spec.vararg.arg] = pool.seq("tuple", positional[len(ordered):], given.star)
        if spec.kwarg:
            rest = pool.map([(name, value, True) for name, value in keywords.items()], None, given.spread)
            values[spec.kwarg.arg] = given.spread if not keywords and given.spread is not None and single(given.spread, Args) else rest
        return values, sources

    def default(self, function: Function, node: ast.expr, frame) -> Value:
        if isinstance(node, ast.Constant):
            return self.pool.const(node.value)
        act = self.top_level(function.module)
        if frame is not None:
            act.frame.parent = frame
        self.stack.append(act)
        try:
            return self.field_default(node, act)
        finally:
            self.stack.pop()

    # ------------------------------------------------------------ calling a method

    def call_method(self, owner: Value, name: str, given: Given, act, node) -> Value:
        """owner.name(...)"""
        pool, results = self.pool, []
        if name in ("mount", "import_server") and self.registrar is not None and isinstance(node, ast.Call):
            self.registrar.mount(given, act, node)
        if name in _HOOK_METHODS and not any(isinstance(atom, (Obj, Cls, Mod)) and self._defines(atom, name) for atom in owner.atoms):
            found = self.register(owner, name, given, act, node)
            if found is not None:
                return found
        if name in ("model_validate", "parse_obj") and given.positional and single(owner, Cls) and self.is_model(owner.atoms[0].cls) and self.names.method(owner.atoms[0].cls, name) is None:
            return self.create(owner.atoms[0], Given([], {}, None, given.positional[0]), act, node)
        if name in known.TASK_METHODS and any(isinstance(atom, Obj) for atom in owner.atoms) and not any(isinstance(atom, Obj) and self.has(atom, name) for atom in owner.atoms):
            for value in given.all():
                self.escape(value, act, node=node)
            return owner if name == "result" else pool.nothing
        holders = self.holders(owner, name)
        several, before, states = sum(isinstance(atom, (Obj, Cls, Mod, Super)) for atom in holders) > 1, act.seen, []
        for atom in holders:
            part = pool.value((atom,), owner.taint if isinstance(atom, (Lib, Text)) else (), owner.weak, None, owner.tool, owner.setting)
            if isinstance(atom, (Obj, Cls, Mod, Super)):
                found = self.attribute(part, name, act, node)
                if several:                                     # objects of different classes: only common checks count
                    act.seen = dict(before)
                results.append(self.apply(found, given, act, node) if found is not pool.anything else self.unknown_method(None, name, given, act, node))
                states.append(act.seen)
            elif isinstance(atom, Ext):
                results.append(self.library(known.canonical(f"{atom.name}.{name}"), given, act, node))
            elif isinstance(atom, Lib):
                results.append(self.library_method(part, atom, name, given, act, node))
            elif isinstance(atom, (Seq, Map, Args, Const, Text)) or type(atom).__name__ == "Literal":
                results.append(self.data_method(part, name, given, act, node))
            elif isinstance(atom, Request):
                results.append(self.item(part, given.positional[0], act) if name == "get" and given.positional else pool.nothing)
            elif isinstance(atom, Func):
                results.append(pool.nothing if name in ("cache_clear", "cache_info", "register") else self.apply(part, given, act, node))
            elif isinstance(atom, Hook):
                results.append(pool.nothing)
            elif not owner.taint and len(owner.atoms) == 1:
                results.append(self.unknown_method(atom, name, given, act, node))
        if several:
            act.seen = {label: frozenset.intersection(*[state[label] for state in states]) for label in states[0] if all(label in state for state in states)}
        if owner.taint and not any(isinstance(atom, (Lib, Text)) for atom in owner.atoms):
            results.append(self.data_method(pool.value((), owner.taint, owner.weak, owner.exact, owner.tool), name, given, act, node))
        elif not owner.atoms:
            results.append(self.unknown_method(None, name, given, act, node))
        return pool.join(*results) if results else self.unknown_method(None, name, given, act, node)

    def _defines(self, atom: Atom, name: str) -> bool:
        if isinstance(atom, Mod):
            return name in atom.module.functions
        return self.names.method(atom.cls, name) is not None

    def unknown_method(self, atom: Unknown | None, name: str, given: Given, act, node) -> Value:
        """A method of something we know nothing about: a local class may define it, otherwise it belongs to a library."""
        if atom is not None and atom.kind == "undefined":
            return self.call_unknown(self.pool.atom(Unknown, "undefined", f"{atom.note}.{name}"), given, act, node)
        if atom is not None and atom.kind == "missing":
            return self.call_unknown(self.pool.atom(Unknown, "missing", f"{atom.note}.{name}"), given, act, node)
        methods = self.program.methods_named.get(name, ()) if name not in known.PURE_METHODS else ()
        if (not methods or len({method.owner for method in methods}) > 3) and (act is None or (id(node), f"?.{name}") not in act.summary.calls):
            self.note(act, node, f"?.{name}", given)
        if methods and len({method.owner for method in methods}) <= 3:
            results = self.each(act, [lambda method=method: self.call_function(self.pool.atom(Func, method, None if method.decorated_with("staticmethod") else self.instance(method.owner), None, None), given, act, node) for method in methods])
            act.stopped = False
            return self.pool.join(*results)
        if name in known.READ_METHODS | known.WRITE_METHODS and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and known.CLIENT_NAME.search(last_name(node.func.value)):
            return self.library(f"httpx.Client.{name}", given, act, node)
        if name in known.PURE_METHODS:
            kept = (atom,) if atom is not None and atom.kind == "env" and not any(value.deep for value in given.all()) else ()       # a setting stays one after strip() and the like
            return self.pool.carrying(kept, *given.all()) if given.all() else self.pool.of(*kept)
        called = self._callback(f"?.{name}", name, given, act, node)
        if called is not None:
            return called
        return self.outside(f"?.{name}", given, act, node)

    # ------------------------------------------------------------ text, lists and dictionaries

    def data_method(self, owner: Value, name: str, given: Given, act, node) -> Value:
        """Methods of text and containers, including those that change the container in place."""
        self.note(act, node, f"?.{name}", given, owner)
        pool, whole = self.pool, self.opened(owner)
        sequence, table, args = single(whole, Seq), single(whole, Map), single(whole, Args)
        texts, parameters = constants(owner), [constants(value) for value in given.positional]
        if texts and isinstance(texts[0], str) and len(texts) == 1 and all(len(item) == 1 for item in parameters) and not given.keywords and name in known.PURE_METHODS and hasattr(str, name) \
                and name not in ("format", "join", "center", "ljust", "rjust", "zfill", "expandtabs", "encode"):
            try:
                return pool.by_tool(self._plain(getattr(texts[0], name)(*(item[0] for item in parameters))), owner.tool)
            except (TypeError, ValueError, IndexError, AttributeError):
                return pool.nothing
        if name == "join" and texts and given.positional:
            items, element = self.iterate(given.positional[0])
            parts = [part for position, item in enumerate(items) for part in ((str(texts[0]), item) if position else (item,))] if items is not None and len(items) < 60 else [element]
            return pool.text(parts)
        if name == "format" and texts:
            return self._format(texts[0], given)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and name in MUTATORS and (sequence or table or args or (whole.taint and name in ("append", "extend", "update"))):
            return self._mutate(whole, sequence, table, name, given, act, node)
        if (table or args) and name in ("get", "pop") and given.positional:
            found = self.item(owner, given.positional[0], act, node.func.value if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else None, node)
            present = table is not None and constants(given.positional[0]) and all((entry := table.find(key)) is not None and entry[1] for key in constants(given.positional[0]))
            fallback = given.get(1, "default") or pool.none
            if present or (args is not None and constants(given.positional[0])):
                return found
            missing = table is not None and table.more is None and table.spread is None and constants(given.positional[0]) and all(table.find(key) is None for key in constants(given.positional[0]))
            return pool.by_tool(fallback if missing else pool.join(found, fallback), given.positional[0].tool)
        if name in ("copy", "__copy__"):
            return pool.changed(owner)
        if table is not None and name in ("items", "keys", "values"):
            if table.more is None and table.spread is None and all(always for _, _, always in table.entries):
                entries = [pool.seq("tuple", (pool.const(key), value)) if name == "items" else pool.const(key) if name == "keys" else value for key, value, _ in table.entries]
                return pool.seq("list", entries)
            values = [value for _, value, _ in table.entries] + [part for part in (table.more,) if part is not None] + ([self.iterate_values(table.spread)] if table.spread is not None else [])
            element = pool.join(*values) if values else pool.nothing
            return pool.seq("list", (), pool.seq("tuple", (pool.nothing, element)) if name == "items" else pool.nothing if name == "keys" else element)
        if args is not None and name in ("items", "keys", "values"):
            return pool.seq("list", (), pool.seq("tuple", (pool.label("arguments"),) * 2) if name == "items" else pool.label("arguments"))
        if name == "items" and whole.taint:
            part = pool.changed(owner)
            return pool.seq("list", (), pool.seq("tuple", (part, part)))
        if known.judges(f"str.{name}"):
            return pool.carrying((), owner, *given.all(), weak=True)
        if name in known.PURE_METHODS or hasattr(str, name) or hasattr(dict, name) or hasattr(list, name):
            made = self.computed(name, [owner, *given.all()])
            if made is not None and name not in ("split", "rsplit", "splitlines", "keys", "values", "partition", "rpartition", "groups"):
                return made
            carried = pool.carrying((), pool.changed(owner), *given.all())
            return pool.seq("list", (), carried) if name in ("split", "rsplit", "splitlines", "keys", "values", "partition", "rpartition", "groups") else carried
        self.unresolved("UNRESOLVED_CALL", act, node, f"?.{name}")
        return self.unknown_method(None, name, Given([pool.changed(owner), *given.positional], given.keywords, given.star, given.spread), act, node)

    def iterate_values(self, table: Value) -> Value:
        return self.pool.label("arguments") if single(table, Args) else self.pool.join(*[value for atom in table.atoms for value in contents(atom)], self.pool.value((), table.taint))

    def _plain(self, result) -> Value:
        if isinstance(result, (list, tuple)):
            return self.pool.seq("list" if isinstance(result, list) else "tuple", [self._plain(item) for item in result])
        return self.pool.const(result) if isinstance(result, (str, int, bool, bytes)) else self.pool.nothing

    def _format(self, template: str, given: Given) -> Value:
        parts, rest, position = [], template, 0
        while "{" in rest:
            before, _, rest = rest.partition("{")
            field, _, rest = rest.partition("}")
            name = field.partition(":")[0].partition("!")[0].partition(".")[0].partition("[")[0]
            value = given.keywords.get(name) if name and not name.isdigit() else given.get(int(name) if name else position)
            position += not name
            parts += [before, value if value is not None else (given.spread or self.pool.anything)]
        return self.pool.text([*parts, rest])

    def _mutate(self, whole: Value, sequence: Seq | None, table: Map | None, name: str, given: Given, act, node: ast.Call) -> Value:
        """append, extend, update, pop ...: the variable the container is in gets the new content."""
        pool, first = self.pool, given.positional[0] if given.positional else None
        result, changed = pool.nothing, whole
        if sequence is not None:
            items, more = sequence.items, sequence.more
            if name in ("append", "add", "appendleft", "insert") and given.positional:
                value = given.positional[-1]
                if name in ("append", "add") and more is None:
                    changed = pool.seq(sequence.kind, (*items, value))
                elif name in ("append", "add"):
                    changed = pool.seq(sequence.kind, items, pool.join(more, value))
                else:
                    at = constants(first)[0] if name == "insert" and constants(first) and type(constants(first)[0]) is int else 0
                    changed = pool.seq(sequence.kind, (*items[:at], value, *items[at:]), more)
            elif name in ("extend", "update", "extendleft") and first is not None:
                known_items, element = self.iterate(first)
                changed = pool.seq(sequence.kind, (*items, *known_items)) if known_items is not None and more is None else pool.seq(sequence.kind, items, pool.join(*([more] if more is not None else []), element))
            elif name in ("pop", "popleft", "remove", "discard"):
                result = self.iterate(pool.of(sequence))[1]
                changed = pool.seq(sequence.kind, (), result)
            elif name == "clear":
                changed = pool.seq(sequence.kind)
            elif name in ("sort", "reverse"):
                changed = pool.seq(sequence.kind, (), self.iterate(pool.of(sequence))[1])
                if "key" in given.keywords:
                    self.escape(given.keywords["key"], act)
        elif name == "update":
            changed = whole
            for value in ([first] if first is not None else []) + ([pool.map([(key, value, True) for key, value in given.keywords.items()], None, given.spread)] if given.keywords or given.spread else []):
                changed = self.merged(changed, value)
        elif name in ("setdefault", "pop") and first is not None:
            fallback = given.get(1, "default") or pool.none
            result = pool.join(self.item(whole, first, act), fallback)
            if name == "setdefault":
                changed = self.stored(whole, first, result, act)
        elif name == "clear" and table is not None:
            changed = pool.map(())
        elif whole.taint and first is not None:
            changed = pool.join(whole, pool.value((), first.deep))
        if changed is not whole:
            self.write_back(node.func.value, changed, act)
        return result

    # ------------------------------------------------------------ libraries

    def library_method(self, owner: Value, atom: Lib, name: str, given: Given, act, node) -> Value:
        """A method of a library object."""
        pool, kind, text = self.pool, atom.type, atom.text
        full = known.canonical(f"{kind}.{name}")
        self.note(act, node, full if kind != "data" else f"?.{name}", given, owner)
        if kind == "pathlib.Path":
            if name in ("joinpath", "with_name") or (name == "__truediv__"):
                return self.path(pool.text([owner, *(part for value in given.positional for part in ("/", value))]))
            if name in _KEEP_PATH and name != "samefile":
                return pool.changed(owner)
            if known.judges(full):
                return pool.carrying((), owner, *given.all(), weak=True)
        if kind in ("os.environ", "os.environ.copy"):
            if name in ("get", "pop", "setdefault") and given.positional:
                default = given.get(1, "default")
                found = self.environment(given.positional[0], act, node, default)
                return pool.join(found, default) if default is not None else found
            if name in ("copy", "items", "values", "keys"):
                if name != "keys" and kind == "os.environ":
                    self.whole_environment(node, act)
                return pool.of(pool.atom(Lib, "os.environ.copy", None))
            return pool.nothing
        if kind == "data" and name not in known.PURE_METHODS:
            return self.unknown_method(None, name, given, act, node) if not hasattr(str, name) and not hasattr(dict, name) else pool.nothing
        if kind == "data":
            return pool.carrying((atom,), owner, *given.all())
        place = 1 if name in ("request", "stream", "build_request", "urlopen") else 0
        if kind in known.HTTP_CLIENTS and text is not None and given.get(place, "url") is not None:      # a client with a base URL
            whole = pool.text([text, "/", given.get(place, "url")])
            given = given._replace(positional=[*given.positional[:place], whole, *given.positional[place + 1:]]) if len(given.positional) > place else given._replace(keywords={**given.keywords, "url": whole})
        if kind == "httpx.Request" and text is not None:
            return pool.nothing
        return self.library(full, given, act, node, owner)

    def library(self, name: str, given: Given, act, node, owner: Value | Atom | None = None) -> Value:
        """Call something from a library by its dotted name."""
        self.note(act, node, name, given)
        pool = self.pool
        receiver = owner if isinstance(owner, Value) else None
        special = getattr(self, "l_" + name.replace(".", "_"), None)
        if special is not None:
            result = special(given, act, node)
            if result is not None:
                return result
        if name.rpartition(".")[2] in _TOOL_CLASSES or name.rpartition(".")[0].rpartition(".")[2] in _TOOL_CLASSES or any(key in given.keywords for key in ("on_call_tool", "on_list_tools")) or \
                ("tools" in given.keywords and name.rpartition(".")[2].endswith(("MCP", "Server"))):
            found = self.register_constructor(name, given, act, node)
            if found is not None:
                return found
        called = self._callback(name, name.rpartition(".")[2], given, act, node)
        if called is not None:
            return called
        position = known.PASS_THROUGH.get(name, 0 if name.rpartition(".")[2] in known.PASS_BY_METHOD else None)
        if position is not None and given.get(position) is not None:
            for value in given.all():
                if value is not given.get(position):
                    self.escape(value, act, node=node)
            return pool.changed(given.get(position)) if name in ("copy.copy", "copy.deepcopy") else given.get(position)
        if name in known.GATHERS:
            return pool.seq("list", given.positional, given.star)
        if name in _COPIES:
            return self._copy(name, given, act)
        if name in _PATH_TEXT:
            return self._path_text(name, given)
        setting = single(given.positional[0], Unknown) if len(given.positional) == 1 and not given.keywords else None
        if setting is not None and setting.kind == "env" and known.is_harmless(name) and known.operations(name) is None:
            return given.positional[0]                          # int(os.getenv(...)) is still that setting
        operated = self.operate(name, given, act, node, receiver)
        for value in given.all():
            self.escape(value, act, node=node)
        cleaned = known.cleaner(name)
        if cleaned is not None:
            number = cleaned in known.NUMBERS
            found = constants(given.positional[0]) if given.positional else []
            if name == "int" and len(found) == 1 and str(found[0]).lstrip("-").isdigit():
                return pool.const(int(found[0]))
            return pool.carrying((pool.atom(Lib, name, None),) if cleaned == "digest" else (), *given.all(), checks=[pool.check(f"type:{cleaned}" if number else f"clean:{cleaned}")])
        kind = known.result_type(name)
        if operated or known.is_harmless(name):
            if name == "shutil.which" and given.positional and constants(given.positional[0]):
                return pool.of(pool.atom(Unknown, "env", f"path of {constants(given.positional[0])[0]}"))
            if known.judges(name):
                return pool.carrying((), *([receiver] if receiver is not None else []), *given.all(), weak=True)
            if name == "re.sub" and len(given.positional) > 2 and constants(given.positional[0]):
                pattern = str(constants(given.positional[0])[0])
                return pool.carrying((), given.positional[1], given.positional[2], checks=[pool.check(f"clean:re.sub({pattern!r})")] if "[^" in pattern else ())
            if operated:
                return self._made(name, kind, given, receiver)
            made = self.computed(name, given.all()) if kind is None and receiver is None and given.all() else None
            if made is not None:
                return made
            return pool.carrying((pool.atom(Lib, kind or ("data" if name in known.BUILTINS or name.startswith("json.") else name if name.count(".") < 6 else "data"), None),),
                                 *([receiver] if receiver is not None else []), *given.all())
        return self.outside(name, given, act, node, receiver=receiver, kind=kind)

    def _made(self, name: str, kind: str | None, given: Given, receiver: Value | None) -> Value:
        """Result of an operation: data from outside, or an object that stands for the opened target."""
        pool, target = self.pool, given.get(0, "path", "file", "filename", "url", "database")
        if name == "sqlite3.connect" or kind in ("git.Repo", "zipfile.ZipFile", "tarfile.TarFile", "io.file") or name in known.HTTP_CLIENTS:
            return pool.of(pool.atom(Lib, kind or "data", target if kind == "git.Repo" else None))
        if name in ("pathlib.Path.iterdir", "pathlib.Path.glob", "pathlib.Path.rglob") and receiver is not None:
            return pool.seq("list", (), self.path(pool.text([receiver, "/", pool.anything])))
        if name in ("os.listdir", "os.scandir", "glob.glob", "glob.iglob", "os.walk") and target is not None:
            return pool.seq("list", (), pool.text([target, "/", pool.anything]) if name.startswith("glob") else pool.anything)
        return pool.of(pool.atom(Lib, kind or "data", None))

    def outside(self, name: str, given: Given, act, node, record: bool = True, receiver: Value | None = None, kind: str | None = None, constructor: bool = False) -> Value:
        """A library call Plumbline does not recognise: note it with the arguments it receives."""
        pool, values = self.pool, given.all()
        for value in values:
            self.escape(value, act, node=node)
        shown = name or "?"
        if not constructor:
            self.unresolved("UNRESOLVED_CALL", act, node, shown)
        sources = [value for value in [receiver, *values] if value is not None]
        if record and sources:
            self.reach(None, shown, pool.carrying((), *sources), act, node)
        kept = tuple(part for value in values for part in value.atoms if isinstance(part, Func)) if len(values) == 1 else ()
        made = (pool.atom(Lib, kind or name, None),) if name and not name.startswith("?") and name.count(".") < 7 else ()
        return pool.carrying(kept or made, *sources, opaque=True)

    def escape(self, value: Value, act, depth: int = 0, node: ast.AST | None = None) -> None:
        """A function handed to code we do not follow may be called there, with arguments we do not know."""
        for atom in value.atoms:
            if isinstance(atom, Lib) and atom.text is None and known.operations(atom.type):         # path.unlink handed to a library
                for operation in known.operations(atom.type):
                    self.reach(operation.kind, atom.type, self.pool.value((), value.taint), act, node or act.function and act.function.node)
            if isinstance(atom, Func):
                if len(self.stack) > self.max_depth or any(item.function is atom.function for item in self.stack):
                    continue
                if self.starting and atom.function not in self.starting and isinstance(node, ast.Call) and last_name(node) == "set_defaults":
                    continue                                    # argparse: the function of another command of the program
                self.absorb(self.run_unknown(atom.function, atom.frame, atom.receiver), act, False, node)
            elif isinstance(atom, Partial):
                self.apply(atom.target, Given(list(atom.args), dict(atom.keywords)), act, None)
            elif isinstance(atom, (Seq, Map)) and depth < 3:
                for part in contents(atom)[:60]:
                    self.escape(part, act, depth + 1, node)

    def _callback(self, name: str, method: str, given: Given, act, node) -> Value | None:
        """Library calls that run a function they are given."""
        pool = self.pool
        position = known.RUNS_WITH_REST.get(name, known.RUNS_BY_METHOD.get(method) if "." in name else None)
        if position is not None:
            target = given.get(position, "func", "function", "fn", "target")
            if target is None or (target.atoms and all(isinstance(atom, Const) for atom in target.atoms)):
                return None
            rest = Given(given.positional[position + 1:], {key: value for key, value in given.keywords.items() if key not in ("limiter", "cancellable", "abandon_on_cancel")}, given.star, given.spread,
                         given.nodes[position + 1:], given.keynodes)
            return self._run_there(target, given.nodes[position] if position < len(given.nodes) else None, rest, act, node, name in known.RUNS_NOW or id(node) in self.awaited)
        if name in known.RUNS_PER_ITEM and len(given.positional) > 1:
            elements = [self.iterate(value) for value in given.positional[1:]]
            items = elements[0][0] if len(elements) == 1 and name in ("map",) else None
            if single(given.positional[0], Const) is not None:       # filter(None, x)
                return pool.seq("list", (), elements[0][1])
            if items is not None and len(items) <= self.unroll:
                return pool.seq("list", [self.apply(given.positional[0], self.given([item]), act, node) for item in items])
            result = self.apply(given.positional[0], self.given([element for _, element in elements]), act, node)
            act.stopped = False
            return pool.seq("list", (), result if name != "filter" else elements[0][1])
        if name in known.THREADS or name == "functools.partial":
            target = given.get(None, "target") or given.get(0 if name == "functools.partial" else 1, "function")
            if target is None:
                return None
            if name == "functools.partial":
                return pool.of(pool.atom(Partial, target, tuple(given.positional[1:]), tuple(sorted(given.keywords.items()))))
            passed = given.keywords.get("args")
            items, element = self.iterate(passed) if passed is not None else ([], pool.nothing)
            extra = single(given.keywords["kwargs"], Map) if "kwargs" in given.keywords else None
            self._run_there(target, given.keynodes.get("target"), Given(items or [], {key: value for key, value, _ in extra.entries} if extra else {}, None if items is not None else element), act, node, False)
            return pool.of(pool.atom(Lib, "threading.Thread", None))
        if name == "functools.wraps" and given.positional:
            return pool.of(pool.atom(Hook, "wraps", _frozen(given)))
        return None

    def _run_there(self, target: Value, written: ast.AST | None, given: Given, act, node, now: bool) -> Value:
        """A function that a library runs. A method of a library object, such as `path.unlink`, is that method called here.
        Its checks count behind the call only when somebody waits for it."""
        seen = act.seen
        act.seen = dict(seen)
        method = isinstance(written, ast.Attribute) and not any(isinstance(atom, (Func, Partial, Cls)) for atom in target.atoms) and self.names.dotted(written, act.function, act.module).kind not in ("function", "class", "library", "builtin")
        result = self.call_method(self.ev(written.value, act), written.attr, given, act, node) if method else self.apply(target, given, act, node)
        act.stopped = False
        if not now:
            act.seen = seen
        return result

    def _copy(self, name: str, given: Given, act) -> Value:
        """list(x), dict(x), sorted(x) ..."""
        pool = self.pool
        if name in ("dict", "collections.OrderedDict", "collections.ChainMap"):
            result = pool.map([(key, value, True) for key, value in given.keywords.items()], None, given.spread)
            if not given.positional:
                return result
            first = given.positional[0]
            if single(first, Args) is not None or single(self.opened(first), Map) is not None or first.taint:
                return self.merged(first, result) if given.keywords or given.spread else pool.changed(first)
            items, element = self.iterate(first)
            pairs = [self.iterate(item)[0] for item in items] if items is not None else [None]
            if all(pair is not None and len(pair) == 2 and len(constants(pair[0])) == 1 for pair in pairs):
                return pool.map([(constants(pair[0])[0], pair[1], True) for pair in pairs])
            return pool.map((), self.iterate(element)[1])
        if "key" in given.keywords:
            self.escape(given.keywords["key"], act)
        if not given.positional:
            return pool.seq({"tuple": "tuple", "set": "set", "frozenset": "set"}.get(name, "list"))
        items, element = self.iterate(given.positional[0])
        kind = {"tuple": "tuple", "set": "set", "frozenset": "set"}.get(name, "list")
        if name == "sorted" and items is not None and all(len(constants(item)) == 1 for item in items):
            items = sorted(items, key=lambda item: str(constants(item)[0]))
        result = pool.seq(kind, items) if items is not None else pool.seq(kind, (), element)
        return pool.by_tool(result, given.positional[0].tool)

    def _path_text(self, name: str, given: Given) -> Value:
        value = given.get(0, "path", "s", "string") or self.pool.nothing
        text = literal_text(value)
        if name == "os.path.dirname" and text is not None:
            return self.pool.const(text.rpartition("/")[0])
        path = single(value, Lib)
        return self.pool.changed(path.text if path is not None and path.type == "pathlib.Path" and path.text is not None and not value.taint else value)

    # ------------------------------------------------------------ operations

    def operate(self, name: str, given: Given, act, node, receiver: Value | None) -> bool:
        """Record what a known library call reaches. True when the call is known to reach something."""
        pool = self.pool
        if name in known.OPENERS:
            position = known.OPENERS[name]
            mode = given.get(position, "mode") if name != "pathlib.Path.open" else given.get(0, "mode")
            text = constants(mode) if mode is not None else []
            unsure = given.spread is not None and mode is None
            kinds, sure = known.mode_kinds(name, str(text[0]) if len(text) == 1 else None, mode is not None or unsure)
            if not sure:
                self.unresolved("DYNAMIC_MODE", act, node, name)
            target = receiver if name == "pathlib.Path.open" else given.get(0, "file", "name", "filename")
            if target is not None and not self._in_memory(target):
                for kind in kinds:
                    self.record(kind, name, target, act, node)
            return True
        if name in known.SQL_CALLS:
            return self._sql(name, given, act, node)
        owner, _, method = name.rpartition(".")
        if owner in known.HTTP_CLIENTS and method in ("request", "stream", "urlopen", "send", "build_request", "Request"):
            return self._request(owner, name, method, given, act, node)
        if name in ("urllib.request.urlopen", "urllib.request.Request"):
            return self._urlopen(name, given, act, node)
        operations = known.operations(name)
        if operations is None:
            return False
        for operation in operations:
            if operation.position is None:
                target = receiver
            elif operation.position == -1:
                target = pool.seq("list", given.positional, given.star) if given.positional or given.star is not None else pool.nothing
                if name.startswith("git.Repo.git."):
                    target = pool.seq("list", [pool.const("git"), pool.const(method.replace("_", "-")), *given.positional, *given.keywords.values()], given.star)
            else:
                target = given.get(operation.position, *operation.keywords)
                if target is None and given.star is not None:
                    target = given.star
                elif target is None and given.spread is not None:
                    target = given.spread
            if target is None:
                if name.startswith(known.IN_MEMORY_WITHOUT_TARGET):
                    continue
                target = pool.of(pool.atom(Lib, "default", None)) if operation.kind in ("fs_read", "fs_write", "exec", "credential_read") else pool.nothing
            if operation.kind.startswith("fs_") and self._in_memory(target):
                continue
            if operation.kind == "exec":
                self._execute(name, target, given, act, node)
            else:
                self.record(operation.kind, name, target, act, node)
        return True

    @staticmethod
    def _in_memory(target: Value) -> bool:
        """A file object or buffer instead of a path: opening it was recorded already."""
        return bool(target.atoms) and all(isinstance(atom, Lib) and (atom.type == "io.file" or atom.type.startswith(("io.", "tempfile.", "httpx.Response"))) for atom in target.atoms)

    def record(self, kind: str, name: str, target: Value, act, node) -> None:
        self.reach(kind, name, target, act, node, self.starts(target, kind))
        text, _ = self.describe(target)
        if kind == "fs_read" and not target.deep and self.is_secret_file(text):
            self.reach("credential_read", name, target, act, node)

    def starts(self, target: Value, kind: str) -> list:
        """What the code itself puts before the caller's part: a host, a folder or a program."""
        pool = self.pool
        sequence = single(target, Seq)
        if sequence is not None and kind == "exec":
            first = sequence.items[0] if sequence.items else None
            if first is None or first.deep:
                return []
            return [pool.check(f"start:program {self.describe(first)[0] or 'chosen by the code'}", False)]
        parts = pieces(target)
        path = single(target, Lib)
        if path is not None and path.text is not None:
            parts = pieces(path.text)
        if not parts or (isinstance(parts[0], Value) and (parts[0].deep or len(parts) == 1)):
            return []
        before = ""
        for part in parts:
            if isinstance(part, Value) and part.deep:
                break
            before += part if isinstance(part, str) else "{}"               # some text that the code chose
        if kind.startswith("network"):
            match = _URL.match(before)
            if not match and isinstance(parts[0], Value):       # several addresses, or the default of a setting
                after = parts[1] if len(parts) > 1 and isinstance(parts[1], str) else ""
                hosts = {self._host(self.describe(self.pool.of(atom))[0], after) for atom in parts[0].atoms}
                if len(hosts) == 1 and None not in hosts:
                    return [pool.check(f"start:{hosts.pop()}")]
            if match:
                return [pool.check(f"start:{match.group()[:-1]}")]
            return [pool.check("start:address chosen by the code")] if before.startswith("{}") and "/" in before[2:] else []
        folder = before.rpartition("/")[0]
        shown = "chosen by the code" if "{}" in folder else self.portable(folder) or folder or "/"
        return [pool.check(f"start:folder {shown}", False)] if "/" in before else []

    @staticmethod
    def _host(text: str | None, after: str) -> str | None:
        """`https://host` of an address, or a configured one as a whole."""
        if text is not None and text.startswith("<configured: ") and "://" in text.partition(">")[0]:
            return text.partition(">")[0] + ">"
        match = _URL.match((text or "") + after)
        return match.group()[:-1] if match else None

    def _execute(self, name: str, target: Value, given: Given, act, node) -> None:
        """Every part of a command counts: the program, its arguments, input, environment and working folder."""
        pool = self.pool
        shell = given.keywords.get("shell")
        call = name + "(shell)" if shell is not None and constants(shell) != [False] and name.startswith("subprocess.") else name
        self.reach("exec", call, target, act, node, self.starts(target, "exec"))
        extra = [given.keywords[key] for key in ("input", "env", "cwd", "executable", "stdin") if key in given.keywords]
        for value in extra:
            if value.deep:
                self.reach("exec", call, pool.value((), value.deep), act, node)

    def _request(self, owner: str, name: str, method: str, given: Given, act, node) -> bool:
        if method in ("build_request", "Request"):
            return False
        if method == "send":
            request = given.get(0, "request")
            carried = single(request, Lib) if request is not None else None
            target = carried.text if carried is not None and carried.text is not None else request or self.pool.nothing
            kinds = (carried.type.partition(":")[2],) if carried is not None and ":" in carried.type else ("network_read", "network_write")
        else:
            verb = constants(given.get(0, "method")) if given.get(0, "method") is not None else []
            kinds, target = known.http_kinds(str(verb[0]) if len(verb) == 1 else None), given.get(1, "url") or self.pool.nothing
        for kind in kinds:
            self.record(kind, name, target, act, node)
        return True

    def _urlopen(self, name: str, given: Given, act, node) -> bool:
        if name.endswith("Request"):
            return False
        target = given.get(0, "url", "fullurl") or self.pool.nothing
        request, sends = single(target, Lib), given.get(1, "data") is not None and constants(given.get(1, "data")) != [None]
        if request is not None and request.type.startswith("httpx.Request"):
            sends, target = sends or request.type.endswith("network_write"), request.text or target
        self.record("network_write" if sends else "network_read", name, target, act, node)
        return True

    def l_urllib_request_Request(self, given: Given, act, node) -> Value:
        verb = constants(given.get(5, "method")) if given.get(5, "method") is not None else []
        sends = given.get(1, "data") is not None or (bool(verb) and str(verb[0]).lower() in known.WRITE_METHODS)
        url = given.get(0, "url") or self.pool.nothing
        return self.pool.value((self.pool.atom(Lib, f"httpx.Request:{'network_write' if sends else 'network_read'}", url),), url.deep)

    def l_httpx_AsyncClient_build_request(self, given: Given, act, node) -> Value:
        verb = constants(given.get(0, "method")) if given.get(0, "method") is not None else []
        url, kinds = given.get(1, "url") or self.pool.nothing, known.http_kinds(str(verb[0]) if verb else None)
        return self.pool.value((self.pool.atom(Lib, f"httpx.Request:{kinds[0]}" if len(kinds) == 1 else "httpx.Request", url),), url.deep)

    l_httpx_Client_build_request = l_httpx_AsyncClient_build_request

    def _client(self, given: Given, act, node, name: str) -> Value:
        for key, value in given.keywords.items():
            if key != "base_url":
                self.escape(value, act, node=node)
        base = given.keywords.get("base_url") or (given.positional[0] if name == "aiohttp.ClientSession" and given.positional else None)
        return self.pool.of(self.pool.atom(Lib, name, base))

    def l_httpx_AsyncClient(self, given, act, node):
        return self._client(given, act, node, "httpx.AsyncClient")

    def l_httpx_Client(self, given, act, node):
        return self._client(given, act, node, "httpx.Client")

    def l_aiohttp_ClientSession(self, given, act, node):
        return self._client(given, act, node, "aiohttp.ClientSession")

    def _sql(self, name: str, given: Given, act, node) -> bool:
        """SQL written in the code is classified; SQL from an argument is recorded as a call that receives it."""
        query = given.get(0, "sql", "query") or self.pool.nothing
        text = "".join(part if isinstance(part, str) else "?" for part in pieces(query))
        if query.deep:
            self.reach(None, name, query, act, node)
            if not known.SQL_READS.match(text):
                self.unresolved("DYNAMIC_SQL", act, node, name)
        elif known.SQL_WRITES.match(text):
            self.reach("fs_write", name, self.pool.const("database"), act, node)
        elif not known.SQL_READS.match(text):
            self.unresolved("DYNAMIC_SQL", act, node, name)
        return True

    # ------------------------------------------------------------ builtins and small library functions with a meaning of their own

    def l_os_getenv(self, given, act, node):
        default = given.get(1, "default")
        found = self.environment(given.positional[0], act, node, default) if given.positional else self.pool.nothing
        return self.pool.join(found, default) if default is not None else found

    def l_pathlib_Path(self, given, act, node):
        parts = [part for position, value in enumerate(given.positional) for part in (("/", value) if position else (value,))]
        return self.path(self.pool.text(parts) if parts else self.pool.const(".")) if given.star is None else self.path(self.pool.text([*parts, "/", given.star]))

    def l_pathlib_Path_home(self, given, act, node):
        return self.path(self.pool.const("~"))

    def l_pathlib_Path_cwd(self, given, act, node):
        return self.path(self.pool.const("."))

    l_os_getcwd = l_pathlib_Path_cwd

    def l_tempfile_gettempdir(self, given, act, node):
        return self.pool.const("(temporary folder)")

    def l_tempfile_mkdtemp(self, given, act, node):
        return self.pool.const("(temporary folder)")

    l_tempfile_TemporaryDirectory = l_tempfile_mkdtemp

    def l_os_path_join(self, given, act, node):
        parts = [part for position, value in enumerate(given.positional) for part in (("/", value) if position else (value,))]
        return self.pool.text(parts if given.star is None else [*parts, "/", given.star])

    def l_urllib_parse_urljoin(self, given, act, node):
        base, rest = given.get(0, "base") or self.pool.nothing, given.get(1, "url") or self.pool.nothing
        return self.pool.carrying((), base, rest) if rest.deep else self.pool.text([base, "/", rest])

    def l_str(self, given, act, node):
        if not given.positional:
            return self.pool.const("")
        value = given.positional[0]
        made = [atom for atom in value.atoms if isinstance(atom, Obj)]
        if made and self.names.method(made[0].cls, "__str__"):
            return self.call_method(value, "__str__", self.given([]), act, node)
        path = single(value, Lib)
        if path is not None and path.type == "pathlib.Path" and path.text is not None:
            return self.pool.with_taint(self.pool.changed(path.text), value.taint) if value.taint else path.text
        found = constants(value)
        return self.pool.const(str(found[0]), value.tool) if len(found) == 1 and not isinstance(found[0], bytes) else value

    def l_isinstance(self, given, act, node):
        if len(given.positional) < 2:
            return None
        return self._is_a(given.positional[0], given.positional[1])

    def _is_a(self, value: Value, wanted: Value) -> Value | None:
        names = []
        for atom in (item for part in (self.iterate(wanted)[0] or [wanted]) for item in part.atoms):
            names.append(atom.name if isinstance(atom, Ext) else atom.cls if isinstance(atom, Cls) else None)
        if value.taint or not value.atoms or None in names or not names:
            return None
        outcomes = set()
        for atom in value.atoms:
            if isinstance(atom, Const):
                kinds = {base.__name__ for base in type(atom.value).__mro__} | {"NoneType"} if atom.value is None else {base.__name__ for base in type(atom.value).__mro__}
                outcomes.add(any(isinstance(name, str) and (name.rpartition(".")[2] in kinds or (name.endswith(".Sequence") and isinstance(atom.value, str))) for name in names))
            elif isinstance(atom, (Args, Map)):
                outcomes.add(any(isinstance(name, str) and name.rpartition(".")[2] in ("dict", "Mapping", "MutableMapping", "object") for name in names))
            elif isinstance(atom, Seq) and atom.kind in ("list", "tuple"):
                outcomes.add(any(isinstance(name, str) and name.rpartition(".")[2] in (atom.kind, "Sequence", "Iterable", "Collection", "object") for name in names))
            elif isinstance(atom, Obj):
                ancestry, libraries = self.names.ancestry(atom.cls)
                if any(name in ancestry for name in names):
                    outcomes.add(True)
                elif libraries or not atom.whole or any(isinstance(name, str) for name in names):
                    return None
                else:
                    outcomes.add(False)
            else:
                return None
        return self.pool.const(outcomes.pop(), value.tool) if len(outcomes) == 1 else None

    def l_importlib_import_module(self, given, act, node):
        """A module imported by a name written in the code is an ordinary import."""
        names = self.readings(given.positional[0]) if given.positional else []
        names = names or self.named_in_code(node, 0, act)
        if not names or any(name.startswith(".") for name in names):
            before = pieces(given.positional[0])[0] if given.positional and pieces(given.positional[0]) else None
            start = min(names, key=len) if names else before if isinstance(before, str) else ""
            package = act.module.name if act.module.package else act.module.name.rpartition(".")[0]
            start = f"{package}.{start.lstrip('.')}" if start.startswith(".") else start
            likely = {module for name, module in self.program.modules.items() if start and (name.startswith(start) or name.endswith("." + start.rstrip(".")) or f".{start}" in f".{name}.")}
            self.problem("DYNAMIC_IMPORT", act, "a module whose name is computed", likely or {"all"})
            return None
        modules = [(self.program.module_for(name, act.module), name) for name in names]
        found = self.pool.join(*[self.pool.of(self.pool.atom(Mod, module)) if module is not None else self.library_value(name) for module, name in modules])
        return self.pool.with_weak(found, given.positional[0].labels)

    l___import__ = l_importlib_import_module

    def named_in_code(self, node: ast.AST, position: int, act) -> list[str]:
        """The names an argument can be when the code writes all of them out, also through an attribute or a small function."""
        if self.literals is None or not isinstance(node, ast.Call) or len(node.args) <= position:
            return []
        try:
            return sorted(self.literals(node.args[position], act.function, act.module) or ())
        except Exception:                                       # beyond what can be read: not known
            return []

    def _runs_text(self, given, act, node):
        """eval and exec: code that is not in the source cannot be followed, unless it is written there."""
        if not given.positional or not isinstance((constants(given.positional[0]) or [None])[0], str):
            self.problem("DYNAMIC_CODE", act, self.shown_name(node))
        return None

    l_eval = l_exec = _runs_text

    @staticmethod
    def shown_name(node) -> str:
        return last_name(node) if isinstance(node, ast.Call) else "code"

    def l_hasattr(self, given, act, node):
        names = constants(given.positional[1]) if len(given.positional) > 1 else []
        found = {self.has(atom, str(names[0])) if isinstance(atom, Obj) else None for atom in given.positional[0].atoms} if len(names) == 1 else {None}
        return self.pool.const(False) if found == {False} else None

    def l_getattr(self, given, act, node):
        if len(given.positional) < 2:
            return None
        owner, names = given.positional[0], constants(given.positional[1])
        fallback = [given.positional[2]] if len(given.positional) > 2 else []
        names = names or (self.named_in_code(node, 1, act) if not given.positional[1].deep else [])
        if names and all(isinstance(name, str) for name in names):
            found = [self.attribute(owner, name, act, node) for name in names]
            plain = (self.pool.atom(Lib, "data", None), *self.pool.anything.atoms)          # whatever it is, it has a name
            found = [self.pool.value(tuple(dict.fromkeys(self.pool.atom(Unknown, "named", name) if atom in plain else atom for atom in value.atoms or plain)), value.taint, value.weak, value.exact)
                     for name, value in zip(names, found)]
            real = [value for value in found if not (single(value, Unknown) is not None and value.atoms[0].kind in ("missing", "undefined"))]
            return self.pool.by_tool(self.pool.join(*(real or ([] if fallback else found)), *(fallback if not real or not all(isinstance(atom, (Func, Obj)) for value in real for atom in value.atoms) else [])),
                                     given.positional[1].tool)
        self.unresolved("DYNAMIC_ATTRIBUTE", act, node, "getattr with a computed name")
        holders = {atom.module if isinstance(atom, Mod) else atom.cls for atom in owner.atoms if isinstance(atom, (Mod, Obj, Cls))}
        note = f"getattr with a computed name{' on ' + ', '.join(sorted(holder.name for holder in holders)) if holders else ''}"
        self.computed_on.setdefault(note, set()).update(holders or self.as_value(None))
        return self.pool.with_weak(self.pool.join(self.pool.of(self.pool.atom(Unknown, "computed", note)), *fallback), given.positional[1].labels)

    def l_setattr(self, given, act, node):
        if len(given.positional) == 3:
            self.escape(given.positional[2], act)
        return self.pool.none

    def l_type(self, given, act, node):
        if len(given.positional) != 1:
            return None
        classes = [self.pool.atom(Cls, atom.cls, None) for atom in given.positional[0].atoms if isinstance(atom, Obj)]
        return self.pool.of(*classes[:1]) if classes else self.pool.of(self.pool.atom(Lib, "data", None))

    def l_globals(self, given, act, node):
        module = act.module
        names = [name for name in module.touched if name in module.functions or name in module.classes]
        return self.pool.map([(name, self.module_value(module, name), True) for name in sorted(names)], self.pool.of(self.pool.atom(Unknown, "computed", "globals() with a computed name")))

    def l_enumerate(self, given, act, node):
        items, element = self.iterate(given.positional[0]) if given.positional else (None, self.pool.nothing)
        if items is not None and "start" not in given.keywords and len(given.positional) == 1:
            return self.pool.seq("list", [self.pool.seq("tuple", (self.pool.const(position), item)) for position, item in enumerate(items)])
        return self.pool.seq("list", (), self.pool.seq("tuple", (self.pool.nothing, element)))

    def l_zip(self, given, act, node):
        columns = [self.iterate(value) for value in given.positional]
        if columns and all(items is not None for items, _ in columns):
            return self.pool.seq("list", [self.pool.seq("tuple", row) for row in zip(*[items for items, _ in columns])])
        return self.pool.seq("list", (), self.pool.seq("tuple", [element for _, element in columns]))

    def l_range(self, given, act, node):
        found = [constants(value) for value in given.positional]
        if found and all(len(item) == 1 and type(item[0]) is int for item in found) and len(range(*(item[0] for item in found))) <= self.unroll:
            return self.pool.seq("list", [self.pool.const(number) for number in range(*(item[0] for item in found))])
        return self.pool.seq("list", (), self.pool.carrying((), *given.positional, checks=[self.pool.check("type:int")]))

    def l_next(self, given, act, node):
        if not given.positional:
            return None
        items, element = self.iterate(given.positional[0])
        found = items[0] if items else element
        return found if len(given.positional) == 1 or items else self.pool.join(found, given.positional[1])

    def l_len(self, given, act, node):
        items = self.iterate(given.positional[0])[0] if given.positional else None
        texts = constants(given.positional[0]) if given.positional else []
        return self.pool.const(len(items)) if items is not None else self.pool.const(len(texts[0])) if len(texts) == 1 and isinstance(texts[0], (str, bytes)) else None

    def l_bool(self, given, act, node):
        outcome = self.truth(given.positional[0]) if given.positional else None
        return self.pool.const(outcome, given.positional[0].tool) if outcome is not None else self.pool.carrying((), *given.all(), weak=True)

    def _any(self, given, act, node):
        return self.pool.carrying((), *given.all(), weak=True)

    l_any = l_all = _any

    # ------------------------------------------------------------ what the MCP library does with functions

    def register(self, owner: Value, name: str, given: Given, act, node) -> Value | None:
        """server.tool(...), server.add_tool(...), server.call_tool(), server.list_tools()"""
        functions = [value for value in given.all() if any(isinstance(atom, (Func, Obj)) for atom in value.atoms)]
        if name in ("add_tool", "register_tool", "add_tools"):
            if self.registrar is None:
                return self.pool.nothing
            return self.registrar.add(given, act, node)
        if name in ("call_tool", "list_tools") and (given.positional or given.keywords) and not functions:
            return None                                         # a client calling a server
        if functions and given.positional and functions[0] is given.positional[0]:
            return self.hooked(self.pool.atom(Hook, name, _frozen(self.given([], given.keywords))), self.given([given.positional[0]]), act, node)
        return self.pool.of(self.pool.atom(Hook, name, _frozen(given)))

    def hooked(self, atom: Hook, given: Given, act, node) -> Value:
        """`mcp.tool(...)(function)`"""
        value = given.positional[0] if given.positional else self.pool.nothing
        if atom.kind == "wraps":                                # functools.wraps(inner)(wrapper)
            inner = single(atom.data.positional[0], Func)
            return self.pool.join(*[self.pool.of(self.pool.atom(Func, part.function, part.receiver, part.frame, inner)) if isinstance(part, Func) and inner is not None else self.pool.of(part)
                                    for part in value.atoms]) if value.atoms else value
        if not any(isinstance(part, (Func, Obj)) for part in value.atoms):
            return self.pool.of(self.pool.atom(Hook, atom.kind, _frozen(given)))      # @mcp.tool without a call, or mcp.tool("name")
        if self.registrar is not None:
            self.registrar.decorated(atom, value, act, node)
        return value

    def register_constructor(self, name: str, given: Given, act, node) -> Value | None:
        """Tool(name=..., ...), Tool.from_function(...), Server(on_call_tool=...), FastMCP(tools=[...])"""
        last = name.rpartition(".")[2]
        if last in _TOOL_CLASSES or last == "from_function":
            fields = {**dict(zip(("name", "description", "inputSchema"), given.positional)), **given.keywords} if last != "from_function" else dict(given.keywords)
            if last == "from_function" and given.positional:
                fields.setdefault("fn", given.positional[0])
            value = self.pool.of(self.pool.atom(Lib, "mcp.Tool", self.pool.map([(key, item, True) for key, item in sorted(fields.items())], None, given.spread)))
            if self.registrar is not None:
                self.registrar.defined(fields, value, act, node)
            return value
        if self.registrar is not None:
            self.registrar.server(given, act, node)
        return None


def _frozen(given: Given) -> "Given":
    """Arguments kept with a decorator until the function arrives."""
    return FrozenGiven(tuple(given.positional), tuple(sorted(given.keywords.items())))


class FrozenGiven(NamedTuple):
    positional: tuple
    pairs: tuple

    @property
    def keywords(self) -> dict[str, Value]:
        return dict(self.pairs)
