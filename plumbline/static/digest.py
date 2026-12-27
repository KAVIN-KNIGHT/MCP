"""Digests of code that ignore how it is written and notice what it does.

Names of local variables, layout, comments, docstrings, type hints, imports and log messages do not count.
A slice leaves out branches that cannot run: `if False`, code after `return`, and branches that serve another tool.
"""
import ast
import copy
import hashlib
import re
from typing import Mapping

from plumbline.static.library import is_harmless, reaches_out
from plumbline.static.names import Names, Ref
from plumbline.static.source import FUNCTIONS, Class, Function, Module, last_name, own_nodes, root_name

LOG_METHODS = frozenset("debug info warning warn error exception critical log trace success notice report_progress".split())
REGISTERS = ("tool", "resource", "prompt", "call_tool", "list_tools", "list_resources", "read_resource", "list_prompts", "get_prompt")
Decided = Mapping[int, bool]            # id of a test -> its outcome for the tool being looked at


def short_hash(text: str, size: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:size]


# ---------------------------------------------------------------- slices

def truth(test: ast.expr, decided: Decided) -> bool | None:
    """Outcome of a condition that does not depend on anything unknown."""
    if id(test) in decided:
        return decided[id(test)]
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = truth(test.operand, decided)
        return None if inner is None else not inner
    if isinstance(test, ast.BoolOp):
        outcomes = [truth(value, decided) for value in test.values]
        stop = isinstance(test.op, ast.Or)
        return stop if stop in outcomes else None if None in outcomes else not stop
    return None


def ending(statements: list[ast.stmt]) -> str | None:
    """How a block always ends: "raise", "return" or "skip" (continue and break). None: it may run on."""
    last = statements[-1] if statements else None
    if isinstance(last, ast.Raise):
        return "raise"
    if isinstance(last, ast.Return):
        return "return"
    if isinstance(last, (ast.Continue, ast.Break)):
        return "skip"
    if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call):
        name = ast.unparse(last.value.func) if isinstance(last.value.func, (ast.Name, ast.Attribute)) else ""
        return "raise" if name in ("sys.exit", "exit", "quit", "os._exit", "os.abort") else None
    if isinstance(last, ast.If):
        ends = {ending(last.body), ending(last.orelse)}
        return None if None in ends else ends.pop() if len(ends) == 1 else "return"
    if isinstance(last, (ast.With, ast.AsyncWith)):
        return ending(last.body)
    if isinstance(last, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        if last.finalbody and ending(last.finalbody):
            return ending(last.finalbody)
        ends = {ending(last.orelse or last.body), *(ending(handler.body) for handler in last.handlers)}
        return None if None in ends else ends.pop() if len(ends) == 1 else "return"
    return None


def prune(statements: list[ast.stmt], decided: Decided) -> list[ast.stmt]:
    """The statements that can run. Unchanged statements are the original nodes."""
    kept: list[ast.stmt] = []
    for statement in statements:
        if isinstance(statement, ast.If):
            outcome = truth(statement.test, decided)
            if outcome is not None:
                kept.extend(prune(statement.body if outcome else statement.orelse, decided))
            else:
                kept.append(_with_blocks(statement, decided))
        elif isinstance(statement, ast.While) and truth(statement.test, decided) is False:
            kept.extend(prune(statement.orelse, decided))
        elif isinstance(statement, (*FUNCTIONS, ast.ClassDef)):
            kept.append(statement)
        elif hasattr(statement, "body"):
            kept.append(_with_blocks(statement, decided))
        else:
            kept.append(statement)
        if kept and ending(kept[-1:]) is not None:
            break
    return kept


def _with_blocks(statement: ast.stmt, decided: Decided) -> ast.stmt:
    changed = {}
    for field in ("body", "orelse", "finalbody"):
        block = getattr(statement, field, None)
        if block:
            after = prune(block, decided)
            if len(after) != len(block) or any(one is not two for one, two in zip(after, block)):
                changed[field] = after
    handlers = []
    for handler in getattr(statement, "handlers", ()):
        after = prune(handler.body, decided)
        if len(after) != len(handler.body) or any(one is not two for one, two in zip(after, handler.body)):
            handler = ast.copy_location(ast.ExceptHandler(handler.type, handler.name, after), handler)
            changed["handlers"] = True
        handlers.append(handler)
    if not changed:
        return statement
    result = copy.copy(statement)
    if "handlers" in changed:
        changed["handlers"] = handlers
    for field, value in changed.items():
        setattr(result, field, value or [ast.copy_location(ast.Pass(), statement)] if field == "body" else value)
    return result


def without_docstring(statements: list[ast.stmt]) -> list[ast.stmt]:
    first = statements[0] if statements else None
    return statements[1:] if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str) else statements


