"""Standard form of the conditions and values found in check identities.

Two versions may write one condition differently: an `or` split into two ifs, `10 < n` for `n > 10`, a number moved
into a constant. Comparing a standard form keeps such a refactor from looking like a removed check. Only rewrites that
keep the meaning are made. Text that is not a Python expression has no standard form and is compared as it is.
"""
import ast
import copy
import hashlib
import io
import operator
import re
import tokenize
import warnings
from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping

LOCAL = re.compile(r"(?:v\d+|ARG_\w+)")          # variables, already renamed by the scanner
MAX_TEXT, MAX_DEPTH, MAX_BITS = 20_000, 60, 4_096   # the scanned code decides these texts, so they may be hostile
CACHE = 1 << 16

_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
               ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow, ast.LShift: operator.lshift}
_MIRROR = {ast.Lt: ast.Gt, ast.Gt: ast.Lt, ast.LtE: ast.GtE, ast.GtE: ast.LtE, ast.Eq: ast.Eq, ast.NotEq: ast.NotEq}
_OPPOSITE = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
             ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
_ORDER = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_WRAPPERS = ("frozenset", "set", "tuple", "list")


def _has_comment(text: str) -> bool:
    """Python would leave a comment out without a word. The scanner shortens long texts to "... #digest"."""
    try:
        return any(token.type == tokenize.COMMENT for token in tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, ValueError):
        return True


def parse(text: str) -> ast.expr | None:
    """The expression, or None when any part of the text could not be compared by looking at the expression."""
    if not text or len(text) > MAX_TEXT or ("#" in text and _has_comment(text)):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)       # about the scanned code, not about ours
            node = ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    level, depth = [node], 0
    while level and depth <= MAX_DEPTH:
        if any(isinstance(item, ast.Constant) and _too_big(item.value) for item in level):
            return None                                          # Python refuses to write such a number down again
        level, depth = [child for item in level for child in ast.iter_child_nodes(item)], depth + 1
    return None if level else node


def _too_big(value: object) -> bool:
    return isinstance(value, int) and value.bit_length() > MAX_BITS


def is_local(name: str) -> bool:
    return LOCAL.fullmatch(name) is not None


# ---------------------------------------------------------------- values

