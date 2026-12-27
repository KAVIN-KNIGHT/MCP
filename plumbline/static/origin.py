"""One digest for all code that decides a target which is not written out in the source.

"The address comes from the configuration" looks the same in two versions even when the code that builds the address
changed. The digest made here covers that code: the target expression, what the callers pass in up to the tool, the
statements that set the variables, attributes and constants it reads, the conditions around those statements, and
every local function called on the way with all it uses. Equal digests mean that the same unknown target is meant.

The rule for doubt is simple: whatever cannot be covered makes the digest empty (`Uncovered`), and an empty digest is
never equal to anything. Names that cannot be tied to one definition count as every definition of that name.
"""
import ast
from collections import deque
from functools import cached_property
from typing import Iterable, NamedTuple

from plumbline.static.digest import REGISTERS, Digests, Exact, is_log, numbered, short_hash, token
from plumbline.static.library import BUILTINS, HTTP_CLIENTS, PASS_THROUGH, PURE_METHODS, READ_METHODS, RUNS_BY_METHOD, RUNS_WITH_REST, WRITE_METHODS, is_harmless, operations
from plumbline.static.names import Names, Ref, bound_as
from plumbline.static.source import FUNCTIONS, MUTATORS, Class, Function, Module, last_name, own_nodes, root_name

# Whose arguments count for a function: those of the calls this tool makes, those of every call in the program, or none
# because the call that led here is covered itself.
HERE, ANYWHERE, INSIDE = "here", "anywhere", "inside"
MAX_ITEMS = 4_000
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_TRY = (ast.Try, getattr(ast, "TryStar", ast.Try))
_UNREADABLE = frozenset("eval exec globals locals vars __import__ importlib.import_module __dict__".split())
_WHOLE_OBJECT = frozenset("model_dump model_dump_json dict json _asdict".split())       # methods that give all fields of an object
_REBUILDERS = ("replace", "_replace", "evolve", "model_copy", "copy")
_PARSERS = ("model_validate", "model_validate_json", "parse_obj", "parse_raw", "model_construct", "construct", "from_orm")
_MAKERS = ("cls", "__class__", "__init__", *_PARSERS)
_CLASS_SETTINGS = ("model_config", "Config", "Meta")
_VALIDATORS = ("field_validator", "validator", "model_validator", "root_validator", "computed_field")
_TYPE_TESTS = ("isinstance", "issubclass", "cast", "Depends", "Field", "field", "TypeVar", "NewType", "Provide")
_READS_ALL = ("dict", "str", "repr", "format", "list", "tuple", "iter", "dumps", "urlencode", "asdict", "astuple")
_CONSTRUCTORS = ("__init__", "__new__", "__post_init__", "model_post_init")
_SAME_OBJECT = frozenset((*PASS_THROUGH, "next", "getattr", "min", "max", "dict", "list", "tuple", "sorted", "zip", "enumerate", "map", "filter", "super", "vars", "type"))
# Methods that leave the object they are called on as it is.
_QUIET = (PURE_METHODS | READ_METHODS | WRITE_METHODS | frozenset(
    "request stream execute fetchall fetchone cursor commit read write readline readlines exists is_file is_dir resolve joinpath glob rglob iterdir open read_text read_bytes write_text write_bytes mkdir "
    "expanduser absolute relative_to stat run wait communicate sleep search match send tool resource prompt".split())) - MUTATORS
# What an HTTP call sends does not decide where it goes; what is written does not decide the file.
_CONTENT = frozenset("json data headers timeout content files cookies auth verify encoding errors check capture_output text newline".split())
_WRITERS = ("write_text", "write_bytes")


class Uncovered(Exception):
    """Some code that may decide the target is out of reach."""


class Place:
    """One statement, or the head of an `if`, a loop or a `with`."""
    __slots__ = ("order", "node", "parts", "around", "binds", "changes", "text", "needs")

    def __init__(self, order: int, node: ast.AST, parts: list, around: tuple):
        self.order, self.node, self.parts, self.around = order, node, parts, around
        self.binds: set[str] = set()
        self.changes: set[str] = set()
        self.text: str | None = None
        self.needs: tuple | None = None


class Item(NamedTuple):
    """Something the digest has to cover."""
    kind: str
    subject: object
    name: object = None
    mode: str = ANYWHERE
    around: tuple = ()              # blocks that surround the use as well: when they do not run, neither does the use
    nodes: tuple = ()


class Body:
    """The statements of a function or module in order, and which names each of them sets or changes."""

    def __init__(self, origins: "Origins", scope: Function | Module, decided: dict[int, bool]):
        self.origins, self.scope, self.decided = origins, scope, decided
        self.function = scope if isinstance(scope, Function) else None
        self.module = scope.module if self.function else scope
        self.places: list[Place] = []
        self.where: dict[int, Place] = {}
        self.heads: dict[int, Place] = {}
        self.setting: dict[str, list[Place]] = {}
        self.wrapped: dict[int, ast.expr] = {}                  # nodes in a comprehension or lambda -> the outermost one
        self._inside: dict[int, list[Place]] = {}
        self._add(origins.digests.pruned(scope, decided) if self.function else scope.tree.body, ())
        for place in self.places:
            self._note(place)

    def _add(self, statements: list[ast.stmt], around: tuple) -> None:
        for node in statements:
            if isinstance(node, (ast.If, ast.While)):
                parts = [node.test]
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                parts = [node.target, node.iter]
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                parts = [part for item in node.items for part in (item.context_expr, item.optional_vars) if part is not None]
            elif isinstance(node, _TRY):
                parts = []
            elif isinstance(node, FUNCTIONS):
                parts = [*node.decorator_list, *node.args.defaults, *(item for item in node.args.kw_defaults if item is not None)]
            elif isinstance(node, ast.ClassDef):
                parts = []
                for child in own_nodes(node):
                    if isinstance(child, FUNCTIONS):
                        parts += [*child.decorator_list, *child.args.defaults]
                    elif isinstance(child, ast.stmt) and child is not node:
                        parts.append(child)
            else:
                parts = [node]
            self._place(node, parts, around)
            if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
                continue
            for field in ("body", "orelse", "finalbody"):
                self._add(getattr(node, field, None) or [], (*around, (node, field)))
            for number, handler in enumerate(getattr(node, "handlers", ())):
                inside = (*around, (node, f"handler{number}"))
                self._place(handler, [handler.type] if handler.type is not None else [], inside)
                self._add(handler.body, inside)

    def _place(self, node: ast.AST, parts: list, around: tuple) -> None:
        place = Place(len(self.places), node, parts, around)
        self.places.append(place)
        self.heads[id(node)] = place
        for part in parts:
            for child in ast.walk(part):
                self.where[id(child)] = place
                if isinstance(child, (*_COMPREHENSIONS, ast.Lambda)) and id(child) not in self.wrapped:
                    self.wrapped.update((id(inner), child) for inner in ast.walk(child))
        if isinstance(node, ast.ClassDef):
            place.parts = []
        for outer, _ in around:
            self._inside.setdefault(id(outer), []).append(place)

    def _note(self, place: Place) -> None:
        node = place.node
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            place.binds.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            place.binds.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            place.binds.update(bound_as(node, alias) for alias in node.names if alias.name != "*")
        for part in place.parts:
            hidden = {child.id for item in ast.walk(part) if isinstance(item, _COMPREHENSIONS) for generator in item.generators for child in ast.walk(generator.target) if isinstance(child, ast.Name)}
            place.binds.update(child.id for child in ast.walk(part) if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)) and child.id not in hidden)
            place.changes.update(self.origins.changed_names(part, self))
        for name in place.binds | place.changes:
            self.setting.setdefault(name, []).append(place)

    def inside(self, node: ast.AST) -> list[Place]:
        """The head of a block and everything in it."""
        return [self.heads[id(node)], *self._inside.get(id(node), ())]

    def place_of(self, node: ast.AST) -> Place:
        place = self.where.get(id(node)) or self.heads.get(id(node))
        if place is None:
            raise Uncovered(f"a call outside the code that was read of {_name_of(self.scope)}: {ast.unparse(node)[:60]}")
        return place


