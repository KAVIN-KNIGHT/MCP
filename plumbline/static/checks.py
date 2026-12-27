"""The checks of a tool as stable texts, so that two versions of a server can be compared.

Forms, one per line of ToolProfile.checks:
    if:<expression>            the code stops when this holds: it raises, returns, or skips the rest of a loop.
                               Local variables are v1, v2, ... An `or` is split, so each entry stops by itself.
    except:<types>             a handler of these errors raises
    helper:<name>#<digest>     a local function used in a condition; the digest covers all it calls and every constant it uses
    limit:<NAME> = <value>     a constant used in a condition; <configured: ...> when the value is not in the code
    repeated:<expression> xN   the same condition stands N times in reachable code
ArgumentPath.checks also uses the kinds lookup, type, clean, start and values for restrictions on the value itself.

The texts do not change when local variables are renamed, a variable is introduced for part of a condition, code is
moved or reformatted, or messages change. They change when a condition, the logic of a helper or a limit changes.
"""
import ast
import copy
import re
from collections import Counter
from typing import Iterable, NamedTuple

from plumbline.static.digest import Decided, Digests, ending, normal, short_hash
from plumbline.static.library import BUILTINS, PURE_METHODS, is_harmless
from plumbline.static.names import Names, Ref
from plumbline.static.source import FUNCTIONS, Class, Function, Module, last_name

MAX_DEPTH = 3               # steps shown of how a tested value was computed
MAX_LENGTH = 400
MAX_VALUE = 1_500
_OPPOSITE = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
             ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
_ORDER = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_TOKEN = re.compile(r"§(\d+)§")
_BOOLEAN_CALLS = re.compile(r"^(is|has|can|should|allow|valid|check|any|all|bool|callable|exists|startswith|endswith|match|fullmatch|search)|_(is|ok|valid|allowed|safe)_?|(ok|valid|allowed|safe)$")
_PRESENCE = frozenset("exists is_file is_dir isfile isdir isinstance callable hasattr strip lower len get lexists is_absolute isabs".split())
_FOLDER_STEPS = frozenset("resolve realpath abspath normpath absolute".split())


class Condition(NamedTuple):
    text: str
    origins: tuple[ast.expr, ...]               # parts of the original test it came from
    strict: bool                                # restricts what the caller may choose, not only whether a value is given
    helpers: tuple[Function, ...] = ()
    limits: tuple[tuple[str, str], ...] = ()    # (name, value text)
    bound: tuple | None = None                  # ("folder" or "values", tested expression, limit expression)


class Fact(NamedTuple):
    """A condition where it stands: how the code stops there."""
    condition: Condition
    ending: str                                 # raise, return or skip


def _called(node: ast.AST) -> str:
    """Name of the called function without its module, also after names were written out in full."""
    return last_name(node).rpartition(".")[2]


def _place(scope: ast.AST) -> str:
    """Where a comprehension or lambda stands: tells its variables from others with the same name."""
    return f"{getattr(scope, 'lineno', 0)}:{getattr(scope, 'col_offset', 0)}"


def _binding_key(name: ast.Name) -> str:
    """One key per variable: its name and the function or comprehension that binds it."""
    return f"{getattr(name, 'place', '')}:{name.id}"


def _token(key: str, numbers: dict[str, int]) -> str:
    """Stand-in for a variable; write() turns it into v1, v2, ... in order of appearance."""
    return f"§{numbers.setdefault(key, len(numbers) + 1)}§"


def _mark(node: ast.expr, origin: ast.expr | None, source: ast.expr) -> ast.expr:
    node.origin = origin if origin is not None else source
    return node