def is_log(statement: ast.stmt) -> bool:
    """A statement that only reports: logger.info(...), print(...), await ctx.info(...), warnings.warn(...)."""
    call = statement.value if isinstance(statement, ast.Expr) else None
    call = call.value if isinstance(call, ast.Await) else call
    if not isinstance(call, ast.Call):
        return False
    if isinstance(call.func, ast.Name):
        return call.func.id == "print"
    if not isinstance(call.func, ast.Attribute):
        return False
    receiver = last_name(call.func.value).lower()
    if call.func.attr in LOG_METHODS and ("log" in receiver or receiver in ("ctx", "context")):
        return True
    return (call.func.attr, root_name(call.func)) in (("warn", "warnings"), ("print_exc", "traceback"), ("write", "sys"), ("flush", "sys"))


# ---------------------------------------------------------------- normal form

def _number(value) -> ast.Constant:
    if isinstance(value, int) and value.bit_length() > 4_096:
        raise OverflowError("too long to write out")
    return ast.Constant(value)


class _Normal(ast.NodeTransformer):
    """Small rewrites that keep the meaning: arithmetic done, lists in membership tests sorted."""

    def visit_BinOp(self, node: ast.BinOp):
        self.generic_visit(node)
        if isinstance(node.left, ast.Constant) and isinstance(node.right, ast.Constant) and type(node.left.value) in (int, float) and type(node.right.value) in (int, float):
            left, right = node.left.value, node.right.value
            try:
                if isinstance(node.op, ast.Mult) and abs(left) < 1e18 and abs(right) < 1e18:
                    return _number(left * right)
                if isinstance(node.op, ast.Add):
                    return _number(left + right)
                if isinstance(node.op, ast.Sub):
                    return _number(left - right)
                if isinstance(node.op, ast.Pow) and 0 <= right <= 64 and abs(left) <= 1024:
                    return _number(left ** right)
                if isinstance(node.op, ast.LShift) and 0 <= right <= 64 and isinstance(left, int):
                    return _number(left << right)
            except (ArithmeticError, TypeError, ValueError):
                pass
        return node

    def visit_BoolOp(self, node: ast.BoolOp):
        """Drop parts that are fixed: `x and True` is x."""
        self.generic_visit(node)
        decisive = isinstance(node.op, ast.Or)
        parts = [part for part in node.values if not (isinstance(part, ast.Constant) and bool(part.value) is not decisive)]
        fixed = next((part for part in parts if isinstance(part, ast.Constant)), None)
        if fixed is not None or not parts:
            return ast.Constant(decisive if fixed is not None else not decisive)
        return parts[0] if len(parts) == 1 else ast.BoolOp(node.op, parts)

    def visit_Compare(self, node: ast.Compare):
        self.generic_visit(node)
        if len(node.ops) == 1 and isinstance(node.left, ast.Constant) and isinstance(node.comparators[0], ast.Constant) and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            return ast.Constant((node.left.value == node.comparators[0].value) is isinstance(node.ops[0], ast.Eq))
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            right = node.comparators[0]
            if isinstance(right, ast.Call) and isinstance(right.func, ast.Name) and right.func.id in ("frozenset", "set", "tuple", "list") and len(right.args) == 1:
                right = right.args[0]
            if isinstance(right, (ast.List, ast.Tuple, ast.Set)) and right.elts and all(isinstance(item, ast.Constant) for item in right.elts):
                items = {ast.unparse(item): item for item in right.elts}
                node.comparators = [ast.Set([items[text] for text in sorted(items)])]
        return node


def normal(node: ast.AST) -> ast.AST:
    return _Normal().visit(node)