class _Index:
    """Where the program calls, passes on, assigns and changes things, by name."""

    def __init__(self, origins: "Origins"):
        self.calls: dict[str, list[tuple]] = {}             # name -> (scope, call)
        self.passed: dict[str, list[tuple]] = {}            # name -> (scope, call it is an argument of, node)
        self.loose: dict[str, list[tuple]] = {}             # name -> (scope, node) for every other use of a function or class
        self.stores: dict[str, list[tuple]] = {}            # attribute -> (scope, node, class when it is an attribute of self)
        self.changed: dict[str, list[tuple]] = {}           # variable -> (scope, node) that changes it in place
        self.aliases: dict[str, set[str]] = {}
        self.computed: list[tuple] = []                     # setattr with a computed name
        self.lifespans: list[tuple] = []
        self.decorated: dict[str, list[tuple]] = {}         # decorator without arguments -> (scope, the decorated function)
        self.words: dict[object, set[str]] = {}
        program = origins.names.program
        self.known = {function.name for function in program.functions.values()} | {cls.name for cls in program.classes.values()}
        self.modules = [module for module in program.modules.values() if module not in program.aside or module in origins.serving]
        for module in self.modules:
            self._scan(origins, module, module.tree.body, None)
        for function in program.functions.values():
            if function.module not in program.aside or function.module in origins.serving:
                self._scan(origins, function, function.body, origins.digests.owner(function))

    def _scan(self, origins: "Origins", scope: Function | Module, statements: list[ast.stmt], owner: Class | None) -> None:
        words = self.words.setdefault(scope, set())
        receiver = None
        if isinstance(scope, Function):
            method = scope
            while method.owner is None and method.outer is not None:
                method = method.outer
            receiver = method.parameters[0].arg if method.owner is not None and method.parameters else None
        used: set[int] = set()
        stack: list[ast.AST] = list(reversed(statements))
        while stack:
            node = stack.pop()
            if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
                for decorator in node.decorator_list:
                    stack.append(decorator)
                    if not isinstance(decorator, ast.Call) and isinstance(node, FUNCTIONS):
                        used.add(id(decorator))
                        self.decorated.setdefault(last_name(decorator), []).append((scope, node))
                if isinstance(node, ast.ClassDef):
                    words.update(last_name(base) for base in node.bases)
                    stack.extend(node.body)
                else:
                    stack.extend([*node.args.defaults, *(item for item in node.args.kw_defaults if item is not None)])
                continue
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.asname and alias.asname != alias.name:
                        self.aliases.setdefault(alias.name, set()).add(alias.asname)
            if isinstance(node, getattr(ast, "TypeAlias", ())):
                continue
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):       # A | B between classes is a type
                used.update(id(item) for item in (node.left, node.right) if self._is_class(origins, item, scope))
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in self.known and all(isinstance(target, ast.Name) for target in node.targets):
                used.add(id(node.value))                        # another name for the same thing
                self.aliases.setdefault(node.value.id, set()).update(target.id for target in node.targets if target.id != node.value.id)
            if isinstance(node, ast.Call):
                self._call(scope, node, used, owner, receiver)
            elif isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                self._change(scope, node, owner, receiver, node)
            elif isinstance(node, ast.Expr):
                call = node.value.value if isinstance(node.value, ast.Await) else node.value
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr not in _QUIET and not is_log(node):
                    self._change(scope, call.func.value, owner, receiver, call)
            elif isinstance(node, ast.Compare):
                used.update(id(item) for item in (node.left, *node.comparators))
            elif isinstance(node, ast.ExceptHandler) and node.type is not None:
                used.update(id(item) for item in ast.walk(node.type))
            elif isinstance(node, ast.Subscript):
                used.update(id(item) for item in ast.walk(node.slice) if isinstance(item, (ast.Name, ast.Attribute)))
            if isinstance(node, ast.Name):
                words.add(node.id)
            elif isinstance(node, ast.Attribute):
                words.add(node.attr)
                used.add(id(node.value))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
                words.add(node.value)
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and id(node) not in used and last_name(node) in self.known:
                self.loose.setdefault(last_name(node), []).append((scope, node))
            stack.extend(child for child in reversed(list(ast.iter_child_nodes(node))) if child is not getattr(node, "annotation", None))

    @staticmethod
    def _is_class(origins: "Origins", node: ast.AST, scope) -> bool:
        return isinstance(node, (ast.Name, ast.Attribute)) and isinstance(origins._class_named(node, scope), Class)

    def _call(self, scope, node: ast.Call, used: set[int], owner, receiver) -> None:
        used.add(id(node.func))
        name = last_name(node.func)
        if name == "cast" and node.args:
            used.update(id(item) for item in ast.walk(node.args[0]))
        self.calls.setdefault(name, []).append((scope, node))
        for item in [*node.args, *(keyword.value for keyword in node.keywords)]:
            item = item.value if isinstance(item, ast.Starred) else item
            if isinstance(item, (ast.Name, ast.Attribute)):
                used.add(id(item))
                self.passed.setdefault(last_name(item), []).append((scope, node, item))
        for keyword in node.keywords:
            if keyword.arg == "lifespan":
                self.lifespans.append((scope, keyword.value))
        if name in ("setattr", "__setattr__") and len(node.args) >= 2:
            key = node.args[-2]
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                self.stores.setdefault(key.value, []).append((scope, node, None))
            else:
                self.computed.append((scope, node))
        if isinstance(node.func, ast.Attribute):
            if name in MUTATORS:
                self._change(scope, node.func.value, owner, receiver, node)
            if name == "update" and (isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "__dict__" or last_name(node.func.value) == "vars"):
                self.computed.append((scope, node))

    def _change(self, scope, target: ast.AST, owner, receiver, node: ast.AST) -> None:
        """`a.b.c[k] = v` or `a.b.c.append(v)` changes c, b and a."""
        while isinstance(target, (ast.Attribute, ast.Subscript, ast.Call)):
            if isinstance(target, ast.Attribute):
                own = owner if isinstance(target.value, ast.Name) and target.value.id == receiver else None
                self.stores.setdefault(target.attr, []).append((scope, node, own))
            target = target.func if isinstance(target, ast.Call) else target.value
        if isinstance(target, ast.Name) and target.id != receiver:
            self.changed.setdefault(target.id, []).append((scope, node))