def number(node: ast.expr | None) -> int | float | None:
    """Value of a number, including simple arithmetic such as 5 * 1024 * 1024."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, (int, float)) and not isinstance(node.value, bool) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = number(node.operand)
        return None if value is None else -value
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
        left, right = number(node.left), number(node.right)
        if left is None or right is None or (isinstance(node.op, (ast.Pow, ast.LShift)) and not 0 <= right <= 128):
            return None
        try:
            value = _ARITHMETIC[type(node.op)](left, right)
        except (ArithmeticError, TypeError, ValueError):
            return None
        return None if _too_big(value) else value                # stops here: ((9**128)**128)**128 would never end
    return None


def _text(node: ast.expr) -> str:
    value = number(node)
    return repr(value) if value is not None else ast.unparse(node)


def _unwrap(node: ast.expr | None) -> tuple[ast.expr | None, bool]:
    """The literal inside frozenset({...}) and the like, and whether its order matters."""
    ordered = True
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _WRAPPERS and len(node.args) == 1:
        ordered = ordered and node.func.id in ("tuple", "list")
        node = node.args[0]
    return node, ordered and not isinstance(node, (ast.Set, ast.Dict))


@lru_cache(maxsize=CACHE)
def entries(text: str) -> tuple[str, ...] | None:
    """Items of a literal list, tuple, set or dict as text; None for anything else."""
    node, _ = _unwrap(parse(text))
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return tuple(_text(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return tuple(f"{_text(key) if key else '**'}: {_text(value)}" for key, value in zip(node.keys, node.values))
    return None


@lru_cache(maxsize=CACHE)
def same_value(before: str, after: str) -> bool:
    """Is this one value written in two ways, for example 5242880 and 5 * 1024 * 1024?"""
    if before == after:
        return True
    (left, left_ordered), (right, right_ordered) = _unwrap(parse(before)), _unwrap(parse(after))
    if left is None or right is None:
        return False
    if number(left) is not None or number(right) is not None:
        return number(left) == number(right)
    a, b = entries(before), entries(after)
    if a is None or b is None or isinstance(left, ast.Dict) != isinstance(right, ast.Dict):
        return ast.dump(left) == ast.dump(right)
    return a == b or (set(a) == set(b) and not left_ordered and not right_ordered)


# ---------------------------------------------------------------- conditions

@dataclass(frozen=True)
class Atom:
    """One condition that stops the tool by itself; all its parts must hold."""
    parts: frozenset[str]
    variables: int

    @property
    def text(self) -> str:
        return " and ".join(sorted(self.parts))


class _Fill(ast.NodeTransformer):
    """Replace the name of a setting by its value.

    A value that is not a literal becomes a name made from its text: equal only to the same text, and never true or false.
    """

    def __init__(self, constants: Mapping[str, str]):
        self.constants = constants

    def _value(self, name: str) -> ast.expr | None:
        if name not in self.constants:
            return None
        text = self.constants[name]
        value = parse(text)
        inner, _ = _unwrap(value)
        if inner is not None and not any(isinstance(child, (ast.Name, ast.Attribute, ast.Call)) for child in ast.walk(inner)):
            return value
        return ast.Name("SETTING_" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16].upper(), ast.Load())

    def visit_Call(self, node: ast.Call) -> ast.expr:
        """With `NAME = re.compile(p)`, `NAME.match(x)` says the same as `re.match(p, x)`."""
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("match", "fullmatch", "search") and len(node.args) == 1 and not node.keywords:
            made = parse(self.constants.get(ast.unparse(func.value), ""))
            if isinstance(made, ast.Call) and ast.unparse(made.func) == "re.compile" and 1 <= len(made.args) <= 2 and not made.keywords and isinstance(made.args[0], ast.Constant):
                return ast.Call(ast.Attribute(ast.Name("re"), func.attr), [made.args[0], self.visit(node.args[0]), *made.args[1:]], [])
        return self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> ast.expr:
        return self._value(node.id) or node

    def visit_Attribute(self, node: ast.Attribute) -> ast.expr:
        return self._value(ast.unparse(node)) or self.generic_visit(node)


class _RenameCalls(ast.NodeTransformer):
    def __init__(self, renamed: Mapping[str, str]):
        self.renamed = renamed

    def visit_Call(self, node: ast.Call) -> ast.expr:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name):
            node.func.id = self.renamed.get(node.func.id, node.func.id)
        elif isinstance(node.func, ast.Attribute):
            node.func.attr = self.renamed.get(node.func.attr, node.func.attr)
        return node


def rename_calls(text: str, renamed: Mapping[str, str]) -> str:
    """The same condition with the helper functions it calls under their new names."""
    node = parse(text) if renamed else None
    return text if node is None else ast.unparse(_RenameCalls(renamed).visit(node))


def _numeric(node: ast.expr) -> bool:
    return number(node) is not None or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len")


def _fixed(node: ast.expr) -> bool:
    """Decided by the code: a literal, or a name written like a constant."""
    return number(node) is not None or isinstance(node, ast.Constant) or (isinstance(node, ast.Name) and node.id.isupper() and not is_local(node.id))


def _compare(left: ast.expr, op: ast.cmpop, right: ast.expr, negate: bool) -> ast.expr:
    kind = type(op)
    # For sets "not a <= b" is not "a > b", so an order is only turned around between numbers.
    if negate and (kind not in _ORDER or _numeric(left) or _numeric(right)):
        kind, negate = _OPPOSITE[kind], False
    if kind in _MIRROR and _fixed(left) and not _fixed(right):
        left, right, kind = right, left, _MIRROR[kind]
    if kind in (ast.In, ast.NotIn) and (items := entries(ast.unparse(right))) and not isinstance(_unwrap(right)[0], ast.Dict):
        right = parse("{" + ", ".join(sorted(set(items))) + "}") or right      # membership does not depend on order
    left, right = (ast.Constant(value) if (value := number(side)) is not None else side for side in (left, right))
    node = ast.Compare(left, [kind()], [right])
    return ast.UnaryOp(ast.Not(), node) if negate else node


def _push(node: ast.expr, negate: bool = False) -> ast.expr:
    """Move every `not` as far in as it goes."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _push(node.operand, not negate)
    if isinstance(node, ast.BoolOp):
        both = isinstance(node.op, ast.And) != negate
        return ast.BoolOp(ast.And() if both else ast.Or(), [_push(value, negate) for value in node.values])
    if isinstance(node, ast.Compare):
        sides = [node.left, *node.comparators]
        parts = [_compare(sides[i], op, sides[i + 1], negate) for i, op in enumerate(node.ops)]
        return parts[0] if len(parts) == 1 else ast.BoolOp(ast.Or() if negate else ast.And(), parts)
    if isinstance(node, ast.Constant):
        return ast.Constant(bool(node.value) != negate)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool" and len(node.args) == 1:
        return _push(node.args[0], negate)
    return ast.UnaryOp(ast.Not(), node) if negate else node