class Checks:
    def __init__(self, names: Names, digests: Digests):
        self.names, self.digests = names, digests
        self._definitions: dict[Function, dict[str, ast.expr]] = {}
        self._conditions: dict[tuple[int, bool], list[Condition]] = {}
        self._facts: dict[tuple, tuple[list[Fact], list[str]]] = {}
        self._written: list[ast.expr] = []          # expressions made here stay alive, because results refer to nodes by id

    # ------------------------------------------------------------ variables with one definition

    def definitions(self, function: Function) -> dict[str, ast.expr]:
        """Variables that are set exactly once, with what they are set to."""
        if function not in self._definitions:
            counts, values = Counter(arg.arg for arg in function.parameters), {}
            stack: list[ast.AST] = list(function.body)
            while stack:
                node = stack.pop()
                if isinstance(node, (*FUNCTIONS, ast.ClassDef, ast.Lambda)):
                    continue
                if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                    counts[node.id] += 1
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    values[node.targets[0].id] = node.value
                elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name) and node.value is not None:
                    values[node.target.id] = node.value
                stack.extend(ast.iter_child_nodes(node))
            self._definitions[function] = {name: value for name, value in values.items() if counts[name] == 1}
        return self._definitions[function]

    # ------------------------------------------------------------ lifting: names resolved, variables and small helpers written out

    def _lift(self, node: ast.expr, function: Function | None, module: Module, bindings: dict, origin, depth: int) -> ast.expr:
        """A copy in which every name says what it refers to. `origin` is set inside code that was written out."""
        if isinstance(node, ast.Name):
            if node.id in bindings:
                return bindings[node.id]
            ref = self.names.resolve(node.id, function, module)
            if ref.kind == "local" and depth > 0:
                value = self.definitions(ref.target).get(node.id)
                if value is not None and not isinstance(value, (ast.Await, ast.Yield, ast.Lambda)):
                    return self._lift(value, ref.target, module, {}, origin if origin is not None else node, depth - 1)
            found = ast.Name(ref.name if ref.kind in ("constant", "function", "class", "builtin") else node.id, ast.Load())
            found.ref, found.place = ref, ref.target.key if ref.kind == "local" else ""
            return _mark(found, origin, node)
        if isinstance(node, ast.Attribute):
            ref = self.names.dotted(node, function, module)
            if ref.kind in ("constant", "function", "class"):
                found = ast.Name(ref.name, ast.Load())
                found.ref, found.place = ref, ""
                return _mark(found, origin, node)
            if ref.kind == "library":
                found = ast.Name(ref.name, ast.Load())       # dotted; only ever printed
                found.ref, found.place = ref, ""
                return _mark(found, origin, node)
        if isinstance(node, ast.Call):
            inlined = self._write_out(node, function, module, bindings, origin, depth)
            if inlined is not None:
                return inlined
        if isinstance(node, ast.NamedExpr):                     # `(x := value)` is tested like its value
            return self._lift(node.value, function, module, bindings, origin if origin is not None else node, depth)
        result = copy.copy(node)
        inner = dict(bindings)
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)):
            for generator in node.generators:
                for child in ast.walk(generator.target):
                    if isinstance(child, ast.Name):
                        inner[child.id] = self._bound(child.id, node)
        if isinstance(node, ast.Lambda):
            inner.update({arg.arg: self._bound(arg.arg, node) for arg in node.args.args})
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.expr):
                setattr(result, field, self._lift(value, function, module, inner, origin, depth))
            elif isinstance(value, list):
                setattr(result, field, [self._lift_item(item, function, module, inner, origin, depth) for item in value])
        return _mark(result, origin, node)

    def _lift_item(self, item, function, module, bindings, origin, depth):
        if isinstance(item, ast.expr):
            return self._lift(item, function, module, bindings, origin, depth)
        if isinstance(item, (ast.comprehension, ast.keyword)):
            result = copy.copy(item)
            for field, value in ast.iter_fields(item):
                if isinstance(value, ast.expr):
                    setattr(result, field, self._lift(value, function, module, bindings, origin, depth))
                elif isinstance(value, list):
                    setattr(result, field, [self._lift(part, function, module, bindings, origin, depth) for part in value])
            return result
        return item

    @staticmethod
    def _bound(name: str, scope: ast.AST) -> ast.Name:
        found = ast.Name(name, ast.Load())
        found.ref, found.place, found.origin = Ref("local", None, name), _place(scope), scope
        return found

    def callee(self, node: ast.Call, function: Function | None, module: Module) -> Function | None:
        """The local function a call refers to, when that can be read from the names alone."""
        ref = self.names.dotted(node.func, function, module)
        if ref.kind == "function":
            return ref.target
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id in ("self", "cls") and function:
            owner = self.digests.owner(function)
            return self.names.method(owner, node.func.attr) if owner else None
        if isinstance(node.func, ast.Attribute) and node.func.attr not in PURE_METHODS:
            named = self.names.program.methods_named.get(node.func.attr, [])
            return named[0] if len(named) == 1 else None
        return None

    def _write_out(self, node: ast.Call, function, module, bindings, origin, depth: int) -> ast.expr | None:
        """A helper that only returns one expression is replaced by that expression."""
        if depth <= 0:
            return None
        callee = self.callee(node, function, module)
        if callee is None or callee.is_lambda or any(not isinstance(item, ast.Name) or item.id not in ("staticmethod", "classmethod") for item in callee.decorators):
            return None
        body = self.digests.pruned(callee)
        if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None or sum(1 for _ in ast.walk(body[0].value)) > 60:
            return None
        spec = callee.node.args
        if spec.vararg or spec.kwarg or any(isinstance(arg, ast.Starred) for arg in node.args) or any(keyword.arg is None for keyword in node.keywords):
            return None
        names = [arg.arg for arg in callee.parameters]
        given = {}
        if callee.owner is not None and not callee.decorated_with("staticmethod") and names:
            receiver = node.func.value if isinstance(node.func, ast.Attribute) else ast.Name("self", ast.Load())
            given[names.pop(0)] = self._lift(receiver, function, module, bindings, origin, depth - 1)
        start = origin if origin is not None else node
        given.update({name: self._lift(arg, function, module, bindings, start, depth - 1) for name, arg in zip(names, node.args)})
        given.update({keyword.arg: self._lift(keyword.value, function, module, bindings, start, depth - 1) for keyword in node.keywords})
        defaults = dict(zip(reversed([arg.arg for arg in [*spec.posonlyargs, *spec.args]]), reversed(spec.defaults)))
        defaults.update({arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None})
        for name in names:
            if name not in given:
                if name not in defaults:
                    return None
                given[name] = self._lift(defaults[name], callee.outer, callee.module, {}, start, 0)
        return self._lift(body[0].value, callee, callee.module, given, start, depth - 1)

    # ------------------------------------------------------------ logic: `not` pushed inwards, one entry per alternative

    def _push(self, node: ast.expr, negate: bool, decided: Decided) -> ast.expr:
        origin = getattr(node, "origin", node)
        if id(origin) in decided and not getattr(node, "inner", False):
            return ast.Constant(decided[id(origin)] != negate)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return self._push(node.operand, not negate, decided)
        if isinstance(node, ast.BoolOp):
            both = isinstance(node.op, ast.And) != negate
            return ast.BoolOp(ast.And() if both else ast.Or(), [self._push(value, negate, decided) for value in node.values])
        if isinstance(node, ast.Constant):
            return ast.Constant(bool(node.value) != negate)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)) and not getattr(node, "elts", None) and not getattr(node, "keys", None):
            return ast.Constant(negate)                     # an empty list is false
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool" and len(node.args) == 1:
            return self._push(node.args[0], negate, decided)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and negate and not isinstance(node.ops[0], _ORDER):
            return _mark(ast.Compare(node.left, [_OPPOSITE[type(node.ops[0])]()], node.comparators), origin, node)
        return _mark(ast.UnaryOp(ast.Not(), node), origin, node) if negate else node

    @staticmethod
    def _split(node: ast.expr, kind: type) -> list[ast.expr]:
        if isinstance(node, ast.BoolOp) and isinstance(node.op, kind):
            return [part for value in node.values for part in Checks._split(value, kind)]
        return [node]

    # ------------------------------------------------------------ writing

    def _term(self, node, depth: int, numbers: dict[str, int], found: "_Found") -> ast.AST:
        """The part of an expression that is shown. What lies deeper becomes a numbered variable."""
        def variable(key: str) -> ast.Name:
            return ast.Name(_token(key, numbers), ast.Load())

        if isinstance(node, ast.Name):
            ref = getattr(node, "ref", None)
            if node.id in ("self", "cls"):
                return ast.Name("self", ast.Load())
            if ref is None or ref.kind in ("local", "unknown", "module"):
                return variable(_binding_key(node))
            if ref.kind == "constant":
                found.names.append((node.id, ref))
            return ast.Name(ref.name if ref.kind == "library" else node.id, ast.Load())
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str) and len(node.value) > 120:
                return ast.Constant("#" + short_hash(node.value, 8))
            return ast.Constant(node.value)
        if not isinstance(node, ast.AST):
            return node
        locals_inside = any(isinstance(child, ast.Name) and getattr(getattr(child, "ref", None), "kind", "local") in ("local", "unknown", "module") for child in ast.walk(node))
        if locals_inside and depth <= 0:
            return variable(_plain(node))
        if isinstance(node, ast.Await):
            return self._term(node.value, depth, numbers, found)
        if isinstance(node, ast.Call):
            return self._call(node, depth, numbers, found, variable)
        if isinstance(node, ast.Attribute):
            inner = self._term(node.value, depth - 1, numbers, found)
            if isinstance(node.value, ast.Name) and (node.value.id in ("self", "cls") or getattr(getattr(node.value, "ref", None), "kind", "") in ("constant", "class")):
                found.dotted.append((node.value, node.attr))
            return ast.Attribute(inner, node.attr, ast.Load())
        if isinstance(node, (ast.Set, ast.List, ast.Tuple)) and not locals_inside and len(node.elts) > 40:
            return ast.Constant(f"#{short_hash(_plain(node), 8)} ({len(node.elts)} items)")
        step = 0 if isinstance(node, (ast.Compare, ast.BoolOp, ast.UnaryOp, ast.comprehension, ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.keyword, ast.Starred, ast.JoinedStr, ast.FormattedValue, ast.NamedExpr)) else 1
        if isinstance(node, ast.NamedExpr):
            return self._term(node.value, depth, numbers, found)
        result = copy.copy(node)
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                setattr(result, field, [self._term(item, depth - step, numbers, found) for item in value])
            elif isinstance(value, (ast.expr, ast.comprehension)):
                setattr(result, field, self._target(value, numbers) if isinstance(node, ast.comprehension) and field == "target" else self._term(value, depth - step, numbers, found))
            elif isinstance(value, ast.arguments):
                arguments = copy.copy(value)
                arguments.args = [ast.arg(_token(f"{_place(node)}:{arg.arg}", numbers)) for arg in value.args]
                arguments.defaults = []
                setattr(result, field, arguments)
        return result

    def _target(self, node: ast.expr, numbers: dict[str, int]) -> ast.expr:
        if isinstance(node, ast.Name):
            return ast.Name(_token(_binding_key(node), numbers), ast.Store())
        if isinstance(node, (ast.Tuple, ast.List)):
            return ast.Tuple([self._target(item, numbers) for item in node.elts], ast.Store())
        return node

    def _call(self, node: ast.Call, depth: int, numbers, found: "_Found", variable) -> ast.expr:
        function = node.func
        ref = getattr(function, "ref", None)
        local = ref.target if ref is not None and ref.kind == "function" else None
        if local is None and isinstance(function, ast.Attribute):
            local = self._method(function)
        if local is not None and depth < MAX_DEPTH and not _looks_at_something(node):
            return variable(_plain(node))                   # given nothing to look at, it only supplies a setting or some state
        if local is not None:                               # the object a method belongs to does not matter
            found.helpers.append(local)
            shown: ast.expr = ast.Name(local.name, ast.Load())
        elif isinstance(function, ast.Attribute):
            if depth < MAX_DEPTH and function.attr not in PURE_METHODS and function.attr not in _FOLDER_STEPS and not is_harmless("pathlib.Path." + function.attr):
                return variable(_plain(node))               # the result of some other call
            keep = isinstance(function.value, ast.Call) and _called(function.value) in _FOLDER_STEPS
            shown = ast.Attribute(self._term(function.value, max(depth - 1, 1 if keep else 0), numbers, found), function.attr, ast.Load())
        else:
            name = ref.name if ref is not None and ref.kind == "library" else getattr(function, "id", "")
            if depth < MAX_DEPTH and not is_harmless(name) and name not in BUILTINS and ref is not None and ref.kind != "class":
                return variable(_plain(node))
            shown = self._term(function, depth, numbers, found)
        args = [self._term(arg, depth - 1, numbers, found) for arg in node.args]
        return ast.Call(shown, args, [ast.keyword(keyword.arg, self._term(keyword.value, depth - 1, numbers, found)) for keyword in node.keywords])

    def _method(self, function: ast.Attribute) -> Function | None:
        if function.attr in PURE_METHODS:
            return None
        named = self.names.program.methods_named.get(function.attr, [])
        receiver = getattr(function.value, "ref", None)
        if receiver is not None and receiver.kind == "library":
            return None
        return named[0] if named and (len(named) == 1 or getattr(function.value, "id", "") in ("self", "cls")) else None

    def write(self, parts: list[ast.expr]) -> tuple[str, "_Found"]:
        """One text for conditions that must all hold, with variables numbered by first use."""
        numbers, found = {}, _Found([], [], [])
        texts = []
        for part in parts:
            try:
                texts.append(ast.unparse(normal(ast.fix_missing_locations(self._term(part, MAX_DEPTH, numbers, found)))))
            except (RecursionError, ValueError, TypeError, AttributeError):
                texts.append("unreadable_condition")
        texts.sort(key=lambda text: (_TOKEN.sub("v", text), text))
        order: dict[str, str] = {}
        text = " and ".join(f"({item})" if len(texts) > 1 and re.search(r" or | if ", item) else item for item in texts)
        text = _TOKEN.sub(lambda match: order.setdefault(match.group(1), f"v{len(order) + 1}"), text)
        return text if len(text) <= MAX_LENGTH else f"{text[:MAX_LENGTH - 40].rsplit(' ', 1)[0]} ... #{short_hash(text, 8)}", found

    def conditions(self, function: Function | None, module: Module, test: ast.expr, stops: bool, decided: Decided = {}) -> list[Condition]:
        """What makes the code stop when it stops because `test` is true (or false, with stops=False)."""
        inside = {id(node) for node in ast.walk(test)} & set(decided) if decided else ()
        key = (id(test), stops)
        if not inside and key in self._conditions:
            return self._conditions[key]
        result = []
        lifted = self._lift(test, function, module, {}, None, MAX_DEPTH)
        self._written.append(lifted)
        for option in self._split(self._push(lifted, not stops, {node: decided[node] for node in inside}), ast.Or):
            parts = [part for part in self._split(option, ast.And) if not (isinstance(part, ast.Constant) and part.value)]
            if any(isinstance(part, ast.Constant) for part in parts):
                continue                                    # one part never holds
            if not parts:
                continue                                    # always stops: not a condition
            text, found = self.write(parts)
            limits = tuple(dict.fromkeys(self._limits(found, function, module)))
            origins = tuple(dict.fromkeys(getattr(part, "origin", part) for part in parts))
            result.append(Condition(text, origins, any(_strict(part) for part in parts), tuple(dict.fromkeys(found.helpers)), limits, _bound_of(parts)))
        if not inside:
            self._conditions[key] = result
        return result

    # ------------------------------------------------------------ limits

    def _limits(self, found: "_Found", function: Function | None, module: Module) -> Iterable[tuple[str, str]]:
        for name, ref in found.names:
            value = self.constant_text(ref.target, ref.name)
            if value is not None:
                yield name, value
        for owner, attr in found.dotted:
            value = self._attribute_text(owner, attr, function)
            if value is not None:
                yield f"{'self' if owner.id in ('self', 'cls') else owner.id}.{attr}", value

    def constant_text(self, module: Module, name: str) -> str | None:
        """Value of a module constant as text. None: not a setting, for example a lock or a client object."""
        statements = module.touched.get(name, ())
        values = [statement.value for statement in statements if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None]
        if not values:
            return "<configured: set in several places>" if statements else None
        if len(statements) > 1 or name in module.writers:
            texts = [text for value in values if (text := self.value_text(value, module)) is not None]
            joined = " | ".join(dict.fromkeys([*texts, *(short_hash(ast.unparse(statement), 8) for statement in statements if not isinstance(statement, (ast.Assign, ast.AnnAssign)))]))
            return f"<configured: {joined}>" if joined else None
        return self.value_text(values[0], module)

    def value_text(self, value: ast.expr, module: Module, owner: Function | None = None, depth: int = 4) -> str | None:
        folded = self._fold(value, module, owner, depth)
        if isinstance(folded, ast.Constant):
            return None if folded.value is None else _short_value(repr(folded.value))
        text = _short_value(ast.unparse(normal(folded)))
        kinds = self._value_kind(folded, value, module, owner)
        return None if kinds == "object" else f"<configured: {text}>" if kinds == "configured" else text

    def _value_kind(self, node: ast.expr, value: ast.expr, module: Module, owner: Function | None) -> str:
        """literal, configured (decided by the environment, a file or the caller), or object."""
        if any(isinstance(child, (ast.Name, ast.Attribute)) and last_name(child).rpartition(".")[2] in ("environ", "getenv", "argv") for child in ast.walk(node)):
            return "configured"
        if isinstance(node, ast.Call):
            name = last_name(node).rpartition(".")[2]
            if name not in _PURE_VALUE_CALLS:
                return "object" if name[:1].isupper() else "configured"
        for child in ast.walk(value):                       # entries of a table built by functions of this code are written in the code
            if isinstance(child, ast.Call) and last_name(child).rpartition(".")[2] not in _PURE_VALUE_CALLS and self.names.dotted(child.func, owner, module).kind not in ("function", "class", "builtin"):
                return "configured"
        return "literal"

    def _fold(self, node: ast.expr, module: Module, owner: Function | None, depth: int) -> ast.expr:
        """Write out other constants, so that `5 * MB` shows its value."""
        if isinstance(node, (ast.Name, ast.Attribute)) and depth > 0:
            ref = self.names.dotted(node, owner, module)
            if ref.kind == "constant":
                values = [statement.value for statement in ref.target.touched.get(ref.name, ()) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None]
                if len(values) == 1 and len(ref.target.touched[ref.name]) == 1 and sum(1 for _ in ast.walk(values[0])) < 400:
                    return self._fold(values[0], ref.target, None, depth - 1)
            if ref.kind == "library":
                return ast.Name(ref.name, ast.Load())
            return node
        if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple)) and sum(1 for _ in ast.walk(node)) > 3_000:
            return node
        result = copy.copy(node)
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.expr):
                setattr(result, field, self._fold(value, module, owner, depth))
            elif isinstance(value, list):
                setattr(result, field, [self._fold(item, module, owner, depth) if isinstance(item, ast.expr) else
                                        ast.keyword(item.arg, self._fold(item.value, module, owner, depth)) if isinstance(item, ast.keyword) else item for item in value])
        return result

    def _attribute_text(self, owner: ast.Name, attr: str, function: Function | None) -> str | None:
        """Value of `self.limit`, `Config.LIMIT` or `settings.limit` where the code sets it."""
        ref, cls = getattr(owner, "ref", None), None
        if owner.id in ("self", "cls"):
            cls = self.digests.owner(function) if function else None
        elif ref is not None and ref.kind == "class":
            cls = ref.target
        elif ref is not None and ref.kind == "constant":
            values = [statement.value for statement in ref.target.touched.get(ref.name, ()) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and isinstance(statement.value, ast.Call)]
            made = [self.names.dotted(value.func, None, ref.target) for value in values]
            cls = next((item.target for item in made if item.kind == "class"), None)
            if cls is None:
                return None
        return self.attribute_text(cls, attr, plain=owner.id != "self" and ref is not None and ref.kind == "class") if cls else None

    def attribute_text(self, cls: Class, attr: str, plain: bool = False) -> str | None:
        ancestry, libraries = self.names.ancestry(cls)
        for current in ancestry:
            for method in current.writers.get(attr, ())[:1]:
                values = [node.value for node in ast.walk(method.node) if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
                          and any(isinstance(target, ast.Attribute) and target.attr == attr for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
                if len(values) != 1:
                    return None
                text = self.value_text(values[0], current.module, method)
                parameter = isinstance(values[0], ast.Name) and next((arg for arg in method.parameters if arg.arg == values[0].id), None)
                if parameter:
                    spec = method.node.args
                    defaults = dict(zip(reversed([arg.arg for arg in [*spec.posonlyargs, *spec.args]]), reversed(spec.defaults)))
                    defaults.update({arg.arg: item for arg, item in zip(spec.kwonlyargs, spec.kw_defaults) if item is not None})
                    default = self.value_text(defaults[parameter.arg], current.module) if parameter.arg in defaults else None
                    return f"<configured: {default or 'by the caller'}>"
                return text if text is None or text.startswith("<configured") or plain else f"<configured: {text}>" if libraries else text
            if attr in current.values:
                text = self.value_text(current.values[attr][-1], current.module)
                return text if text is None or plain or not libraries or text.startswith("<configured") else f"<configured: {text}>"
        return None

    # ------------------------------------------------------------ all checks of one function

    def facts(self, function: Function, decided: Decided = {}) -> tuple[list[Fact], list[str]]:
        """Every condition that stops something in a function, as often as it occurs, and its raising handlers."""
        key = (function, tuple(sorted(decided.items())))
        if key not in self._facts:
            found: list[Fact] = []
            others: list[str] = []
            self._statements(self.digests.pruned(function, decided), function, decided, found, others)
            self._facts[key] = found, others
        return self._facts[key]

    def _stops(self, function: Function, test: ast.expr, stops: bool, decided: Decided, ending_: str) -> list[Fact]:
        return [Fact(condition, ending_) for condition in self.conditions(function, function.module, test, stops, decided)]

    def _statements(self, statements: list[ast.stmt], function: Function, decided: Decided, found: list[Fact], others: list[str]) -> None:
        for statement in statements:
            if isinstance(statement, (*FUNCTIONS, ast.ClassDef)):
                continue
            if isinstance(statement, ast.If):
                body, orelse = ending(statement.body), ending(statement.orelse)
                if body and not (orelse == "raise" and body != "raise"):
                    found += self._stops(function, statement.test, True, decided, body)
                elif orelse:
                    found += self._stops(function, statement.test, False, decided, orelse)
            elif isinstance(statement, ast.Assert):
                found += self._stops(function, statement.test, False, decided, "raise")
            for handler in getattr(statement, "handlers", ()):
                if any(isinstance(node, ast.Raise) for node in _shallow(handler.body)):
                    others.append("except:" + _types(handler.type))
                self._statements(handler.body, function, decided, found, others)
            for field, value in ast.iter_fields(statement):
                if field in ("body", "orelse", "finalbody"):
                    if isinstance(value, list):
                        self._statements(value, function, decided, found, others)
                elif field != "handlers":
                    self._expressions(value, statement, function, decided, found)

    def _expressions(self, value, statement: ast.stmt, function: Function, decided: Decided, found: list[Fact]) -> None:
        """Filters in comprehensions, results chosen by a condition, and folder tests that raise by themselves."""
        stack = [item for item in (value if isinstance(value, list) else [value]) if isinstance(item, ast.AST)]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Lambda):
                continue
            if isinstance(node, ast.comprehension):
                for test in node.ifs:
                    found += self._stops(function, test, False, decided, "skip")
            elif isinstance(node, ast.IfExp) and isinstance(statement, ast.Return) and _is_error(node.body) != _is_error(node.orelse):
                found += self._stops(function, node.test, _is_error(node.body), decided, "return")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "relative_to" and node.args and not self.swallowed(node, function):
                found += self._stops(function, inside_test(node), False, decided, "raise")
            stack.extend(ast.iter_child_nodes(node))

    def swallowed(self, call: ast.Call, function: Function) -> bool:
        """Is an error of this call caught without stopping?"""
        def search(statements: list[ast.stmt], caught: bool) -> bool | None:
            for statement in statements:
                if isinstance(statement, (*FUNCTIONS, ast.ClassDef)) or not any(node is call for node in ast.walk(statement)):
                    continue
                for field in ("body", "orelse", "finalbody"):
                    block = getattr(statement, field, None)
                    if isinstance(block, list):
                        quiet = field == "body" and any(_types(handler.type) in ("", "ValueError", "Exception", "BaseException") or "ValueError" in _types(handler.type)
                                                        for handler in getattr(statement, "handlers", ()) if ending(handler.body) is None)
                        result = search(block, caught or quiet)
                        if result is not None:
                            return result
                for handler in getattr(statement, "handlers", ()):
                    result = search(handler.body, caught)
                    if result is not None:
                        return result
                return caught
            return None
        return bool(search(function.body, False))


class _Found(NamedTuple):
    names: list[tuple[str, Ref]]
    dotted: list[tuple[ast.Name, str]]
    helpers: list[Function]


def _looks_at_something(call: ast.Call) -> bool:
    """Does the call receive a value, rather than nothing or only literals?"""
    return any(isinstance(node, ast.Name) and getattr(getattr(node, "ref", None), "kind", "local") in ("local", "unknown")
               for part in (*call.args, *(keyword.value for keyword in call.keywords)) for node in ast.walk(part))


def inside_test(call: ast.Call) -> ast.expr:
    """`x.relative_to(folder)` raises when x lies outside: the same test as `x.is_relative_to(folder)`."""
    if not hasattr(call, "as_test"):
        call.as_test = ast.copy_location(ast.Call(ast.copy_location(ast.Attribute(call.func.value, "is_relative_to", ast.Load()), call), call.args[:1], []), call)
    return call.as_test


def _shallow(statements: list[ast.stmt]):
    for statement in statements:
        yield statement
        if not isinstance(statement, (*FUNCTIONS, ast.ClassDef)):
            for field in ("body", "orelse", "finalbody"):
                yield from _shallow(getattr(statement, field, None) or [])


def _types(node: ast.expr | None) -> str:
    items = node.elts if isinstance(node, ast.Tuple) else [node] if node is not None else []
    return ", ".join(sorted(last_name(item) or "?" for item in items))


_ERROR_WORDS = re.compile(r"\b(error|denied|not allowed|invalid|forbidden|refus|fail|unauthori[sz]ed|blocked|not permitted|outside)", re.I)


def _is_error(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return node.value is None or node.value is False or (isinstance(node.value, str) and _ERROR_WORDS.search(node.value) is not None)
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.Constant) and _ERROR_WORDS.search(str(part.value)) for part in node.values)
    if isinstance(node, ast.Dict):
        return any(isinstance(key, ast.Constant) and key.value in ("error", "isError") for key in node.keys)
    return isinstance(node, ast.Call) and "error" in last_name(node).lower()