class Origins:
    def __init__(self, names: Names, digests: Digests):
        self.names, self.digests = names, digests
        self.serving: set[Module] = set()                       # modules the tools live in and import, even in a folder such as examples/
        self.handlers: set[Function] = set()                    # functions the server calls for its tools
        self.observed: dict[Function, dict[tuple, tuple]] = {}  # calls met while the tools were followed
        self.used_by_tools: set[Function] = set()               # functions that some tool reaches
        self.complete = False                                   # every tool was followed to the end, so no call is missing there
        self.reason = ""                                        # why the last digest is empty, for tests and tuning
        self._bodies: dict[tuple, Body] = {}
        self._expanded: dict[Item, tuple] = {}
        self._index: _Index | None = None
        self._families: dict[Class, set[Class]] = {}
        self._parameters: dict[tuple[Function, str], bool] = {}
        self._holders: dict[str, list[Class]] | None = None
        self._live: set[str] | None = None
        self._literals: dict[int, set[str] | None] = {}
        self._behind: dict[tuple, str] = {}

    @property
    def index(self) -> _Index:
        if self._index is None:
            self._index = _Index(self)
        return self._index

    def body(self, scope: Function | Module, decided: dict[int, bool] = {}) -> Body:
        key = (scope, tuple(sorted(decided.items())))
        if key not in self._bodies:
            self._bodies[key] = Body(self, scope, decided)
        return self._bodies[key]

    # ------------------------------------------------------------ in-place changes

    def changed_names(self, part: ast.AST, body: Body) -> set[str]:
        """Variables whose content this code changes without assigning them."""
        found = set()
        discarded = part.value if isinstance(part, ast.Expr) else None
        discarded = discarded.value if isinstance(discarded, ast.Await) else discarded
        for node in ast.walk(part):
            if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                found.add(root_name(node))
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and (node.func.attr in MUTATORS or node.func.attr not in _QUIET) and not (isinstance(part, ast.stmt) and is_log(part)):
                    found.add(root_name(node.func))
                for position, item in enumerate([*node.args, *node.keywords]):
                    value = item.value if isinstance(item, (ast.Starred, ast.keyword)) else item
                    names = [child.id for child in ([value] if isinstance(value, ast.Name) else value.elts if isinstance(value, (ast.List, ast.Tuple)) else ()) if isinstance(child, ast.Name)]
                    if names and self._changes_argument(node, position if not isinstance(item, ast.keyword) else item.arg, body, node is discarded):
                        found.update(names)
        found.discard(None)
        return found

    def _changes_argument(self, call: ast.Call, place: int | str | None, body: Body, discarded: bool) -> bool:
        ref = self.names.dotted(call.func, body.function, body.module)
        if ref.kind == "function":
            return self._changes_parameter(ref.target, place, call)
        if ref.kind in ("library", "builtin"):
            return discarded and not is_harmless(ref.name) and operations(ref.name) is None and ref.name.rpartition(".")[0] not in HTTP_CLIENTS
        if isinstance(call.func, ast.Attribute) and call.func.attr not in _QUIET:
            methods = self.names.program.methods_named.get(call.func.attr, ())
            return any(self._changes_parameter(method, place, call) for method in methods) if methods else discarded and call.func.attr not in ("info", "debug", "warning", "error", "exception")
        return False

    def _changes_parameter(self, function: Function, place: int | str | None, call: ast.Call) -> bool:
        ordered = [*function.node.args.posonlyargs, *function.node.args.args]
        if isinstance(place, int):
            place += function.owner is not None and not function.decorated_with("staticmethod")
            name = ordered[place].arg if place < len(ordered) else None
        else:
            name = place
        if name is None or name not in {arg.arg for arg in function.parameters}:
            return True                                         # through *args or **kwargs
        key = (function, name)
        if key not in self._parameters:
            self._parameters[key] = False
            self._parameters[key] = any(name in entry.changes for entry in self.body(function).places)
        return self._parameters[key]

    # ------------------------------------------------------------ what an expression needs

    def needs(self, node: ast.AST, function: Function | None, module: Module, decided: dict[int, bool], cls: Class | None = None) -> list[Item]:
        """Everything defined elsewhere that a piece of code reads."""
        found: dict[Item, None] = {}
        self._rounds: dict[str, ast.expr] = {}                  # variable of a comprehension -> what it runs over
        self._needs(node, function, module, decided, cls, frozenset(), found)
        return list(found)

    def _needs(self, node, function, module, decided, cls, hidden, found) -> None:
        if id(node) in decided or isinstance(node, ast.Constant):
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in hidden:
                if cls is not None and node.id in cls.values:
                    found[Item("attribute", cls, node.id)] = None
                else:
                    self._refer(self.names.resolve(node.id, function, module), node.id, found)
            return
        if isinstance(node, ast.Attribute):
            ref = self.names.dotted(node, function, module) if root_name(node) not in hidden else Ref("unknown")
            if ref.kind not in ("unknown", "local"):
                self._refer(ref, node.attr, found)
                return
            self._needs(node.value, function, module, decided, cls, hidden, found)
            if ref.name:
                raise Uncovered(f"missing code: {ref.name}")
            if isinstance(node.ctx, ast.Load):
                self._attribute(node.attr, self.owner(node.value, function, module) if root_name(node.value) not in hidden else None, found)
            return
        if isinstance(node, ast.FormattedValue):
            self._whole(node.value, function, module, hidden, found)
        elif isinstance(node, ast.Call):
            name = last_name(node.func)
            if name in ("getattr", "hasattr") and isinstance(node.func, ast.Name) and len(node.args) > 1:
                key, holder = node.args[1], self.owner(node.args[0], function, module) if root_name(node.args[0]) not in hidden else None
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    self._attribute(key.value, holder, found)
                elif holder is not False and not (function is not None and function.name == "__getattr__" and isinstance(key, ast.Name) and key.id in {arg.arg for arg in function.parameters}):
                    known = self.literals(self._rounds.get(key.id) if isinstance(key, ast.Name) and key.id in hidden else key, function, module)
                    if known is None or len(known) > 60:
                        raise Uncovered(f"{name} with a computed name in {function.key if function else module.name}")
                    for text in sorted(known):
                        self._attribute(text, holder, found)
            elif name in _READS_ALL:
                for item in node.args[:1]:
                    if self._whole(item, function, module, hidden, found) is None and name in ("asdict", "astuple"):
                        raise Uncovered(f"{name} of an object that is not known")
            ref = self.names.dotted(node.func, function, module) if root_name(node.func) not in hidden else Ref("unknown")
            if ref.kind == "class" and self.names.plain(ref.target):
                self._refer(ref, name, found)                   # its arguments are covered where an attribute is read
                return
        elif isinstance(node, ast.Lambda):
            spec = node.args
            names = {arg.arg for arg in [*spec.posonlyargs, *spec.args, *spec.kwonlyargs, spec.vararg, spec.kwarg] if arg is not None}
            for default in [*spec.defaults, *(item for item in spec.kw_defaults if item is not None)]:
                self._needs(default, function, module, decided, cls, hidden, found)
            self._needs(node.body, function, module, decided, cls, hidden | names, found)
            return
        elif isinstance(node, _COMPREHENSIONS):
            names = {child.id for generator in node.generators for child in ast.walk(generator.target) if isinstance(child, ast.Name)}
            self._needs(node.generators[0].iter, function, module, decided, cls, hidden, found)
            before = self._rounds
            self._rounds = before | {generator.target.id: generator.iter for generator in node.generators if isinstance(generator.target, ast.Name)}
            for child in ast.iter_child_nodes(node):
                self._needs(child, function, module, decided, cls, hidden | names, found)
            self._rounds = before
            return
        elif isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, *FUNCTIONS, ast.ClassDef)):
            return
        for child in ast.iter_child_nodes(node):
            if child is not getattr(node, "annotation", None):
                self._needs(child, function, module, decided, cls, hidden, found)

    def _whole(self, node: ast.AST, function, module, hidden, found: dict) -> Class | bool | None:
        """An object turned into text or data as a whole shows all its fields."""
        holder = self.owner(node, function, module) if root_name(node) not in hidden else None
        if isinstance(holder, Class):
            found[Item("objects", holder)] = None
        return holder

    def _refer(self, ref: Ref, name: str, found: dict) -> None:
        if ref.kind == "local":
            found[Item("variable", ref.target, name)] = None
        elif ref.kind in ("function", "class"):
            found[Item(ref.kind, ref.target)] = None
        elif ref.kind == "constant":
            found[Item("variable", ref.target, ref.name)] = None
        elif ref.kind in ("library", "builtin"):
            if ref.name in _UNREADABLE:
                raise Uncovered(ref.name)
        elif ref.kind == "unknown" and name not in BUILTINS:
            raise Uncovered(f"missing code: {ref.name or name}")

    def _attribute(self, name: str, owner, found: dict) -> None:
        if name in _UNREADABLE:
            raise Uncovered(name)
        if name == "lifespan_context":
            found[Item("lifespan", None)] = None
        if owner is not False:
            if name in _WHOLE_OBJECT and owner is not None:
                found[Item("objects", owner)] = None
            elif name in _WHOLE_OBJECT and name != "json":      # json() is what every web response has
                raise Uncovered(f"{name} of an object that is not known")
            found[Item("attribute", owner, name)] = None

    def literals(self, node: ast.AST | None, function: Function | None, module: Module, depth: int = 0) -> set[str] | None:
        """Every text an expression can be, when all of them are written in the code."""
        key = id(node)
        if key not in self._literals:
            self._literals[key] = None                          # something that is defined by itself
            self._literals[key] = self._read_literals(node, function, module, depth) if depth < 10 else None
        return self._literals[key]

    def _read_literals(self, node, function, module, depth) -> set[str] | None:
        def union(parts: Iterable) -> set[str] | None:
            found: set[str] = set()
            for part in parts:
                texts = self.literals(part, function, module, depth + 1)
                if texts is None:
                    return None
                found |= texts
            return found

        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set() if node.value is None else None
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return union(node.elts)
        if isinstance(node, ast.IfExp):
            return union((node.body, node.orelse))
        if isinstance(node, ast.BoolOp):
            return union(node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            lists = [self._is_list(part, function, module) for part in (node.left, node.right)]
            sides = [self.literals(part, function, module, depth + 1) for part in (node.left, node.right)]
            if None in sides or lists[0] != lists[1] or len(sides[0]) * len(sides[1]) > 200:
                return None
            return sides[0] | sides[1] if lists[0] else {one + two for one in sides[0] for two in sides[1]}
        if isinstance(node, ast.Call):                          # a function that returns one of several names
            callee = self._called(node, function, module)
            returned = [item.value for item in own_nodes(callee.node) if isinstance(item, ast.Return)] if callee is not None and not callee.is_lambda else []
            texts = [self.literals(value, callee, callee.module, depth + 1) if value is not None else set() for value in returned]
            return set().union(*texts) if texts and None not in texts else None
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return None
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and function is not None:
            owner = self.digests.owner(function)                # a list written in the class and assigned nowhere else
            return self._attribute_literals(owner, node.attr, depth) if owner is not None else None
        ref = self.names.dotted(node, function, module)
        if ref.kind == "constant" and not ref.target.writers.get(ref.name) and len(ref.target.values(ref.name)) == 1 == len(ref.target.touched[ref.name]):
            return self.literals(ref.target.values(ref.name)[0], None, ref.target, depth + 1)
        if ref.kind != "local":
            return None
        return self._local_literals(ref.target, ref.name, depth)

    def _is_list(self, node: ast.AST, function: Function | None, module: Module) -> bool:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and function is not None and (owner := self.digests.owner(function)) is not None:
            values = [value for cls in self.names.ancestry(owner)[0] for value in cls.values.get(node.attr, ())]
        elif isinstance(node, (ast.Name, ast.Attribute)):
            ref = self.names.dotted(node, function, module)
            values = ref.target.values(ref.name) if ref.kind == "constant" else []
        else:
            values = [node]
        return bool(values) and all(isinstance(value, (ast.Tuple, ast.List)) for value in values)

    def _called(self, node: ast.Call, function: Function | None, module: Module) -> Function | None:
        ref = self.names.dotted(node.func, function, module)
        if ref.kind == "function":
            return ref.target
        owner = self.digests.owner(function) if function is not None and isinstance(node.func, ast.Attribute) and root_name(node.func) in ("self", "cls") and isinstance(node.func.value, ast.Name) else None
        return self.names.method(owner, node.func.attr) if owner is not None else None

    def _attribute_literals(self, owner: Class, name: str, depth: int) -> set[str] | None:
        """Every text that is ever assigned to an attribute of a class."""
        family, sources = self.family(owner), []
        for cls in family:
            sources += [(value, None, cls.module) for value in cls.values.get(name, ())]
        for scope, node, holder in self.index.stores.get(name, ()):
            if holder is not None and holder not in family:
                continue
            statement = self.body(scope).place_of(node).node
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)) or (isinstance(statement, ast.Assign) and any(not isinstance(target, ast.Attribute) for target in statement.targets)):
                return None
            if statement.value is not None:
                sources.append((statement.value, scope if isinstance(scope, Function) else None, scope.module if isinstance(scope, Function) else scope))
        texts = [self.literals(value, scope, module, depth + 1) for value, scope, module in sources]
        return set().union(*texts) if texts and None not in texts else None

    def _local_literals(self, scope: Function, name: str, depth: int) -> set[str] | None:
        found: set[str] = set()
        body = self.body(scope)
        given = name in {arg.arg for arg in scope.parameters}
        places = [place for place in body.setting.get(name, ()) if name in place.binds]
        for place in places:
            node = place.node
            source = node.iter if isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Name) else node.value if isinstance(node, ast.Assign) and all(isinstance(target, ast.Name) for target in node.targets) else None
            texts = self.literals(source, scope, scope.module, depth + 1) if source is not None else None
            if texts is None:
                return None
            found |= texts
        if given:
            if scope in self.handlers:
                return None
            sites = self.called_from(scope)
            for home, call in sites:
                if home is None or call is None:
                    return None
                inside, module = (home, home.module) if isinstance(home, Function) else (None, home)
                nodes = self.bound(scope, name, call, home)
                if not nodes:
                    nodes = [default for arg, default in _defaults(scope).items() if arg == name]
                for node in nodes:
                    texts = self.literals(node, inside, module, depth + 1)
                    if texts is None:
                        return None
                    found |= texts
        return found if places or given else None

    # ------------------------------------------------------------ classes of objects

    def owner(self, node: ast.AST, function: Function | None, module: Module, depth: int = 0) -> Class | bool | None:
        """The local class of an object; False when it is surely no object of a local class; None when that is open."""
        if depth > 6:
            return None
        if isinstance(node, ast.Await):
            return self.owner(node.value, function, module, depth)
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.Dict, ast.List, ast.Set, ast.Tuple, ast.Compare, *_COMPREHENSIONS)):
            return False
        if isinstance(node, (ast.IfExp, ast.BoolOp)):
            found = {self.owner(part, function, module, depth + 1) for part in ((node.body, node.orelse) if isinstance(node, ast.IfExp) else node.values) if not (isinstance(part, ast.Constant) and part.value is None)}
            return found.pop() if len(found) == 1 else None
        if isinstance(node, ast.Call):
            return self._owner_of_call(node, function, module, depth)
        if isinstance(node, ast.Name):
            ref = self.names.resolve(node.id, function, module)
            if ref.kind == "local":
                return self._owner_of_local(ref.target, node.id, depth)
            if ref.kind == "constant":
                return self._owner_of_constant(ref.target, ref.name, depth)
            return ref.target if ref.kind == "class" else None
        if isinstance(node, ast.Attribute):
            ref = self.names.dotted(node, function, module)
            if ref.kind == "constant":
                return self._owner_of_constant(ref.target, ref.name, depth)
            if ref.kind == "class":
                return ref.target
            holder = self.owner(node.value, function, module, depth + 1) if ref.kind == "unknown" else None
            return self._owner_of_attribute(holder, node.attr, depth) if isinstance(holder, Class) else None
        return None

    def _owner_of_call(self, node: ast.Call, function, module, depth):
        ref = self.names.dotted(node.func, function, module)
        if isinstance(node.func, ast.Name) and node.func.id == "super" and function is not None:
            return self.digests.owner(function)
        if ref.kind == "class":
            return ref.target
        if ref.kind == "unknown" and isinstance(node.func, ast.Attribute):
            holder = self.owner(node.func.value, function, module, depth + 1)
            method = self.names.method(holder, node.func.attr) if isinstance(holder, Class) else None
            ref = Ref("function", method) if method is not None else ref
        if ref.kind == "function":
            return self.declared(getattr(ref.target.node, "returns", None), ref.target.module, ref.target)
        if ref.kind in ("library", "builtin") and ref.name not in _SAME_OBJECT and (is_harmless(ref.name) or operations(ref.name) is not None):
            return False
        return None

    def _owner_of_local(self, scope: Function, name: str, depth: int):
        if scope.owner is not None and scope.parameters and scope.parameters[0].arg == name and not scope.decorated_with("staticmethod"):
            return scope.owner
        for arg in scope.parameters:
            if arg.arg == name:
                return self.declared(arg.annotation, scope.module, scope)
        places = [place for place in self.body(scope).setting.get(name, ()) if name in place.binds]
        if len(places) != 1 or not isinstance(places[0].node, (ast.Assign, ast.AnnAssign)) or places[0].node.value is None:
            return None
        targets = places[0].node.targets if isinstance(places[0].node, ast.Assign) else [places[0].node.target]
        return self.owner(places[0].node.value, scope, scope.module, depth + 1) if all(isinstance(target, ast.Name) for target in targets) else None

    def _owner_of_constant(self, module: Module, name: str, depth: int):
        if module.writers.get(name):
            return None
        values = [statement.value for statement in module.touched.get(name, ()) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and any(isinstance(target, ast.Name) for target in getattr(statement, "targets", [getattr(statement, "target", None)]))]
        return self.owner(values[0], None, module, depth + 1) if len(values) == 1 == len(module.touched[name]) and values[0] is not None else None

    def _owner_of_attribute(self, cls: Class, name: str, depth: int):
        for ancestor in self.names.ancestry(cls)[0]:
            if name in ancestor.annotations:
                return self.declared(ancestor.annotations[name], ancestor.module, None)
        family, found = self.family(cls), set()
        for scope, node, holder in self.index.stores.get(name, ()):
            if holder is not None and holder not in family:
                continue
            statement = self.body(scope).place_of(node).node
            if holder is None or not isinstance(statement, (ast.Assign, ast.AnnAssign)) or statement.value is None:
                return None
            if isinstance(statement, ast.AnnAssign):
                found.add(self.declared(statement.annotation, scope.module, scope))
            elif not (isinstance(statement.value, ast.Constant) and statement.value.value is None):
                found.add(self.owner(statement.value, scope, scope.module, depth + 1))
        return found.pop() if len(found) == 1 else None

    def declared(self, annotation: ast.expr | None, module: Module, function: Function | None, depth: int = 0) -> Class | bool | None:
        """Class named by a type hint."""
        if annotation is None or depth > 5:
            return None
        if isinstance(annotation, ast.Constant):
            if not isinstance(annotation.value, str):
                return None
            try:
                return self.declared(ast.parse(annotation.value, mode="eval").body, module, function, depth + 1)
            except (SyntaxError, ValueError):
                return None
        if isinstance(annotation, ast.BinOp) or (isinstance(annotation, ast.Subscript) and last_name(annotation.value) in ("Optional", "Union", "Annotated")):
            parts = [annotation.left, annotation.right] if isinstance(annotation, ast.BinOp) else annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
            parts = parts[:1] if isinstance(annotation, ast.Subscript) and last_name(annotation.value) == "Annotated" else parts
            found = {self.declared(part, module, function, depth + 1) for part in parts if not (isinstance(part, ast.Constant) and part.value is None)}
            return found.pop() if len(found) == 1 else None
        if isinstance(annotation, ast.Subscript):
            return False if last_name(annotation.value).lower() in ("dict", "list", "set", "tuple", "sequence", "mapping") else None
        ref = self.names.dotted(annotation, function, module)
        if ref.kind == "class":
            return ref.target if not any(name.endswith("Protocol") for name in self.names.ancestry(ref.target)[1]) else None
        if ref.kind == "builtin":
            return False if ref.name in ("str", "int", "float", "bool", "bytes", "dict", "list", "set", "tuple") else None
        return False if ref.kind == "library" and ref.name.rpartition(".")[2] not in ("Any", "TypeVar", "Self", "Callable", "Context") and not ref.name.startswith("typing") else None

    def family(self, cls: Class) -> set[Class]:
        """A class with its ancestors, its subclasses and theirs: any of them may share an object with it."""
        if not self._families:
            for other in self.names.program.classes.values():
                ancestry = self.names.ancestry(other)[0]
                for ancestor in ancestry:
                    self._families.setdefault(ancestor, set()).update(ancestry)
        return self._families.get(cls, {cls})

    def holders(self, name: str) -> list[Class]:
        """Classes whose body defines this name."""
        if self._holders is None:
            self._holders = {}
            for cls in self.names.program.classes.values():
                for key in dict.fromkeys([*cls.values, *cls.annotations, *cls.methods, *cls.classes]):
                    self._holders.setdefault(key, []).append(cls)
        return self._holders.get(name, [])

    # ------------------------------------------------------------ callers

    def called_from(self, function: Function) -> list[tuple]:
        """Every call in the program that may reach a function: (scope, call). A function that is kept in a table or handed
        on is also called where its name does not show: those calls are known from following the tools, if that worked for
        all of them. Otherwise one could be missing, and this fails."""
        index, found, hidden = self.index, [], ""
        if function.name in _CONSTRUCTORS and function.owner is not None:
            return self.made_from(function.owner)
        for name in (function.name, *sorted(index.aliases.get(function.name, ()))):
            for scope, call in index.calls.get(name, ()):
                if self._may_be(call.func, scope, function):
                    found.append((scope, call))
            if function in self.handlers:
                continue
            for scope, call, node in index.passed.get(name, ()):
                if self._may_be(node, scope, function):
                    if self._by_library(call, scope):
                        found.append((scope, call))
                    else:
                        hidden = f"{function.name} is handed on"
            if any(self._may_be(node, scope, function) for scope, node in index.loose.get(name, ())):
                hidden = f"{function.name} is used as a value"
        if hidden:
            if function not in self.observed or not self.complete:
                raise Uncovered(hidden)
            known = {id(call) for _, call in found}
            found += [(scope, call) for scope, call in self.observed[function].values() if id(call) not in known]
        return found

    def _by_library(self, call: ast.Call, scope) -> bool:
        """Is this a call into a library, which uses the function or class it gets at once?"""
        inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
        ref = self.names.dotted(call.func, inside, module)
        if ref.kind in ("library", "builtin"):
            return ref.name != "functools.partial"
        return ref.kind in ("unknown", "local") and isinstance(call.func, ast.Attribute) and call.func.attr not in self.names.program.methods_named and call.func.attr not in MUTATORS

    def _may_be(self, node: ast.AST, scope, function: Function) -> bool:
        """Can this name or attribute mean the function?"""
        inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
        ref = self.names.dotted(node, inside, module)
        if ref.kind == "function":
            return ref.target is function or (ref.target.name == function.name and ref.target.outer is function.outer and ref.target.module is function.module and ref.target.owner is function.owner)
        if ref.kind in ("class", "library", "module", "builtin", "constant"):
            return False
        if ref.kind == "local" or not isinstance(node, ast.Attribute):
            return False
        if function.owner is None:
            return False
        holder = self.owner(node.value, inside, module)
        return holder is None or (holder is not False and function.owner in self.family(holder))

    def made_from(self, cls: Class) -> list[tuple]:
        """Every call that creates an object of a class, or of a subclass that uses its constructor."""
        index, found = self.index, []
        family = [other for other in self.names.program.classes.values() if cls in self.names.ancestry(other)[0]]
        for other in family:
            for name in (other.name, *sorted(index.aliases.get(other.name, ()))):
                for scope, call in index.calls.get(name, ()):
                    if self._class_named(call.func, scope) in (other, None):
                        found.append((scope, call))
                for scope, call, node in index.passed.get(name, ()):
                    if last_name(call.func) not in _TYPE_TESTS and self._class_named(node, scope) in (other, None) and not self._by_library(call, scope):
                        raise Uncovered(f"{other.name} is handed on")
                for scope, node in index.loose.get(name, ()):
                    if self._class_named(node, scope) in (other, None):
                        raise Uncovered(f"{other.name} is used as a value")
        for name in ("cls", "__class__", *_PARSERS):
            for scope, call in index.calls.get(name, ()):
                holder = self._class_named(call.func.value, scope) if isinstance(call.func, ast.Attribute) else self.digests.owner(scope) if isinstance(scope, Function) else None
                if holder in family or (isinstance(holder, Class) and cls in self.names.ancestry(holder)[0]) or (holder is None and name in _PARSERS):
                    found.append((scope, call))
        for scope, call in index.calls.get("__init__", ()):         # super().__init__(...)
            holder = self.digests.owner(scope) if isinstance(scope, Function) else None
            if holder is None or holder in family:
                found.append((scope, call))
        return list({id(call): (scope, call) for scope, call in found}.values())

    def _class_named(self, node: ast.AST, scope) -> Class | bool | None:
        inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
        ref = self.names.dotted(node, inside, module)
        return ref.target if ref.kind == "class" else None if ref.kind in ("unknown", "local") and isinstance(node, ast.Attribute) and node.attr[:1].isupper() else False

    def bound(self, function: Function, name: str, call: ast.AST, scope) -> tuple[ast.AST, ...]:
        """The parts of a call that give a parameter its value; empty when the default applies."""
        spec = function.node.args
        method = function.owner is not None and not function.decorated_with("staticmethod")
        receiver = function.parameters[0].arg if method and function.parameters else None
        if not isinstance(call, ast.Call):                      # a property, an operator or a `with` calls it
            return (call.value,) if isinstance(call, ast.Attribute) and name == receiver else (call,)
        made = function.name in _CONSTRUCTORS
        direct = made or last_name(call.func) in (function.name, *self.index.aliases.get(function.name, ()))
        given = call.args
        if not direct:                                          # a library calls it, and gets it as one of its arguments
            inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
            position = RUNS_WITH_REST.get(self.names.dotted(call.func, inside, module).name, RUNS_BY_METHOD.get(last_name(call.func)))
            given = [item for number, item in enumerate(call.args) if number != position]
        arguments = (*given, *(keyword.value for keyword in call.keywords if direct or keyword.arg not in ("target", "func", "function")))
        if name == receiver:
            return () if made else (call.func.value,) if isinstance(call.func, ast.Attribute) else (call.func,)
        ordered = [arg.arg for arg in [*spec.posonlyargs, *spec.args]]
        if not direct or name not in {arg.arg for arg in function.parameters} or any(isinstance(item, ast.Starred) for item in call.args) or any(keyword.arg is None for keyword in call.keywords):
            return arguments
        if method and isinstance(call.func, ast.Attribute) and not made and not function.decorated_with("classmethod"):
            inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
            if self.names.dotted(call.func.value, inside, module).kind == "class":
                return arguments                                # Class.method(object, ...)
        for keyword in call.keywords:
            if keyword.arg == name:
                return (keyword.value,)
        position = ordered.index(name) - (1 if method else 0) if name in ordered else -1
        return (call.args[position],) if 0 <= position < len(call.args) else ()

    # ------------------------------------------------------------ code behind a call that cannot be followed

    @cached_property
    def used_as_values(self) -> set[Function]:
        """Functions that are kept, returned or handed on somewhere: any of them may be what an unknown call runs."""
        found = set()
        for uses in (self.index.loose, self.index.passed):
            for entries in uses.values():
                for scope, *_, node in entries:
                    inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
                    ref = self.names.dotted(node, inside, module)
                    found |= {ref.target} if ref.kind == "function" else set()
        for name, entries in self.index.decorated.items():
            for scope, node in entries:
                inside, module = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
                ref = self.names.resolve(node.name, inside, module)
                found |= {ref.target} if ref.kind == "function" else set()
        return found

    def behind(self, roots: Iterable, home: Module | None) -> str:
        """Digest of the local code that may stand behind a call: a change in it is noticed although nobody can follow it."""
        program, functions, texts = self.names.program, set(), set()
        roots = frozenset(roots)
        key = roots, home
        if key in self._behind:
            return self._behind[key]
        modules: set[Module] = set()
        for root in roots or {"near"}:
            if isinstance(root, Module):
                modules.add(root)
            elif isinstance(root, Class):
                functions |= {method for cls in self.family(root) for methods in cls.methods.values() for method in methods}
            elif root.startswith("value:"):
                functions |= self.used_as_values | set(program.methods_named.get(root[6:], ()))
            else:                                               # "near": what the tool's module imports, directly or not
                waiting, near = [home] if home is not None else [], set()
                while waiting:
                    module = waiting.pop()
                    if module not in near:
                        near.add(module)
                        waiting += program.neighbours(module)
                modules |= near if root == "near" and near else {module for module in program.modules.values() if module not in program.aside}
        for module in modules:
            texts.add(self.digests.statements(module, module.tree.body))
        functions |= {function for function in program.functions.values() if function.module in modules}
        waiting = list(functions)
        while waiting:
            function = waiting.pop()
            for node in own_nodes(function.node):
                if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                    ref = self.names.dotted(node, function, function.module)
                    found = [ref.target] if ref.kind == "function" else [method for methods in ref.target.methods.values() for method in methods] if ref.kind == "class" else []
                    for other in found:
                        if other not in functions:
                            functions.add(other)
                            waiting.append(other)
        texts |= {self.digests.own(function) for function in functions}
        self._behind[key] = short_hash(" ".join(sorted(filter(None, texts))), 12)
        return self._behind[key]

    def alive(self, function: Function) -> bool:
        """Is a function used at all? Code that nobody called starts to matter when a new version calls it."""
        if self._live is None:
            index, self._live = self.index, set()
            named: dict[str, list] = {}
            for scope in index.words:
                if isinstance(scope, Function):
                    named.setdefault(scope.name, []).append(scope)
            queue = [scope for scope in index.words if isinstance(scope, Module) or scope.decorators or scope in self.handlers or scope.name.startswith("__")]
            seen = set(queue)
            while queue:
                for word in index.words[queue.pop()] - self._live:
                    self._live.add(word)
                    fresh = [scope for scope in named.get(word, ()) if scope not in seen]
                    seen.update(fresh)
                    queue += fresh
        return function.name in self._live or bool(function.decorators) or function in self.handlers or function.name.startswith("__")