def _arithmetic(node: ast.expr) -> bool:
    """A sum of numbers such as 5 * 1024."""
    return all(isinstance(child, (ast.BinOp, ast.operator)) or (isinstance(child, ast.Constant) and type(child.value) in (int, float)) for child in ast.walk(node))


# A version number and nothing else. Four numbers can be an address.
_VERSION_NAME = re.compile(r"(^|_)version(_|$)", re.I)
_VERSION = re.compile(r"v?\d+\.\d+(\.\d+)?([-+._]?(a|b|rc|alpha|beta|dev|post|pre)[-.]?\d*)*", re.I)


class _Writer:
    """Writes code in a form where only its meaning shows. Local variables are numbered in order of appearance."""
    releases = False                    # write version numbers out

    def __init__(self, digests: "Digests", function: Function | None, module: Module, decided: Decided, deep: bool):
        self.digests, self.function, self.module, self.decided, self.deep = digests, function, module, decided, deep
        self.used = 0                   # inside a condition or a call that reaches out, where a version number may decide something
        self.passed = 0                 # inside another call: it may, unless it goes under a name such as `version`
        self.numbers: dict[str, int] = {}
        self.out: list[str] = []
        self.called: list[Function] = []

    def text(self) -> str:
        return " ".join(self.out)

    def local(self, name: str) -> None:
        self.out.append(f"${self.numbers.setdefault(name, len(self.numbers))}")

    def reference(self, ref) -> bool:
        """Writes something defined elsewhere; False when it is not known."""
        if ref.kind == "function":
            self.called.append(ref.target)
            self.out.append("fn:" + self.digests.shape(ref.target) if self.deep else ref.name)
        elif ref.kind == "class":
            self.out.append("class" if self.deep else ref.name)
        elif ref.kind == "constant":
            self.out.append("const:" + self.digests.constant(ref.target, ref.name) if self.deep else ref.name)
        elif ref.kind in ("library", "builtin"):
            self.out.append(ref.name)
        else:
            return False
        return True

    def block(self, statements: list[ast.stmt]) -> None:
        for statement in statements:
            self.statement(statement)

    def statement(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass, ast.Global, ast.Nonlocal)):
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return
        if is_log(node):
            for child in ast.walk(node.value):              # a call inside a log message still runs
                if isinstance(child, ast.Call) and isinstance(child.func, (ast.Name, ast.Attribute)) and self.digests.names.dotted(child.func, self.function, self.module).kind == "function":
                    self.expression(child)
            return
        if isinstance(node, FUNCTIONS):
            self.out.append("def")
            self.local(node.name)
            return
        if isinstance(node, ast.ClassDef):
            self.out.append("class")
            self.local(node.name)
            return
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                self.out.append("Assign")
                self.expression(node.target)
                self.expression(node.value)
            return
        if isinstance(node, ast.Raise) and self.deep:       # which error is raised, and its wording, is not part of a check
            self.out.append("raise")
            return
        self.out.append(type(node).__name__)
        self.fields(node)
        self.out.append(";")

    def fields(self, node: ast.AST) -> None:
        for name, value in ast.iter_fields(node):
            if name in ("type_comment", "ctx", "kind", "returns", "annotation"):
                continue
            if isinstance(value, list):
                self.out.append("[")
                for position, item in enumerate(value):
                    self.named(node.keys[position] if isinstance(node, ast.Dict) and name == "values" else None, item)
                self.out.append("]")
            elif isinstance(node, ast.keyword) and name == "value":
                self.named(node.arg, value)
            elif isinstance(value, ast.AST):
                self.used += name == "test"
                self.item(value)
                self.used -= name == "test"
            elif isinstance(node, ast.ExceptHandler) and name == "name" and value:
                self.local(value)
            elif value is not None:
                self.out.append(str(value))

    def named(self, name, value) -> None:
        """A value that is passed or stored under a name."""
        name = name.value if isinstance(name, ast.Constant) else name
        if isinstance(name, str) and _VERSION_NAME.search(name) and isinstance(value, ast.Constant) and _VERSION.fullmatch(str(value.value)) and not (self.used or self.releases):
            self.out.append("a version number")
        else:
            self.item(value)

    def item(self, value) -> None:
        if isinstance(value, ast.stmt):
            self.statement(value)
        elif isinstance(value, ast.expr):
            self.expression(value)
        elif isinstance(value, ast.AST):
            self.out.append(type(value).__name__)
            self.fields(value)
        elif value is not None:
            self.out.append(str(value))

    def expression(self, node: ast.expr) -> None:
        if id(node) in self.decided:
            self.out.append(str(self.decided[id(node)]))
        elif isinstance(node, ast.Constant):
            release = isinstance(node.value, str) and not (self.deep or self.used or self.passed or self.releases) and _VERSION.fullmatch(node.value)
            self.out.append("a version number" if release else f"{type(node.value).__name__}:{node.value!r}")
        elif isinstance(node, ast.BinOp) and isinstance(folded := normal(copy.deepcopy(node)) if _arithmetic(node) else node, ast.Constant):
            self.expression(folded)
        elif isinstance(node, ast.Set) and all(isinstance(item, ast.Constant) for item in node.elts):
            self.out.append("Set " + " ".join(sorted(f"{type(item.value).__name__}:{item.value!r}" for item in node.elts)))
        elif isinstance(node, ast.Name):
            ref = self.digests.names.resolve(node.id, self.function, self.module)
            if ref.kind == "local" or not self.reference(ref):
                self.local(node.id)
        elif isinstance(node, ast.Attribute):
            ref = self.digests.names.dotted(node, self.function, self.module)
            owner = self.digests.owner(self.function) if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and self.function else None
            if owner and (method := self.digests.names.method(owner, node.attr)):
                ref = Ref("function", method, "self." + node.attr)
            if not self.reference(ref):
                self.expression(node.value)
                self.out.append("." + node.attr)
        else:
            decides, passes = self._care(node)
            self.used += decides
            self.passed += passes
            self.out.append(type(node).__name__ + "(")
            self.fields(node)
            self.out.append(")")
            self.used -= decides
            self.passed -= passes

    def _care(self, node: ast.expr) -> tuple[bool, bool]:
        """Can a version number in here decide something, or could it be handed to code that decides? What json.dumps, dict
        and the like get only ends up in their result."""
        if not isinstance(node, ast.Call):
            return isinstance(node, ast.Compare), False
        ref = self.digests.names.dotted(node.func, self.function, self.module)
        if ref.kind in ("library", "builtin"):
            return reaches_out(ref.name), not is_harmless(ref.name)
        return False, True