def _plain(node: ast.AST) -> str:
    try:
        return ast.dump(node)
    except RecursionError:
        return "too deep to show"


def _short_value(text: str) -> str:
    return text if len(text) <= MAX_VALUE else f"'#{short_hash(text, 12)} ({len(text)} characters)'"


_PURE_VALUE_CALLS = frozenset("frozenset set tuple list dict range Path PurePath compile timedelta date datetime Decimal Fraction str int float len sorted resolve expanduser absolute "
                              "ip_network IPv4Network IPv6Network ip_address MappingProxyType getLogger join strip lower upper split replace encode".split())


def _strict(node: ast.expr) -> bool:
    """False for tests that only ask whether a value is there, what type it has or whether a file exists."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _strict(node.operand)
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.NamedExpr)):
        return False
    if isinstance(node, ast.Compare):
        right = node.comparators[0]
        if isinstance(right, ast.Constant) and (right.value in (None, "", True, False) or (right.value in (0, 1) and isinstance(node.left, ast.Call) and _called(node.left) == "len")):
            return False
        return True
    if isinstance(node, ast.Call):
        return _called(node) not in _PRESENCE
    return True


def _bound_of(parts: list[ast.expr]) -> tuple | None:
    """A folder test or a list of allowed values that a proxy could apply too."""
    if len(parts) > 1 and all(isinstance(part, ast.Compare) and isinstance(part.ops[0], (ast.NotEq, ast.NotIn)) for part in parts):
        folder = next((_bound_of([part]) for part in parts if (_bound_of([part]) or ("",))[0] == "folder"), None)
        if folder:                                          # `x != folder and folder not in x.parents`
            return folder
        if len({_plain(part.left) for part in parts}) == 1 and all(isinstance(part.ops[0], ast.NotEq) and isinstance(part.comparators[0], ast.Constant) for part in parts):
            return "values", getattr(parts[0].left, "origin", parts[0].left), ast.Tuple([part.comparators[0] for part in parts], ast.Load())
    if len(parts) != 1:
        return None
    node = parts[0]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Call) and isinstance(node.operand.func, ast.Attribute) and node.operand.args:
        call = node.operand
        if call.func.attr == "is_relative_to":
            return "folder", call.func.value, call.args[0]
        if call.func.attr == "startswith" and not isinstance(call.args[0], ast.Constant):
            return "folder", call.func.value, call.args[0]
        if call.func.attr == "startswith" and isinstance(call.args[0], ast.Constant) and str(call.args[0].value).startswith(("/", "~")):
            return "folder", call.func.value, call.args[0]
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right = node.left, node.comparators[0]
        if isinstance(node.ops[0], ast.NotIn):
            if isinstance(right, ast.Attribute) and right.attr == "parents":
                return "folder", right.value, left
            return "values", left, right
        if isinstance(node.ops[0], ast.NotEq):
            for one, other in ((left, right), (right, left)):
                if isinstance(one, ast.Call) and _called(one) in ("commonpath", "commonprefix") and one.args and isinstance(one.args[0], (ast.List, ast.Tuple)):
                    wanted = _plain_key(other)
                    tested = next((item for item in one.args[0].elts if _plain_key(item) != wanted), None)
                    if tested is not None:
                        return "folder", tested, other
            if isinstance(right, ast.Constant) and isinstance(right.value, str):
                return "values", left, ast.Tuple([right], ast.Load())
    return None


def _plain_key(node: ast.expr) -> str:
    while isinstance(node, ast.Call) and len(node.args) == 1 and _called(node) in ("str", "fspath"):
        node = node.args[0]
    return _plain(node)


def listed(entries: Iterable[str], presence: set[str], helpers: Iterable[str], limits: dict[str, str]) -> list[str]:
    """The checks of a whole tool. `entries` are the conditions with repetitions; a restriction that occurs again is counted."""
    counts = Counter(entries)
    result = set(counts) | {f"helper:{name}" for name in helpers} | {f"limit:{name} = {value}" for name, value in limits.items()}
    # Tests for a missing value stand everywhere; only a second copy of a real restriction is worth telling.
    result |= {f"repeated:{entry.partition(':')[2]} x{number}" for entry, count in counts.items() if entry.startswith("if:") and entry not in presence for number in range(2, count + 1)}
    return sorted(result)