class Trace:
    """Origins of the targets of one tool."""

    def __init__(self, origins: Origins, functions: dict[Function, dict[int, bool]], edges: dict[Function, dict[tuple, tuple]]):
        self.origins, self.functions, self.edges = origins, functions, edges
        self._known: dict[tuple, str] = {}
        self._settings: dict[Item, str] = {}
        self._expanded: dict[Item, tuple] = {}

    def of(self, sites: Iterable[tuple[Function | None, ast.AST]]) -> str:
        """Digest for operations at these places; empty when anything that may decide their targets is out of reach."""
        sites = sorted(sites, key=lambda site: (site[0].module.path if site[0] else "", getattr(site[1], "lineno", 0), getattr(site[1], "col_offset", 0)))
        key = tuple((id(function), id(node)) for function, node in sites)
        if key not in self._known:
            try:
                self._known[key] = self._digest(sites)
            except Uncovered as reason:
                self._known[key], self.origins.reason = "", str(reason)
            except RecursionError:
                self._known[key], self.origins.reason = "", "nested too deeply"
        return self._known[key]

    def setting(self, item: Item) -> str:
        """Digest of all code that decides a constant or an attribute, for a value that cannot be written out."""
        if item not in self._settings:
            try:
                self._settings[item] = self._cover([item])
            except (Uncovered, RecursionError):
                self._settings[item] = ""
        return self._settings[item]

    def _digest(self, sites: list) -> str:
        items = []
        for function, node in sites:
            if function is None or node is None:
                raise Uncovered("not called from the tool's code")
            items.append(Item("use", function, "target", HERE, (), self._target(node)))
        return self._cover(items)

    def _cover(self, items: list[Item]) -> str:
        queue = deque(items)
        seen, texts, slices = set(queue), {}, {}
        while queue:                                            # in order of discovery, which renaming does not change
            item = queue.popleft()
            following, marks = self._expand(item)
            for mark in marks:
                if isinstance(mark, str):
                    texts[mark] = None
                else:
                    scope, mode, order, text = mark
                    slices.setdefault((scope, mode), {}).setdefault(order, {})[text] = None
            for other in following:
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
            if len(seen) > MAX_ITEMS:
                raise Uncovered("too much code decides it")
        for (scope, mode), places in slices.items():
            texts[self._slice(scope, mode, places)] = None
        return short_hash(numbered("\n".join(texts)), 16)

    def _slice(self, scope, mode: str, places: dict[int, dict]) -> str:
        """The covered statements of one function in order, with the blocks they stand in."""
        body, ranks, lines = self._body(scope, mode), {}, []
        for order in sorted(places):
            place = body.places[order]
            path = ".".join(f"{ranks[id(node)]}{field}" for node, field in place.around if id(node) in ranks)
            if None in places[order]:                           # the statement itself, not only a use in it
                ranks[id(place.node)] = len(ranks)
                lines.append(f"{path}: {self._text(body, place)}")
            lines += [f"{path}> {text}" for text in places[order] if text is not None]
        return f"{_key(scope)} " + "\n ".join(lines)

    def _text(self, body: Body, place: Place) -> str:
        if place.text is None:
            place.text = type(place.node).__name__ + " " + " ".join(self._written(body, part) for part in place.parts) + " " + self._name(body, place.node) if place.parts != [place.node] else self._written(body, place.node)
        return place.text or ""

    @staticmethod
    def _name(body: Body, node: ast.AST) -> str:
        name = getattr(node, "name", None)
        return token("variable", _name_of(body.scope), name) if name else ""

    def _written(self, body: Body, node: ast.AST) -> str:
        writer = Exact(self.origins.digests, body.function, body.module, body.decided, False)
        if isinstance(node, ast.stmt):
            writer.out.append(type(node).__name__)
            writer.fields(node)
        else:
            writer.item(node)
        return writer.text()

    def _decided(self, scope, mode: str) -> dict[int, bool]:
        return self.functions.get(scope, {}) if mode == HERE else {}

    def _body(self, scope, mode: str) -> Body:
        return self.origins.body(scope, self._decided(scope, mode))

    @staticmethod
    def _target(node: ast.AST) -> tuple[ast.AST, ...]:
        """The parts of an operation that can decide what it acts on."""
        if not isinstance(node, ast.Call):
            return (node,)
        arguments = [] if last_name(node.func) in _WRITERS else node.args
        return (node.func, *arguments, *(keyword.value for keyword in node.keywords if keyword.arg not in _CONTENT))

    # ------------------------------------------------------------ one step

    def _expand(self, item: Item) -> tuple[list[Item], list]:
        memo = self._expanded if item.mode == HERE else self.origins._expanded
        if item not in memo:
            found: tuple[list[Item], list] = ([], [])
            try:
                getattr(self, "_" + item.kind)(item, *found)
                memo[item] = found
            except Uncovered as reason:
                memo[item] = reason
        if isinstance(memo[item], Uncovered):
            raise memo[item]
        return memo[item]

    def _follow(self, needs: Iterable[Item], item: Item, following: list, scope) -> None:
        """Needs of code in a scope: its own variables are looked up for the same callers, everything else for all."""
        for need in needs:
            following.append(need._replace(mode=item.mode, around=item.around) if need.kind == "variable" and need.subject is scope else need)

    def _use(self, item: Item, following: list, marks: list) -> None:
        """An expression at a place: the operation's target, or what a caller passes in."""
        body = self._body(item.subject, item.mode)
        for number, node in enumerate(item.nodes):
            place = body.place_of(node)
            inner = item._replace(around=tuple((id(outer), field) for outer, field in place.around))
            marks.append((item.subject, item.mode, place.order, f"{item.name}[{number}] {self._written(body, node)}"))
            wrap = body.wrapped.get(id(node))
            if wrap is not None and wrap is not node:           # inside a comprehension: its variables get their values there
                used = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
                if used & {arg.arg for child in ast.walk(wrap) if isinstance(child, ast.Lambda) for arg in child.args.args}:
                    raise Uncovered("an argument of a lambda")
                marks.append((item.subject, item.mode, place.order, f"in {self._written(body, wrap)}"))
                node = wrap
            self._follow(self.origins.needs(node, body.function, body.module, body.decided), inner, following, item.subject)

    def _variable(self, item: Item, following: list, marks: list) -> None:
        scope, name = item.subject, item.name
        body, known = self._body(scope, item.mode), self._known_object(scope, name)
        places = [place for place in body.setting.get(name, ()) if name in place.binds or not (known or self._receives(scope, name))]
        given = isinstance(scope, Function) and name in {arg.arg for arg in [*scope.parameters, scope.node.args.vararg, scope.node.args.kwarg] if arg is not None}
        if given and self._receives(scope, name) and item.mode != HERE:
            marks.append(f"{token('variable', scope.key, name)} is the object of {_key(scope)}")        # attributes count for every object of a class
            return
        if given:
            following.append(Item("parameter", scope, name, item.mode))
        if isinstance(scope, Module):
            self._elsewhere(scope, name, following, marks, known)
        elif not self._receives(scope, name):
            for inner in self._inner(scope):
                if name in inner.free:
                    for place in self.origins.body(inner).setting.get(name, ()):
                        self._statement(inner, place, following, marks)
        if not places and not given:
            raise Uncovered(f"{name} is not set in the code that was read")
        for place in places:
            following.append(Item("place", scope, place.order, item.mode, item.around))

    def _known_object(self, scope, name: str) -> bool:
        """An object of a local class. What changes it assigns its attributes, and those are looked up by their names."""
        holder = self.origins._owner_of_constant(scope, name, 0) if isinstance(scope, Module) else self.origins._owner_of_local(scope, name, 0)
        return isinstance(holder, Class) and self.origins.names.plain(holder)

    @staticmethod
    def _receives(scope, name: str) -> bool:
        """`self` in a method. What happens to its attributes is looked up by their names."""
        return isinstance(scope, Function) and scope.owner is not None and bool(scope.parameters) and scope.parameters[0].arg == name and not scope.decorated_with("staticmethod")

    def _inner(self, function: Function) -> list[Function]:
        prefix = function.key + "."
        return [other for other in self.origins.names.program.functions.values() if other.outer is not None and other.key.startswith(prefix)]

    def _elsewhere(self, module: Module, name: str, following: list, marks: list, known: bool) -> None:
        """Code outside the top level of a module that sets or changes one of its variables."""
        origins, index = self.origins, self.origins.index
        for function in module.writers.get(name, ()):
            for place in origins.body(function).setting.get(name, ()):
                self._statement(function, place, following, marks)
        for alias in (name, *sorted(index.aliases.get(name, ()))):
            candidates = [(scope, node) for scope, node in index.changed.get(alias, ()) if not known and self._names(scope, ast.Name(alias, ast.Load()), module, name)]
            candidates += [(scope, node) for scope, node, holder in index.stores.get(alias, ()) if holder is None and self._touches(scope, node, alias, module, name)]
            for scope, call, node in index.passed.get(alias, ()) if not known else ():
                if self._names(scope, node, module, name):
                    body = origins.body(scope)
                    place = next((position if isinstance(item, ast.expr) else item.arg for position, item in enumerate([*call.args, *call.keywords]) if node in (item, getattr(item, "value", None))), None)
                    if origins._changes_argument(call, place, body, False):
                        candidates.append((scope, call))
            for scope, node in candidates:
                self._statement(scope, origins.body(scope).place_of(node), following, marks)

    def _names(self, scope, node: ast.AST, module: Module, name: str) -> bool:
        inside, home = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
        ref = self.origins.names.dotted(node, inside, home)
        return ref.kind == "constant" and ref.target is module and ref.name == name

    def _touches(self, scope, node: ast.AST, attribute: str, module: Module, name: str) -> bool:
        """`module.NAME = x` or `module.NAME[key] = x` in another module."""
        inside, home = (scope, scope.module) if isinstance(scope, Function) else (None, scope)
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and child.attr == attribute:
                holder = self.origins.names.dotted(child.value, inside, home)
                if holder.kind == "module" and self.origins.names.in_module(holder.target, attribute) == Ref("constant", module, name) or holder.kind == "module" and holder.target is module:
                    return True
        return False

    def _statement(self, scope, place: Place, following: list, marks: list) -> None:
        """A statement somewhere in the program that sets something the target depends on."""
        following.append(Item("place", scope, place.order))
        if isinstance(scope, Function):
            marks.append(f"{_key(scope)} is {'used' if self.origins.alive(scope) else 'never used'}")

    def _place(self, item: Item, following: list, marks: list) -> None:
        """A statement, with the conditions that decide whether it runs when the use after it does."""
        body = self._body(item.subject, item.mode)
        place = body.places[item.name]
        marks.append((item.subject, item.mode, place.order, None))
        for part in place.parts if not isinstance(place.node, FUNCTIONS) else ():
            self._follow(self.origins.needs(part, body.function, body.module, body.decided), item, following, item.subject)
        if isinstance(place.node, (*FUNCTIONS, ast.ClassDef)):
            ref = self.origins.names.resolve(place.node.name, body.function, body.module)
            following += [Item(ref.kind, ref.target)] if ref.kind in ("function", "class") else []
        apart = [(node, field) for node, field in place.around if (id(node), field) not in item.around]
        for node, field in place.around:
            jumps = isinstance(node, (ast.For, ast.AsyncFor, ast.While)) and any(isinstance(child, (ast.Break, ast.Continue)) for child in own_nodes(node))
            shared = (node, field) not in apart
            if (jumps and apart) or (not shared and (isinstance(node, _TRY) and field != "finalbody" or isinstance(node, (ast.With, ast.AsyncWith)) and any(last_name(entry.context_expr) == "suppress" for entry in node.items))):
                inside = body.inside(node)
                known = tuple(sorted({(id(outer), side) for other in inside for outer, side in other.around}))
                following += [item._replace(name=other.order, around=known) for other in inside]
                if isinstance(node, _TRY):                      # which statements run depends on which of these calls fail
                    following += self._failing(inside, body)
            elif not shared:
                following.append(item._replace(name=body.heads[id(node)].order))

    def _failing(self, places: list[Place], body: Body) -> list[Item]:
        needs = [need for place in places for part in place.parts for need in self.origins.needs(part, body.function, body.module, body.decided)]
        methods = [Item("failure", method) for need in needs if need.kind == "attribute" for cls in self.origins.holders(need.name) for method in cls.methods.get(need.name, ())
                   if need.subject is None or cls in self.origins.family(need.subject)]
        return [Item("failure", need.subject) for need in needs if need.kind == "function"] + methods

    def _failure(self, item: Item, following: list, marks: list) -> None:
        """When a function called in a `try` raises, and the functions it calls."""
        body = self.origins.body(item.subject)
        marks.append(f"errors of {_key(item.subject)}")
        for place in body.places:
            if isinstance(place.node, (ast.Raise, ast.Assert)):
                following.append(Item("place", item.subject, place.order, INSIDE))
        following += self._failing(body.places, body)

    def _parameter(self, item: Item, following: list, marks: list) -> None:
        function, name, origins = item.subject, item.name, self.origins
        spec = function.node.args
        defaults = _defaults(function)
        ordered = [arg.arg for arg in [*function.parameters, spec.vararg, spec.kwarg] if arg is not None]
        shown = f"{token('variable', function.key, name)} of {_key(function)}"
        marks.append(f"parameter {shown} at {ordered.index(name)} of {len(ordered)}{' and more' if spec.vararg or spec.kwarg else ''}")
        if name in defaults:
            self._loose_code(defaults[name], function.outer, function.module, following, marks, f"default of {shown}")
        if item.mode == INSIDE:
            return
        if item.mode == HERE:
            sites = list(self.edges.get(function, {}).values())
            if not sites:
                raise Uncovered(f"no caller of {_key(function)} was followed")
        else:
            if function in origins.handlers:
                marks.append(f"{_key(function)} is called by the server")
            sites = origins.called_from(function)
            for scope, node in origins.index.decorated.get(function.name, ()):        # used as a decorator, it gets the decorated function
                if origins._may_be(node.decorator_list[[last_name(item) for item in node.decorator_list].index(function.name)], scope, function):
                    inner = origins.names.program.functions.get(f"{_name_of(scope)}.{node.name}")
                    if inner is None:
                        raise Uncovered(f"what {function.name} decorates")
                    following.append(Item("function", inner))
        for scope, call in sites:
            if scope is None:
                marks.append(f"{_key(function)} is called by the server")
                continue
            if call is None:
                if self._receives(function, name):
                    continue
                raise Uncovered(f"{_key(function)} is called by a library")
            if last_name(getattr(call, "func", call)) not in _MAKERS and function.name in _CONSTRUCTORS and item.mode == ANYWHERE and origins._class_named(call.func, scope) in (None, False):
                marks.append(f"{_key(function)} is called by a library in {_key(scope)}")
                continue
            nodes = origins.bound(function, name, call, scope)
            following.append(Item("use", scope, shown, item.mode, (), nodes)) if nodes else marks.append(f"{shown} left out in {_key(scope)}")
        for decorator in function.decorators:                   # a wrapper may change what arrives
            self._loose_code(decorator, function.outer, function.module, following, marks, f"decorator of {_key(function)}")

    def _loose_code(self, node: ast.AST, function: Function | None, module: Module, following: list, marks: list, label: str, cls: Class | None = None) -> None:
        """An expression outside any statement list: a default, a decorator or a value in a class."""
        if label.startswith("decorator"):
            target = node.func if isinstance(node, ast.Call) else node
            if last_name(node) in REGISTERS:
                return
            if self.origins.names.dotted(target, function, module).kind not in ("function", "class"):
                for part in [*node.args, *(keyword.value for keyword in node.keywords)] if isinstance(node, ast.Call) else ():
                    following += self.origins.needs(part, function, module, {}, cls)      # @group.command(...): the group does not decide what arrives
                node = ast.Tuple(node.args + [keyword.value for keyword in node.keywords], ast.Load()) if isinstance(node, ast.Call) else ast.Constant(last_name(node))
                label += " " + last_name(target)
            else:
                following += self.origins.needs(node, function, module, {}, cls)
        else:
            following += self.origins.needs(node, function, module, {}, cls)
        writer = Exact(self.origins.digests, function, module, {}, False)
        writer.item(node)
        marks.append(f"{label}: {writer.text()}")

    def _function(self, item: Item, following: list, marks: list) -> None:
        """A function called on the way: what decides its result and what it changes in the objects it gets.
        What it gets is covered where the call stands."""
        function, origins = item.subject, self.origins
        if function.outer is None and function.owner is None and any(not isinstance(statement, FUNCTIONS) for statement in function.module.touched.get(function.name, ())):
            following.append(Item("variable", function.module, function.name))
        marks.append(f"result of {_key(function)}")
        names = {arg.arg for arg in function.parameters if not self._receives(function, arg.arg) and not self._known_object(function, arg.arg)}
        for place in origins.body(function).places:
            if isinstance(place.node, ast.Return) or place.changes & names or any(isinstance(child, (ast.Yield, ast.YieldFrom)) for part in place.parts for child in ast.walk(part)):
                following.append(Item("place", function, place.order, INSIDE))
        for decorator in function.decorators:
            self._loose_code(decorator, function.outer, function.module, following, marks, f"decorator of {_key(function)}")

    def _class(self, item: Item, following: list, marks: list) -> None:
        """An object is made or a class is named. Its attributes are covered where they are read."""
        origins = self.origins
        ancestry, libraries = origins.names.ancestry(item.subject)
        marks.append(f"class {' '.join(token('class', cls.key) for cls in ancestry)} ({', '.join(libraries)})")
        foreign = not origins.names.plain(item.subject)         # a library calls its methods
        for cls in ancestry:
            for decorator in cls.node.decorator_list:
                self._loose_code(decorator, cls.outer, cls.module, following, marks, f"decorator of {token('class', cls.key)}")
            for name in _CLASS_SETTINGS:
                if name in cls.values or name in cls.classes:
                    following.append(Item("value", cls, name))
            for name, methods in cls.methods.items():
                if foreign or (name.startswith("__") and name.endswith("__") and name not in _CONSTRUCTORS) or any(method.decorated_with(*_VALIDATORS) for method in methods):
                    following += [Item("function", method) for method in methods]

    def _value(self, item: Item, following: list, marks: list) -> None:
        """What the body of a class gives a name."""
        cls, name = item.subject, item.name
        shown = f"{token('class', cls.key)}.{name}"
        for node in cls.values.get(name, ()):
            self._loose_code(node, cls.outer, cls.module, following, marks, shown, cls)
        if name in cls.annotations:
            marks.append(f"{shown} is {ast.unparse(cls.annotations[name])}")
        if name in cls.classes:
            inner = cls.classes[name]
            marks.append(f"{shown} {ast.unparse(inner.node)}")
            following.append(Item("class", inner))

    def _attribute(self, item: Item, following: list, marks: list) -> None:
        """An attribute: every statement that may set it, on objects of this class or, when the class is open, on any."""
        origins, index, name = self.origins, self.origins.index, item.name
        family = origins.family(item.subject) if item.subject is not None else None
        if family is not None and any("__getattr__" in cls.methods for cls in family):
            family = None                                       # it may hand on the attribute of any object
        for scope, node, holder in index.stores.get(name, ()):
            if family is None or holder is None or holder in family:
                self._statement(scope, origins.body(scope).place_of(node), following, marks)
        for scope, node in index.computed:
            if family is None or not isinstance(scope, Function) or origins.digests.owner(scope) in (None, *family):
                self._statement(scope, origins.body(scope).place_of(node), following, marks)
        for cls in origins.holders(name):
            if family is not None and cls not in family:
                continue
            following += [Item("function", method) for method in cls.methods.get(name, ())]
            if name in cls.values or name in cls.annotations or name in cls.classes:
                following.append(Item("value", cls, name))
            if name in cls.annotations:
                following.append(Item("field", cls, name))
                following.append(Item("class", cls))
        for scope, call, node in index.passed.get(name, ()):        # self.table handed to a function that fills it
            if isinstance(node, ast.Attribute):
                place = next((position if isinstance(part, ast.expr) else part.arg for position, part in enumerate([*call.args, *call.keywords]) if node in (part, getattr(part, "value", None))), None)
                if origins._changes_argument(call, place, origins.body(scope), False):
                    self._statement(scope, origins.body(scope).place_of(call), following, marks)

    def _field(self, item: Item, following: list, marks: list) -> None:
        """A field of a dataclass or model: what the calls that create one pass for it."""
        origins, cls, name = self.origins, item.subject, item.name
        if origins.names.method(cls, "__init__") is not None:
            return
        shown = f"{token('class', cls.key)}.{name}"
        order = [key for ancestor in reversed(origins.names.ancestry(cls)[0]) for key in ancestor.annotations]
        order = list(dict.fromkeys(order))
        sites = [(scope, call, True) for scope, call in origins.made_from(cls)]
        sites += [(scope, call, False) for method in _REBUILDERS for scope, call in origins.index.calls.get(method, ()) if any(keyword.arg in (name, None, "update") for keyword in call.keywords)]
        for scope, call, made in sites:
            loose = any(isinstance(part, ast.Starred) for part in call.args) or any(keyword.arg is None for keyword in call.keywords) or last_name(call.func) in _PARSERS or not made
            position = order.index(name)
            passed = [keyword.value for keyword in call.keywords if keyword.arg == name] or call.args[position:position + 1]
            nodes = tuple([*call.args, *(keyword.value for keyword in call.keywords)] if loose else passed)
            if nodes:
                following.append(Item("use", scope, shown, ANYWHERE, (), nodes))
            else:
                marks.append(f"{shown} left out in {_key(scope)}")

    def _objects(self, item: Item, following: list, marks: list) -> None:
        """All fields at once, as in `model_dump()`."""
        family = self.origins.family(item.subject)
        for cls in self.origins.names.program.classes.values():
            for name in cls.annotations if cls in family else ():
                following += [Item("value", cls, name), Item("field", cls, name)]

    def _lifespan(self, item: Item, following: list, marks: list) -> None:
        """What a server's lifespan function hands to every request."""
        found = self.origins.index.lifespans
        if not found:
            raise Uncovered("no lifespan function was found")
        for scope, node in found:
            following.append(Item("use", scope, "lifespan", ANYWHERE, (), (node,)))


def _defaults(function: Function) -> dict[str, ast.expr]:
    spec = function.node.args
    found = dict(zip(reversed([arg.arg for arg in [*spec.posonlyargs, *spec.args]]), reversed(spec.defaults)))
    return found | {arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None}


def _name_of(scope: Function | Module) -> str:
    return scope.key if isinstance(scope, Function) else scope.name


def _key(scope: Function | Module) -> str:
    return token("function" if isinstance(scope, Function) else "module", _name_of(scope))