def _split(node: ast.expr, kind: type[ast.boolop]) -> list[ast.expr]:
    if isinstance(node, ast.BoolOp) and isinstance(node.op, kind):
        return [part for value in node.values for part in _split(value, kind)]
    return [node]


class _RenameLocals(ast.NodeTransformer):
    """Number the variables by first use, or call them all "v" when no numbering is given."""

    def __init__(self, order: dict[str, str] | None = None):
        self.order = order

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if is_local(node.id):
            node.id = "v" if self.order is None else self.order.setdefault(node.id, f"v{len(self.order) + 1}")
        return node


def _named(parts: list[ast.expr]) -> Atom:
    """A condition that reads the same wherever it stood and whatever its variables were called there."""
    order: dict[str, str] = {}
    parts = sorted(parts, key=lambda part: (ast.unparse(_RenameLocals().visit(copy.deepcopy(part))), ast.unparse(part)))
    return Atom(frozenset([ast.unparse(_RenameLocals(order).visit(part)) for part in parts]), len(order))


def _always(node: ast.expr, value: bool) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


@lru_cache(maxsize=CACHE)
def _atoms(text: str, constants: tuple[tuple[str, str], ...]) -> frozenset[Atom] | None:
    node = parse(text)
    if node is None:
        return None
    if constants:
        node = _Fill(dict(constants)).visit(node)
    found = set()
    for option in _split(_push(node), ast.Or):
        parts = _split(option, ast.And)
        if not any(_always(part, False) for part in parts):       # "False and ..." never holds, so it never stops the tool
            found.add(_named([part for part in parts if not _always(part, True)] or [ast.Constant(True)]))
    return frozenset(found)


def atoms(text: str, constants: Mapping[str, str] | None = None) -> frozenset[Atom] | None:
    """The conditions that each stop the tool by themselves: none when it can never stop, None when the text is not an expression.

    With `constants`, names of settings are first replaced by their values.
    """
    return _atoms(text, tuple((name, constants[name]) for name in names(text) if name in constants) if constants else ())


@lru_cache(maxsize=CACHE)
def names(text: str) -> tuple[str, ...]:
    """Names in a condition that are not local variables, with dotted ones such as settings.max_size as a whole and in part."""
    node = parse(text)
    found = set()
    for child in ast.walk(node) if node is not None else ():
        root = child
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name) and not is_local(root.id):
            found.add(ast.unparse(child))
    return tuple(sorted(found))


@lru_cache(maxsize=CACHE)
def call_names(text: str) -> tuple[str, ...]:
    """Last names of the functions a condition calls, as often as it calls them."""
    node = parse(text)
    calls = [child.func for child in ast.walk(node) if isinstance(child, ast.Call)] if node is not None else []
    return tuple(func.attr if isinstance(func, ast.Attribute) else func.id for func in calls if isinstance(func, (ast.Name, ast.Attribute)))


def called(text: str) -> frozenset[str]:
    return frozenset(call_names(text))


def covers(new: Atom, old: Atom) -> bool:
    """Does `new` hold whenever `old` did? With fewer parts to satisfy, it holds at least as often."""
    return new.parts == old.parts or (new.parts < old.parts and old.variables <= 1)


def tightness(old: Atom, new: Atom) -> int:
    """1 when a changed number or listed set makes the condition hold more often, -1 when less often, 0 when that is unclear."""
    gone, came = old.parts - new.parts, new.parts - old.parts
    if len(gone) != 1 or len(came) != 1:
        return 0
    a, b = _bound(next(iter(gone))), _bound(next(iter(came)))
    if a is None or b is None or a[:2] != b[:2] or a[2] == b[2]:
        return 0
    kind, before, after = a[1], a[2], b[2]
    if kind in (ast.In, ast.NotIn):
        more, fewer = before < after, after < before
        return 0 if more == fewer else 1 if more == (kind is ast.In) else -1
    return 1 if (after < before) == (kind in (ast.Gt, ast.GtE)) else -1


