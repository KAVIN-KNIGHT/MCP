"""Every call in the code a tool reaches, one entry per place, each written as a Python expression.

This is the safety net below the rules: a difference that no rule knows about still shows here. What the code fixes is
written as its value; everything else is `_`, with the tool arguments that flow in: `_['path']`. Local functions go
by their key in `reachable`, libraries by the name used in `paths`, methods of unknown objects as `_.name`. Nothing is
left out as harmless, so the comparison can decide that in one place.
"""
import ast
import re
from typing import NamedTuple

from plumbline.static.digest import REGISTERS, _VERSION, _VERSION_NAME, short_hash
from plumbline.static.library import sounds_secret
from plumbline.static.source import Class, Function, Module, last_name, own_nodes
from plumbline.static.values import Args, Cls, Const, Ext, Func, Lib, Literal, Map, Pool, Seq, Text, Value

MOST = 6_000                    # more places than this are not listed at all
_TOKEN = re.compile(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_\-+=.]{20,}")
_RELEASE = re.compile(r"(^|[/#\s]v?|\bv)\d+\.\d+\.\d+(?![\d.])")
_NAME = re.compile(r"[^\W\d]\w*(\.[^\W\d]\w*)*")


class Call(NamedTuple):
    """One call with the values it was given, joined over every way the code is reached."""
    name: str
    receiver: Value | None
    positional: tuple
    keywords: tuple
    star: Value | None
    spread: Value | None
    awaited: bool
    nodes: tuple = ()

    def joined(self, other: "Call", pool: Pool) -> "Call":
        if self == other:
            return self

        def both(one, two):
            return one if two is None or one is two else two if one is None else pool.join(one, two)
        names, others = dict(self.keywords), dict(other.keywords)
        longer = self.positional if len(self.positional) >= len(other.positional) else other.positional
        return Call(self.name, both(self.receiver, other.receiver), tuple(both(one, two) for one, two in zip(self.positional, other.positional)) + longer[min(len(self.positional), len(other.positional)):],
                    tuple((key, both(names.get(key), others.get(key))) for key in dict.fromkeys([*names, *others])), both(self.star, other.star), both(self.spread, other.spread),
                    self.awaited, self.nodes or other.nodes)


def key_name(key: str) -> str:
    """A key as a dotted name. Characters that no name can have (a folder called my-server) become `_`."""
    if _NAME.fullmatch(key):
        return key
    key = ".".join(filter(None, key.split(".")))
    return ".".join(re.sub(r"\W", "_", part) if not part[:1].isdigit() else "_" + re.sub(r"\W", "_", part) for part in key.split(".")) if "<" not in key else "_"


def literal(value, name: str = "") -> str:
    """A fixed value as Python writes it, without giving away what may be a secret."""
    if isinstance(value, (str, bytes)):
        if isinstance(value, str) and "://" not in value:       # `my-server/1.2.3` in a user agent changes with every release
            value = _RELEASE.sub(r"\1<version>", value)
        text = value if isinstance(value, str) else value.decode("latin-1")
        if _VERSION_NAME.search(name) and _VERSION.fullmatch(text):
            return "'<version>'"
        if _TOKEN.fullmatch(text) or (sounds_secret(name) and len(text) > 6):
            return f"'<secret:{short_hash(text)}>'"
        if len(text) > 2_000:
            return f"'<text:{short_hash(text)}>'"
    return repr(value) if value is not ... else "..."


def parameters(names, target: Function | Class) -> list[str]:
    """Names of the arguments a local function or class takes by position."""
    if isinstance(target, Class):
        constructor = names.method(target, "__init__")
        if constructor is None:
            return list(dict.fromkeys(name for cls in reversed(names.ancestry(target)[0]) for name in cls.annotations))
        target = constructor
    ordered = [arg.arg for arg in [*target.node.args.posonlyargs, *target.node.args.args]]
    return ordered[1:] if target.owner is not None and not target.decorated_with("staticmethod") else ordered