def token(kind: str, key: str, name: str = "") -> str:
    """Stands for a name of the scanned code in a text whose names are numbered later: the same thing, the same token."""
    return f"\x01{kind} {key} {name}\x02"


TOKEN = re.compile("\x01[^\x02]*\x02")


def numbered(text: str) -> str:
    """Names replaced by numbers in order of appearance, so that consistent renaming changes nothing."""
    numbers: dict[str, str] = {}
    return TOKEN.sub(lambda match: numbers.setdefault(match.group(), f"#{len(numbers)}"), text)


class Exact(_Writer):
    """Writes code with its literals, and a token for each name that the scanned code gives."""

    def local(self, name: str) -> None:
        scope = self.function
        while scope is not None and name not in scope.scope[0]:
            scope = scope.outer
        self.out.append(token("variable", scope.key if scope is not None else self.module.name, name))

    def reference(self, ref) -> bool:
        if ref.kind in ("function", "class"):
            self.out.append(token(ref.kind, ref.target.key))
        elif ref.kind == "constant":
            self.out.append(token("variable", ref.target.name, ref.name))
        else:
            return super().reference(ref)
        return True

    def expression(self, node: ast.expr) -> None:
        """What a constructor gets is left out: it is compared where an attribute of the object is read."""
        if isinstance(node, ast.Call) and node.args + node.keywords:
            ref = self.digests.names.dotted(node.func, self.function, self.module)
            if ref.kind == "class" and self.digests.names.plain(ref.target):
                self.reference(ref)
                self.out.append("(...)")
                return
        super().expression(node)