def _bound(part: str) -> tuple[str, type, float | frozenset[str]] | None:
    node = parse(part)
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return None
    left, kind, right = ast.unparse(node.left), type(node.ops[0]), node.comparators[0]
    if kind in _ORDER and number(right) is not None:
        return left, kind, number(right)
    if kind in (ast.In, ast.NotIn) and isinstance(right, ast.Set):
        return left, kind, frozenset(ast.unparse(item) for item in right.elts)
    return None


_VERSION = re.compile(r"(?<![\w.])v?\d+(?:\.\d+){1,2}(?![.\d])[\w.+-]*")


@lru_cache(maxsize=CACHE)
def only_version_differs(before: str, after: str) -> bool:
    """Two literal texts that are equal apart from a version number such as 1.2.0. Addresses such as 10.0.0.1 do not count."""
    one, two = parse(before), parse(after)
    if not all(isinstance(node, ast.Constant) and isinstance(node.value, str) for node in (one, two)):
        return False
    return bool(_VERSION.search(one.value)) and _VERSION.sub("#", one.value) == _VERSION.sub("#", two.value)


_LOOKS_FOR_FILE = frozenset({"exists", "is_file", "is_dir", "isfile", "isdir", "lexists"})


@lru_cache(maxsize=CACHE)
def only_missing(text: str) -> bool:
    """Does this condition stop only for a value that is missing or empty, or for a file that is not there?

    Attributes do not count: `not user.admin` looks the same as `not name`, but decides who may do something.
    """
    def missing(part: str) -> bool:
        node = parse(part)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = node.operand
            return isinstance(inner, ast.Name) and is_local(inner.id) \
                or isinstance(inner, ast.Call) and (inner.func.attr if isinstance(inner.func, ast.Attribute) else getattr(inner.func, "id", "")) in _LOOKS_FOR_FILE
        return isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and is_local(node.left.id) and isinstance(node.ops[0], (ast.Is, ast.Eq)) \
            and isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value in (None, "")

    found = atoms(text)
    return bool(found) and all(missing(part) for atom in found for part in atom.parts)


# ---------------------------------------------------------------- likeness

@lru_cache(maxsize=CACHE)
def features(text: str) -> frozenset[str]:
    """What a condition looks at: calls, attributes, named limits and literals. Local variables do not count."""
    node = parse(text)
    if node is None:
        return frozenset(re.findall(r"\w{3,}", text))
    found, called = set(), set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            called.add(id(child.func))
            found.add("call " + (child.func.attr if isinstance(child.func, ast.Attribute) else ast.unparse(child.func)))
        elif isinstance(child, ast.Compare):
            found.update(type(op).__name__.removeprefix("Not") for op in child.ops if not isinstance(op, (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)))
        elif isinstance(child, ast.Attribute) and id(child) not in called:
            found.add("attribute " + child.attr)
        elif isinstance(child, ast.Name) and id(child) not in called and not is_local(child.id):
            found.add("name " + child.id)
        elif isinstance(child, ast.Constant) and child.value not in (None, True, False, ""):
            found.add("value " + repr(child.value))
    return frozenset(found)


class _Blank(ast.NodeTransformer):
    """Leave out literals and named constants, keep calls and variables."""

    def visit_Call(self, node: ast.Call) -> ast.expr:
        node.args = [self.visit(argument) for argument in node.args]
        node.func = node.func if isinstance(node.func, ast.Name) else self.visit(node.func)
        return node

    def visit_Name(self, node: ast.Name) -> ast.expr:
        return node if is_local(node.id) else ast.Name("K", node.ctx)

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        return ast.Name("K", ast.Load())

    visit_JoinedStr = visit_Constant


@lru_cache(maxsize=CACHE)
def shape(text: str) -> str:
    """The condition with every literal and named constant blanked out."""
    node = parse(text)
    return text if node is None else ast.unparse(_Blank().visit(node))


def alike(a: str, b: str) -> bool:
    """Do two conditions look at the same thing? Tells a changed check from an unrelated new one."""
    one, two = features(a), features(b)
    if not one & two:
        return False
    return len(one & two) * 2 >= len(one | two) or shape(a) == shape(b)