class Listing:
    """Writes calls. Values are shared objects, so the text of each is made once."""

    def __init__(self, flow, names, origins):
        self.flow, self.names, self.origins = flow, names, origins
        self._shown: dict[tuple[int, str], str] = {}
        self._tables: dict[tuple[Module, str], bool] = {}

    # ------------------------------------------------------------ values

    def value(self, value: Value, name: str = "") -> str:
        key = value.uid, name if sounds_secret(name) or _VERSION_NAME.search(name) else ""
        if key not in self._shown:
            self._shown[key] = "_"                              # a value that contains itself
            self._shown[key] = self._value(value, name)
        return self._shown[key]

    @staticmethod
    def open(value: Value) -> str:
        """`_`, or `_['path']` when the tool argument `path` flows in."""
        labels = sorted({label for label, _, _ in value.deep})
        return f"_[{', '.join(map(repr, labels))}]" if labels else "_"

    def _value(self, value: Value, name: str) -> str:
        atoms = value.atoms
        if len(atoms) != 1:
            return self.open(value)
        atom = atoms[0]
        if isinstance(atom, Const) and not value.taint:
            return literal(atom.value, name)
        if isinstance(atom, Text):
            return " + ".join(literal(part, name) if isinstance(part, str) else self.value(part) for part in atom.parts)
        if isinstance(atom, Seq) and len(atom.items) <= 200:
            items = [self.value(item) for item in atom.items] + ([f"*{self._group(atom.more)}"] if atom.more is not None else [])
            if atom.kind == "tuple":
                return f"({', '.join(items)}{',' if len(items) == 1 else ''})"
            return f"[{', '.join(items)}]" if atom.kind == "list" or not items else "{" + ", ".join(sorted(items)) + "}"
        if isinstance(atom, Map) and len(atom.entries) <= 200:
            entries = [f"{literal(key)}: {self.value(item, str(key))}" for key, item, _ in sorted(atom.entries, key=lambda entry: (type(entry[0]).__name__, str(entry[0])))]
            return "{" + ", ".join(entries + [f"**{self._group(part)}" for part in (atom.more, atom.spread) if part is not None]) + "}"
        if isinstance(atom, Literal):
            text = self._written(atom.node, None, atom.module)
            return text if len(text) <= 2_000 else f"'<table:{short_hash(text)}>'"
        if isinstance(atom, Lib) and atom.text is not None:
            return self.value(atom.text)
        if isinstance(atom, Ext) and _NAME.fullmatch(atom.name):
            return atom.name
        if isinstance(atom, Func):
            return key_name(atom.function.key)
        if isinstance(atom, Cls):
            return key_name(atom.cls.key)
        return "_['arguments']" if isinstance(atom, Args) else self.open(value)

    def _group(self, value: Value) -> str:
        text = self.value(value)
        return f"({text})" if " + " in text else text

    # ------------------------------------------------------------ calls

    def text(self, call: Call) -> str:
        if call.name == "[:]":
            low, high, step = ("" if (text := self.value(part)) == "None" else text for part in call.positional)
            return f"{self.open(call.receiver)}[{low}:{high}{':' + step if step else ''}]"
        parts = []
        for position, item in enumerate(call.positional):
            node = call.nodes[position] if position < len(call.nodes) else None
            parts.append(self._argument(item, node))
        parts += [f"*{self._group(call.star)}"] if call.star is not None else []
        parts += [f"{key}={self.value(item, key)}" for key, item in sorted(call.keywords, key=lambda pair: pair[0]) if key.isidentifier()]
        parts += [f"**{self._group(call.spread)}"] if call.spread is not None else []
        name = call.name
        if name.startswith("?.") or not name or name == "?":
            owner = self.value(call.receiver) if call.receiver is not None else "_"
            name = f"{owner if not re.search(' [+] |^[0-9]', owner) else f'({owner})'}.{name[2:]}" if name[2:].isidentifier() else owner
        elif not _NAME.fullmatch(name):
            name = key_name(name)
        return f"{'await ' if call.awaited else ''}{name}({', '.join(parts)})"

    def _argument(self, value: Value, node: ast.AST | None) -> str:
        """`_.unlink` for a method that is handed over; otherwise the value."""
        if isinstance(node, (ast.List, ast.Tuple)) and any(isinstance(item, ast.Starred) for item in node.elts) and len(value.atoms) == 1 and isinstance(value.atoms[0], Seq) and value.atoms[0].more is not None:
            rest = self.open(value)                             # ["aws", *args, "--flag"] keeps what stands behind the unknown part
            items = [literal(item.value) if isinstance(item, ast.Constant) else f"*{rest}" if isinstance(item, ast.Starred) else rest for item in node.elts]
            return f"[{', '.join(items)}]" if isinstance(node, ast.List) else f"({', '.join(items)},)"
        if isinstance(node, ast.Attribute) and any(isinstance(atom, Lib) and atom.type.endswith("." + node.attr) for atom in value.atoms):
            return f"{self.open(value)}.{node.attr}"
        return self.value(value)

    # ------------------------------------------------------------ calls outside the followed code

    def written(self, node: ast.expr, function: Function | None, module: Module) -> str:
        """A decorator, or a constructor in another function, from its text alone: names of constants give their values."""
        target = node.func if isinstance(node, ast.Call) else node
        ref = self.names.dotted(target, function, module)
        name = key_name(ref.target.key) if ref.kind in ("function", "class") else ref.name if ref.kind in ("library", "builtin") else f"_.{target.attr}" if isinstance(target, ast.Attribute) else "_"
        if not isinstance(node, ast.Call):
            return f"{name}(_)"
        places = parameters(self.names, ref.target) if ref.kind in ("function", "class") and not any(isinstance(item, ast.Starred) for item in node.args) else []
        parts = [self._written(item, function, module) for item in node.args[len(places):]]
        named = sorted([ast.keyword(name, item) for name, item in zip(places, node.args)] + [item for item in node.keywords if item.arg], key=lambda item: item.arg)
        parts += [f"{item.arg}={self._written(item.value, function, module, item.arg)}" for item in named] + ["**_" for item in node.keywords if not item.arg]
        return f"{name}({', '.join(parts)})"

    def _written(self, node: ast.expr, function: Function | None, module: Module, name: str = "") -> str:
        if isinstance(node, ast.Starred):
            return "*_"
        if isinstance(node, ast.Constant):
            return literal(node.value, name)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and node.elts:
            items = [self._written(item, function, module) for item in node.elts]
            return f"[{', '.join(items)}]" if isinstance(node, ast.List) else f"({', '.join(items)},)" if isinstance(node, ast.Tuple) else "{" + ", ".join(sorted(items)) + "}"
        if isinstance(node, ast.Dict):
            entries = [f"{self._written(key, function, module)}: {self._written(item, function, module, str(getattr(key, 'value', '')))}" if key is not None else "**_" for key, item in zip(node.keys, node.values)]
            return "{" + ", ".join(sorted(entries) if None not in node.keys else entries) + "}"
        if isinstance(node, ast.Call):
            return self.written(node, function, module)
        if isinstance(node, (ast.Name, ast.Attribute)):
            ref = self.names.dotted(node, function, module)
            if ref.kind == "constant":
                return self.value(self.flow.module_value(ref.target, ref.name), name)
            return key_name(ref.target.key) if ref.kind in ("function", "class") else ref.name if ref.kind == "library" else "_"
        return "_"

    def everything(self, summaries: list, functions: dict[Function, dict]) -> list[str] | None:
        """All calls of one tool. None when they cannot all be shown."""
        pool, sites = self.flow.pool, {}
        for summary in summaries:
            for (number, name), call in summary.calls.items():
                key = id(summary.function), number, name
                sites[key] = sites[key].joined(call, pool) if key in sites else call
                if len(sites) > MOST:
                    return None
        texts = [self.text(call) for call in sites.values() if not self.describes(call.name)]
        done: set = set()
        for function in functions:
            for decorator in function.decorators:
                if last_name(decorator) not in REGISTERS and not last_name(decorator).endswith("tool"):
                    texts.append(self.written(decorator, function.outer, function.module))
            self._around(function, functions, texts, done)
            self._attributes(function, texts, done)
            self._overrides(function, functions, texts)
        return sorted(texts) if len(texts) <= MOST else None

    @staticmethod
    def describes(name: str) -> bool:
        """The server object and tool definitions belong to the whole server. They are compared with its start-up code and
        with the definitions of the tools."""
        last = name.rpartition(".")[2]
        return last.endswith(("MCP", "Server")) or last in ("Tool", "ToolAnnotations", "FunctionTool", "StructuredTool", "from_function")

    def _builds_definitions(self, module: Module, name: str) -> bool:
        """Is this constant the server object, or a table of tool definitions, also when small functions make the entries?"""
        key = module, name
        if key not in self._tables:
            self._tables[key] = False
            waiting, seen = [(value, None, module) for value in module.values(name)], set()
            while waiting and not self._tables[key]:
                root, inside, home = waiting.pop()
                for node in own_nodes(root):
                    if isinstance(node, ast.Dict) and {item.value for item in node.keys if isinstance(item, ast.Constant)} & {"inputSchema", "input_schema"}:
                        self._tables[key] = True
                    elif isinstance(node, ast.Call):
                        ref = self.names.dotted(node.func, inside, home)
                        if self.describes(ref.target.key if ref.kind in ("function", "class") else ref.name):
                            self._tables[key] = True
                        elif ref.kind == "function" and ref.target not in seen and len(seen) < 20:
                            seen.add(ref.target)
                            waiting.append((ref.target.node, ref.target, ref.target.module))
        return self._tables[key]

    def _around(self, function: Function, functions: dict, texts: list[str], done: set) -> None:
        """Where the objects this function uses are made: constants of modules, and the constructor of its own class."""
        waiting = [(node, function, function.module) for node in own_nodes(function.node)]
        while waiting:
            node, inside, module = waiting.pop()
            if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
                continue
            ref = self.names.dotted(node, inside, module)
            if ref.kind != "constant" or (ref.target, ref.name) in done:
                continue
            done.add((ref.target, ref.name))
            if self._builds_definitions(ref.target, ref.name):
                continue
            for value in ref.target.values(ref.name):
                inner = list(own_nodes(value))
                texts += [self.written(item, None, ref.target) for item in inner if isinstance(item, ast.Call)]
                waiting += [(item, None, ref.target) for item in inner]
        owner = self.origins.digests.owner(function)
        if owner is None or owner in done:
            return
        done.add(owner)
        self._constructor(owner, functions, texts)

    def _registers(self, node: ast.Call, owner: Class, constructor: Function) -> bool:
        """`add("read", "Reads a note", schema, self.read)`: a function of the class is entered under a name."""
        if self.names.dotted(node.func, constructor, constructor.module).kind not in ("local", "unknown") or not any(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.args):
            return False
        return any(isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id == constructor.parameters[0].arg and self.names.method(owner, item.attr) is not None
                   for item in [*node.args, *(keyword.value for keyword in node.keywords)]) if constructor.parameters else False

    def _attributes(self, function: Function, texts: list[str], done: set) -> None:
        """What other code gives the attributes this function reads: class values, defaults of fields, assignments, setattr."""
        for node in own_nodes(function.node):
            if not isinstance(node, ast.Attribute) or not isinstance(node.ctx, ast.Load):
                continue
            owner = self.origins.owner(node.value, function, function.module)
            if owner is None:                                   # an object of a class that is not named: the few classes that have this attribute
                known = [cls for cls in self.origins.holders(node.attr) if node.attr in cls.values]
                if known and len(known) <= 3 and (None, node.attr) not in done:
                    done.add((None, node.attr))
                    texts += [f"setattr(_, {node.attr!r}, {self._written(value, None, cls.module, node.attr)})" for cls in known for value in cls.values[node.attr]]
            if not isinstance(owner, Class) or (owner, node.attr) in done:
                continue
            done.add((owner, node.attr))
            family = self.origins.family(owner)
            for cls in sorted(family, key=lambda item: item.key):
                texts += [f"setattr(_, {node.attr!r}, {self._written(value, None, cls.module, node.attr)})" for value in cls.values.get(node.attr, ())]
            for scope, store, holder in self.origins.index.stores.get(node.attr, ()):
                if holder is not None and holder not in family:
                    continue
                inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
                if isinstance(store, ast.Call) and last_name(store) == "setattr" and len(store.args) > 2:
                    texts.append(f"setattr(_, {node.attr!r}, {self._written(store.args[2], inside, module, node.attr)})")
                elif isinstance(store, ast.Attribute):
                    place = self.origins.body(scope).where.get(id(store))
                    value = getattr(place.node, "value", None) if place is not None and isinstance(place.node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) else None
                    texts.append(f"setattr(_, {node.attr!r}, {self._written(value, inside, module, node.attr) if value is not None else '_'})")

    def _overrides(self, function: Function, functions: dict, texts: list[str]) -> None:
        """The same method in subclasses: the object may be one of them."""
        if function.owner is None or function.name.startswith("__"):
            return
        for cls in self.names.program.classes.values():
            if cls is not function.owner and function.name in cls.methods and function.owner in self.names.ancestry(cls)[0]:
                for method in cls.methods[function.name]:
                    if method not in functions:
                        texts.append(f"{key_name(method.key)}(_)")
                        texts += [self.written(node, method, method.module) for node in own_nodes(method.node) if isinstance(node, ast.Call)]

    def _constructor(self, owner: Class, functions: dict, texts: list[str]) -> None:
        try:
            if any(name.rpartition(".")[2].endswith(("Error", "Exception", "Exit")) for name in self.names.ancestry(owner)[1]):
                return
            for scope, call in self.origins.made_from(owner):
                inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
                if inside not in functions and inside is not None and inside not in self.origins.used_by_tools:       # made for another tool
                    texts.append(self.written(call, inside, module))
        except Exception:                                       # made in a way that cannot be listed; its class is still compared
            pass
        constructor = self.names.method(owner, "__init__")
        if constructor is not None and constructor not in functions:
            made = [self.written(node, constructor, constructor.module) for node in own_nodes(constructor.node) if isinstance(node, ast.Call) and not self._registers(node, owner, constructor)]
            defines = any(isinstance(node, ast.Constant) and node.value in ("inputSchema", "input_schema") for node in ast.walk(constructor.node))
            texts += [text for text in made if not (defines and text.startswith("_("))]       # add("read", "Reads a note", ...)