class Digests:
    def __init__(self, names: Names):
        self.names = names
        self._own: dict[tuple, str] = {}
        self._shape: dict[Function, str] = {}
        self._deep: dict[Function, tuple[str, tuple[Function, ...]]] = {}
        self._helper: dict[Function, str] = {}
        self._constant: dict[tuple[str, str], str] = {}
        self._pruned: dict[tuple, list[ast.stmt]] = {}

    def pruned(self, function: Function, decided: Decided = {}) -> list[ast.stmt]:
        key = (function, tuple(sorted(decided.items())))
        if key not in self._pruned:
            self._pruned[key] = prune(without_docstring(function.body), decided)
        return self._pruned[key]

    def _write(self, function: Function, decided: Decided, deep: bool) -> _Writer:
        writer = _Writer(self, function, function.module, decided, deep)
        spec = function.node.args
        for arg in [*function.parameters, spec.vararg, spec.kwarg]:
            if arg is not None:
                writer.local(arg.arg)
        for default in [*spec.defaults, *(item for item in spec.kw_defaults if item is not None)]:
            if isinstance(default, ast.Call) and last_name(default) in ("Field", "Query", "Body", "Path"):
                default = next((keyword.value for keyword in default.keywords if keyword.arg == "default"), default.args[0] if default.args else ast.Constant(None))
            writer.expression(default)
        for decorator in function.decorators:
            if last_name(decorator) not in REGISTERS and not last_name(decorator).endswith("tool"):
                writer.out.append("@")
                writer.expression(decorator)
        writer.block(self.pruned(function, decided))
        return writer

    def own(self, function: Function, decided: Decided = {}) -> str:
        """Digest of one function's own code, for example to see whether anything a tool can reach has changed."""
        key = (function, tuple(sorted(decided.items())))
        if key not in self._own:
            self._own[key] = short_hash(self._write(function, decided, False).text(), 16)
        return self._own[key]

    def shape(self, function: Function) -> str:
        """Digest of a function in which other local functions are only marked, so that it cannot recurse."""
        if function not in self._shape:
            self._shape[function] = "?"
            self._shape[function] = short_hash(self._write(function, {}, False).text(), 8) if function.is_lambda else self._shape_of(function)
        return self._shape[function]

    def _shape_of(self, function: Function) -> str:
        writer = _Writer(self, function, function.module, {}, False)
        writer.reference = lambda ref: writer.out.append("fn" if ref.kind == "function" else "class" if ref.kind == "class" else ref.name) or ref.kind in ("function", "class", "constant", "library", "builtin")
        writer.block(self.pruned(function))
        return short_hash(writer.text(), 8)

    def helper(self, function: Function) -> str:
        """Digest of a check function with everything it calls and every constant it uses. Function names do not count."""
        if function not in self._helper:
            seen, queue = {function}, [function]
            while queue:
                for called in self.deep(queue.pop())[1]:
                    if called not in seen and len(seen) < 200:
                        seen.add(called)
                        queue.append(called)
            rest = sorted(self.deep(item)[0] for item in seen if item is not function)
            self._helper[function] = short_hash(" ".join([self.deep(function)[0], *rest]), 8)
        return self._helper[function]

    def deep(self, function: Function) -> tuple[str, tuple[Function, ...]]:
        if function not in self._deep:
            writer = self._write(function, {}, True)
            called = dict.fromkeys(writer.called)
            for node in own_nodes(function.node):           # functions defined inside
                if isinstance(node, FUNCTIONS) and node is not function.node:
                    inner = self.names.program.functions.get(f"{function.key}.{node.name}")
                    called.update({inner: None} if inner else {})
            called.pop(function, None)
            self._deep[function] = short_hash(writer.text(), 16), tuple(called)
        return self._deep[function]

    @staticmethod
    def owner(function: Function) -> Class | None:
        while function is not None and function.owner is None:
            function = function.outer
        return function.owner if function else None

    def constant(self, module: Module, name: str) -> str:
        """Digest of the statements that give a module constant its value."""
        key = (module.name, name)
        if key not in self._constant:
            self._constant[key] = name                      # a constant built from itself
            writer = _Writer(self, None, module, {}, False)
            writer.used = 1
            for statement in module.touched.get(name, ()):
                if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr)):
                    writer.item(statement.value if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None else statement)
            self._constant[key] = short_hash(writer.text(), 8)
        return self._constant[key]

    def statements(self, module: Module, statements: list[ast.stmt]) -> str:
        writer = _Writer(self, None, module, {}, False)
        writer.block(statements)
        return short_hash(writer.text(), 16) if writer.out else ""
