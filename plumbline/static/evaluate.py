"""Expressions: what value a piece of code produces."""
import ast
import operator

from plumbline.static.library import SECRET_FILES
from plumbline.static.source import Function, last_name
from plumbline.static.values import (
    Args, Atom, Cls, Const, Ext, Func, Lib, Literal, Map, Mod, Obj, Partial, Request, Seq, Text, Unknown, Value, constants, literal_text, pieces, single,
)

_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Div: operator.truediv,
               ast.BitOr: operator.or_, ast.BitAnd: operator.and_}
_COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_REAL = (Func, Cls, Obj, Mod, Ext, Seq, Map, Literal, Args, Request, Partial, Text)        # never None
_CONTAINERS = (ast.List, ast.Tuple, ast.Set, ast.Dict)
# What these hold came from a file, a program or the network.
FROM_OUTSIDE = ("io.file", "httpx.Response", "http.client.HTTPResponse", "requests.Response", "subprocess.CompletedProcess", "asyncio.subprocess.Process", "sqlite3.Cursor", "sqlite3.Row", "json.load")
UNSEEN = "<configured: not in the code>"         # part of a target that is only known at run time
_KINDS = {"List": "list", "Tuple": "tuple", "Set": "set"}


def is_plain(node: ast.expr) -> bool:
    """A table made only of literals."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, ast.Dict):
            if not all(isinstance(key, ast.Constant) for key in item.keys):
                return False
            stack.extend(item.values)
        elif isinstance(item, _CONTAINERS):
            stack.extend(item.elts)
        elif isinstance(item, ast.UnaryOp):
            if not (isinstance(item.op, ast.USub) and isinstance(item.operand, ast.Constant) and isinstance(item.operand.value, (int, float))):
                return False
        elif not isinstance(item, ast.Constant):
            return False
    return True


class Expressions:
    unroll = 40                 # fixed lists up to this length are followed element by element

    def ev(self, node: ast.expr, act) -> Value:
        self.steps += 1
        handler = self._expressions.get(type(node).__name__)
        return handler(node, act) if handler else self._parts(node, act)

    def _parts(self, node: ast.AST, act) -> Value:
        """Expressions without special handling carry the arguments of all their parts."""
        parts = [self.ev(child, act) for child in ast.iter_child_nodes(node) if isinstance(child, ast.expr)]
        return self.pool.carrying((), *parts) if parts else self.pool.nothing

    def x_Constant(self, node, act):
        return self.pool.const(node.value)

    def x_Name(self, node, act):
        ref = getattr(node, "ref", None)                        # a name that checks.py already resolved
        if ref is not None and ref.kind != "local":
            return self.of_ref(ref, act)
        return self._environment_read(self.lookup(node.id, act), node, act)

    def x_Attribute(self, node, act):
        return self._environment_read(self.attribute(self.ev(node.value, act), node.attr, act, node), node, act)

    def _environment_read(self, value: Value, node, act) -> Value:
        """`{**os.environ}`, `str(os.environ)`: every secret of the environment at once."""
        if id(node) not in self.named_reads and (atom := single(value, Lib)) is not None and atom.type == "os.environ" and self.names.dotted(node, act.function, act.module).kind == "library":
            self.whole_environment(node, act)
        return value

    def whole_environment(self, node: ast.AST, act) -> None:
        if not self._only_for_a_process(node, act):
            self.reach("credential_read", "os.environ", self.pool.nothing, act, node, place="the whole environment")

    @staticmethod
    def _only_for_a_process(node: ast.AST, act) -> bool:
        """Is the copy only the `env` of a program that is started, directly or through one variable?"""
        if act.function is None:
            return True                                         # start-up code hands nothing to a caller
        root = act.function.node
        if not hasattr(root, "for_process"):
            given = [keyword.value for call in ast.walk(root) if isinstance(call, ast.Call) for keyword in call.keywords if keyword.arg == "env"]
            root.for_process = {id(child) for value in given for child in ast.walk(value)}
            names = {value.id for value in given if isinstance(value, ast.Name)}
            for name in names:
                uses = [child for child in ast.walk(root) if isinstance(child, ast.Name) and child.id == name and isinstance(child.ctx, ast.Load) and id(child) not in root.for_process]
                held = {id(child.value) for child in ast.walk(root) if isinstance(child, (ast.Subscript, ast.Attribute))}
                if all(id(use) in held for use in uses):        # env["X"] = ..., env.pop("Y")
                    root.for_process |= {id(child) for statement in ast.walk(root) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None
                                         and any(isinstance(target, ast.Name) and target.id == name for target in getattr(statement, "targets", [getattr(statement, "target", None)])) for child in ast.walk(statement.value)}
        return id(node) in root.for_process

    def x_Await(self, node, act):
        self.wait_for(node.value)
        return self.ev(node.value, act)

    def wait_for(self, node: ast.expr) -> None:
        """The call behind `await`. asyncio.wait_for, shield and the like wait for what they are given."""
        self.awaited.add(id(node))
        if isinstance(node, ast.Call) and last_name(node) in ("wait_for", "shield", "ensure_future") and node.args:
            self.wait_for(node.args[0])
        elif isinstance(node, ast.IfExp):
            self.wait_for(node.body)
            self.wait_for(node.orelse)

    def x_Starred(self, node, act):
        return self.ev(node.value, act)

    def x_Yield(self, node, act):
        if node.value is not None:
            act.yields.append(self.bake(self.ev(node.value, act), act))
        return self.pool.nothing

    def x_YieldFrom(self, node, act):
        _, element = self.iterate(self.ev(node.value, act))
        act.yields.append(element)
        return self.pool.nothing

    def x_NamedExpr(self, node, act):
        value = self.ev(node.value, act)
        self.assign(node.target, value, act)
        return value

    def x_Lambda(self, node, act):
        if not hasattr(node, "function"):
            outer = act.function
            node.function = Function(f"{outer.key if outer else act.module.name}.<lambda>", "<lambda>", node, act.module, None, outer)
        return self.pool.of(self.pool.atom(Func, node.function, None, act.frame if act.function else None, None))

    def x_JoinedStr(self, node, act):
        parts = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                parts.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                parts.append(self.ev(part.value, act))
                if part.format_spec is not None:
                    self.ev(part.format_spec, act)
        return self.pool.text(parts)

    # ------------------------------------------------------------ operators

    def x_BinOp(self, node, act):
        chain, left = [], node
        while isinstance(left, ast.BinOp):                      # long sums nest to the left
            chain.append(left)
            left = left.left
        value = self.ev(left, act)
        for item in reversed(chain):
            value = self.combine(item.op, value, self.ev(item.right, act))
        return value

    def combine(self, op: ast.operator, left: Value, right: Value) -> Value:
        pool = self.pool
        if isinstance(op, ast.Div):
            path = single(left, Lib) or single(right, Lib)
            if path is not None and path.type == "pathlib.Path":
                return self.path(pool.text([left, "/", right]))
        ones, twos = constants(left), constants(right)
        text = any(isinstance(item, (str, bytes)) for item in (*ones, *twos))
        if len(ones) == 1 and len(twos) == 1 and not text and self.stack and self.stack[-1].function is not None and type(op) in _ARITHMETIC:
            return pool.nothing                                 # a counter: following each of its numbers would never end
        if len(ones) == 1 and len(twos) == 1 and type(op) in _ARITHMETIC and not (text and not isinstance(op, ast.Add)):      # "x" * n could be huge
            try:
                result = _ARITHMETIC[type(op)](ones[0], twos[0])
                if (not isinstance(result, (str, bytes)) or len(result) < 20_000) and not (isinstance(result, int) and result.bit_length() > 4_096):
                    return pool.const(result, left.tool or right.tool)
            except (TypeError, ValueError, ArithmeticError):
                pass
        if isinstance(op, ast.Add):
            one, two = single(self.opened(left), Seq), single(self.opened(right), Seq)
            if one is not None and one.more is None and two is not None:
                return pool.seq(one.kind, (*one.items, *two.items), two.more)
            if one is not None or two is not None:
                kind = (one or two).kind
                return pool.seq(kind, one.items if one is not None else (), pool.join(*([one.more] if one is not None and one.more is not None else []), *([] if one is not None else [self.iterate(left)[1]]), self.iterate(right)[1]))
            if self._textual(left) or self._textual(right):
                return pool.text([left, right])
        if isinstance(op, ast.Mod) and self._textual(left):
            return pool.text(self._formatted(left, right))
        if isinstance(op, ast.BitOr):
            one, two = single(self.opened(left), Map), single(self.opened(right), Map)
            if one is not None and two is not None:
                return self.merged(left, right)
            if one is not None or two is not None or single(left, Seq) or single(right, Seq):
                return pool.join(left, right)
        return pool.carrying((), left, right)

    @staticmethod
    def _textual(value: Value) -> bool:
        return any(isinstance(atom, Text) or (isinstance(atom, Const) and isinstance(atom.value, str)) for atom in value.atoms)

    def _formatted(self, template: Value, given: Value) -> list:
        """Pieces of `"... %s ..." % values`."""
        text = literal_text(template)
        values = single(given, Seq)
        items = list(values.items) if values is not None and values.more is None else [given]
        if text is None or "%(" in text or text.replace("%%", "").count("%") != len(items):
            return [text.split("%")[0] if text else template, given]
        found, rest = [], text
        for item in items:
            before, _, rest = rest.partition("%")
            found += [before, item]
            rest = rest.lstrip("-+ #0123456789.")[1:]
        return [*found, rest]

    def outcome(self, test: ast.expr, act) -> tuple[Value, bool | None]:
        """Value of a condition, for places where its result is used like any other value."""
        outcome = self.test(test, act)
        leaves = list(self._leaves(test))
        labels = [label for leaf in leaves for label in act.labels.get(id(leaf), ())]
        tool = any(act.summary.decided.get(id(leaf)) is not None for leaf in leaves)
        return self.pool.with_weak(self.pool.nothing if outcome is None else self.pool.const(outcome, tool), labels), outcome

    def x_UnaryOp(self, node, act):
        if isinstance(node.op, ast.Not):
            return self.outcome(node, act)[0]
        value = self.ev(node.operand, act)
        found = constants(value)
        if isinstance(node.op, ast.USub) and len(found) == 1 and isinstance(found[0], (int, float)):
            return self.pool.const(-found[0])
        return self.pool.carrying((), value)

    def x_BoolOp(self, node, act):
        """`a or b` is a when a is true, otherwise b. A part only runs when the ones before did not decide."""
        before, results = act.seen, []
        act.seen = dict(before)
        for position, part in enumerate(node.values):
            value, outcome = self.outcome(part, act)
            if not isinstance(part, (ast.BoolOp, ast.Compare, ast.UnaryOp)):
                value = self.ev(part, act)
            if outcome is None or outcome is isinstance(node.op, ast.Or) or position == len(node.values) - 1:
                results.append(value)
            if outcome is isinstance(node.op, ast.Or):
                break
            self.assume(part, isinstance(node.op, ast.And), act)
        act.seen = before
        return self.pool.join(*results)

    def x_Compare(self, node, act):
        left = self.ev(node.left, act)
        outcome, sources = True, [left]
        for op, item in zip(node.ops, node.comparators):
            self.named_reads.add(id(item))
            right = self.ev(item, act)
            sources.append(right)
            if left.tool and isinstance(op, (ast.In, ast.NotIn)):
                self.table_use(item, left, act)
            step = self.compared(op, left, right)
            outcome = None if None in (outcome, step) else outcome and step
            left = right
        result = self.pool.carrying((), *sources, weak=True)
        if outcome is None:
            return self.pool.value((), (), result.weak)
        return self.pool.const(outcome, any(source.tool for source in sources))

    def compared(self, op: ast.cmpop, left: Value, right: Value) -> bool | None:
        if left.taint or right.taint or ((left.setting or right.setting) and not (left.tool or right.tool)):
            return None
        if isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)) and any(constants(side) == [None] for side in (left, right)):
            other = left if constants(right) == [None] else right
            if other.atoms and all(isinstance(atom, Const) and atom.value is None for atom in other.atoms):
                return isinstance(op, (ast.Is, ast.Eq))
            if other.atoms and all(isinstance(atom, _REAL) or (isinstance(atom, Const) and atom.value is not None) for atom in other.atoms):
                return isinstance(op, (ast.IsNot, ast.NotEq))
            return None
        if isinstance(op, (ast.In, ast.NotIn)):
            wanted, table, text = constants(left), self.keys(right), constants(right)
            if table is None and len(text) == 1 and isinstance(text[0], str) and wanted and all(isinstance(item, str) for item in wanted):
                found = {item in text[0] for item in wanted}
            elif wanted and table is not None:
                found = {any(type(item) is type(entry) and item == entry for entry in table) for item in wanted}
            else:
                return None
            return found.pop() is isinstance(op, ast.In) if len(found) == 1 else None
        ones, twos = constants(left), constants(right)
        if not ones or not twos or type(op) not in _COMPARE:
            return None
        try:
            found = {bool(_COMPARE[type(op)](one, two)) for one in ones for two in twos}
        except TypeError:
            return None
        return found.pop() if len(found) == 1 else None

    def truth(self, value: Value) -> bool | None:
        """True or False when every possibility agrees."""
        if value.taint or not value.atoms or (value.setting and not value.tool):
            return None
        found = set()
        for atom in value.atoms:
            if isinstance(atom, Const):
                found.add(bool(atom.value))
            elif isinstance(atom, Seq):
                found.add(True if atom.items else False if atom.more is None else None)
            elif isinstance(atom, Map):
                sure = any(always for _, _, always in atom.entries)
                found.add(True if sure else None if atom.entries or atom.more is not None or atom.spread is not None else False)
            elif isinstance(atom, Literal):
                found.add(bool(getattr(atom.node, "elts", None) or getattr(atom.node, "keys", None)))
            elif isinstance(atom, (Func, Cls, Mod)) or (isinstance(atom, Obj) and not {"__bool__", "__len__"} & set(atom.cls.methods)):
                found.add(True)
            else:
                return None
        return found.pop() if len(found) == 1 else None

    def x_IfExp(self, node, act):
        condition, outcome = self.outcome(node.test, act)
        if outcome is not None:
            return self.ev(node.body if outcome else node.orelse, act)
        before, results = act.seen, []
        for branch, holds in ((node.body, True), (node.orelse, False)):
            act.seen = dict(before)
            self.assume(node.test, holds, act)
            results.append(self.bake(self.ev(branch, act), act))
        act.seen = before
        return self.pool.with_weak(self.pool.join(*results), condition.weak)

    # ------------------------------------------------------------ containers

    def x_List(self, node, act):
        return self.sequence("list", node.elts, act)

    def x_Tuple(self, node, act):
        return self.sequence("tuple", node.elts, act)

    def x_Set(self, node, act):
        return self.sequence("set", node.elts, act)

    def sequence(self, kind: str, nodes: list[ast.expr], act) -> Value:
        items, more = [], []
        for node in nodes:
            value = self.ev(node, act)
            known, element = self.iterate(value) if isinstance(node, ast.Starred) else ([value], value)
            if known is not None and not more:
                items += known
            else:
                more.append(element)
        return self.pool.seq(kind, items, self.pool.join(*more) if more else None)

    def x_Dict(self, node, act):
        result, entries, more = None, {}, []

        def close() -> Value:
            return self.pool.map([(name, known, True) for name, known in entries.items()], self.pool.join(*more) if more else None)

        for key, item in zip(node.keys, node.values):
            value = self.ev(item, act)
            if key is None:
                result = self.merged(self.merged(result, close()) if result is not None else close(), value)
                entries, more = {}, []
                continue
            names = constants(self.ev(key, act))
            if len(names) == 1 and not isinstance(names[0], (bytes, float, complex)):
                entries[names[0]] = value
            else:
                more.append(value)
        whole = self.merged(result, close()) if result is not None else close()
        if self.registrar is not None and "name" in entries and ("inputSchema" in entries or "input_schema" in entries):
            self.registrar.described(entries, act)
        return whole

    def merged(self, one: Value, two: Value) -> Value:
        """`{**one, **two}`"""
        left, right = single(self.opened(one), Map), single(self.opened(two), Map)
        if left is None and right is None:
            return self.pool.join(one, two)
        if right is None:
            entries = left.entries if single(two, Args) else tuple((name, value, False) for name, value, _ in left.entries)
            return self.pool.map(entries, left.more, two if left.spread is None else self.pool.join(left.spread, two))
        if left is None:
            return self.pool.map(right.entries, right.more, one if right.spread is None else self.pool.join(one, right.spread))
        entries = {name: (value, always) for name, value, always in left.entries}
        for name, value, always in right.entries:
            entries[name] = (value, True) if always or name not in entries else (self.pool.join(entries[name][0], value), entries[name][1])
        mores, spreads = ([part for part in pair if part is not None] for pair in ((left.more, right.more), (left.spread, right.spread)))
        return self.pool.map([(name, value, always) for name, (value, always) in entries.items()], self.pool.join(*mores) if mores else None, self.pool.join(*spreads) if spreads else None)

    def _comprehension(self, node, act, make) -> tuple[list, bool]:
        """Results of the element expression; the flag says whether they are all of them, one by one."""
        results, complete = [], [True]
        saved, seen = dict(act.vars), act.seen
        act.seen = dict(seen)

        def rounds(position: int) -> None:
            if position == len(node.generators):
                results.append(make())
                return
            generator = node.generators[position]
            items, element = self.iterate(self.ev(generator.iter, act))
            if items is None or len(items) * max(1, len(results)) > 1_500:
                items, complete[0] = [element], False
            for item in items:
                before = act.seen
                act.seen = dict(before)
                self.assign(generator.target, item, act)
                outcomes = []
                for test in generator.ifs:
                    outcomes.append(self.test(test, act))
                    self.assume(test, True, act)
                if False not in outcomes:
                    complete[0] = complete[0] and (None not in outcomes or self.registrar is not None)
                    rounds(position + 1)
                act.seen = before

        rounds(0)
        walrus = {child.target.id for child in ast.walk(node) if isinstance(child, ast.NamedExpr)}
        act.frame.vars = {**saved, **{name: value for name, value in act.vars.items() if name in walrus}}
        act.seen = seen
        return results, complete[0]

    def x_ListComp(self, node, act):
        kind = "set" if isinstance(node, ast.SetComp) else "list"
        results, complete = self._comprehension(node, act, lambda: self.bake(self.ev(node.elt, act), act))
        return self.pool.seq(kind, results) if complete else self.pool.seq(kind, (), self.pool.join(*results))

    x_SetComp = x_GeneratorExp = x_ListComp

    def x_DictComp(self, node, act):
        results, complete = self._comprehension(node, act, lambda: (self.ev(node.key, act), self.bake(self.ev(node.value, act), act)))
        entries, more = {}, []
        for key, value in results:
            names = constants(key)
            if complete and len(names) == 1:
                entries[names[0]] = value
            else:
                more.append(value)
        return self.pool.map([(name, value, True) for name, value in entries.items()], self.pool.join(*more) if more else None)

    def opened(self, value: Value) -> Value:
        """Look one level into literal tables that were kept closed."""
        if not any(isinstance(atom, Literal) for atom in value.atoms):
            return value
        return self.pool.join(*[self._open(atom) if isinstance(atom, Literal) else self.pool.value((atom,), value.taint, value.weak, None, value.tool) for atom in value.atoms])

    def _open(self, atom: Literal) -> Value:
        node = atom.node
        if id(node) not in self._literals:                      # nodes belong to the program and live as long as it does
            if isinstance(node, ast.Dict):
                found = self.pool.map([(key.value, self.literal(item, atom.module), True) for key, item in zip(node.keys, node.values)])
            else:
                found = self.pool.seq(_KINDS[type(node).__name__], [self.literal(item, atom.module) for item in node.elts])
            self._literals[id(node)] = found
        return self._literals[id(node)]

    def literal(self, node: ast.expr, module) -> Value:
        if isinstance(node, ast.Constant):
            return self.pool.const(node.value)
        if isinstance(node, ast.UnaryOp):
            return self.pool.const(-node.operand.value)
        return self.pool.of(self.pool.atom(Literal, node, module))

    def iterate(self, value: Value) -> tuple[list[Value] | None, Value]:
        """Elements of a sequence one by one when all are known, and one value that stands for any of them."""
        if self.registrar is not None and not value.taint and value.atoms and all(isinstance(atom, (Seq, Literal)) for atom in value.atoms):
            return self._candidates(value)
        pool, value = self.pool, self.opened(value)
        parts, items = [], None
        for atom in value.atoms:
            if isinstance(atom, Seq):
                if len(value.atoms) == 1 and atom.more is None and not value.taint:
                    items = list(atom.items)
                parts += [*atom.items, *([atom.more] if atom.more is not None else [])]
            elif isinstance(atom, Map):
                if len(value.atoms) == 1 and atom.more is None and atom.spread is None:
                    items = [pool.const(name) for name, _, _ in atom.entries]
                parts += [pool.const(name) for name, _, _ in atom.entries]
            elif isinstance(atom, Lib) and atom.type == "pathlib.Path":
                parts.append(pool.value((atom,), value.taint, value.weak))
            elif isinstance(atom, Lib):
                parts.append(pool.of(pool.atom(Lib, atom.type if atom.type in ("data", "re.Match") else "data", None)))
        if value.taint:
            parts.append(pool.value((), value.taint, value.weak))
        element = pool.join(*parts) if parts else pool.nothing
        if value.tool and items is not None:
            items = [pool.by_tool(item) for item in items]
        return items, pool.with_weak(element, value.weak)

    def _candidates(self, value: Value) -> tuple[list[Value], Value]:
        """While tools are being discovered: everything a list may contain, one by one, so that every tool that may be offered is seen."""
        found: dict[Value, None] = {}
        for atom in value.atoms:
            for whole in self.opened(self.pool.of(atom)).atoms:
                found.update(dict.fromkeys(whole.items if isinstance(whole, Seq) else [self.pool.const(name) for name, _, _ in whole.entries]))
                more = whole.more if isinstance(whole, Seq) else None
                if more is not None:
                    found.update(dict.fromkeys([self.pool.const(item) for item in constants(more)] or [more]))
        return list(found), self.pool.join(*found) if found else self.pool.nothing

    def x_Subscript(self, node, act):
        self.named_reads.add(id(node.value))
        container = self.ev(node.value, act)
        if isinstance(node.slice, ast.Slice):
            bounds = [self.ev(part, act) if part is not None else self.pool.none for part in (node.slice.lower, node.slice.upper, node.slice.step)]
            self.note(act, node, "[:]", self.given(bounds), container)
            return self.sliced(container, bounds)
        key = self.ev(node.slice, act)
        if key.tool:
            self.table_use(node.value, key, act)
        return self.item(container, key, act, node.value, node)

    def sliced(self, container: Value, bounds: list[Value]) -> Value:
        found = [constants(bound) for bound in bounds]
        known = all(len(item) == 1 and (item[0] is None or type(item[0]) is int) for item in found)
        low, high, step = (item[0] for item in found) if known else (None, None, None)
        atom = single(self.opened(container), Seq)
        if atom is not None:
            if known and atom.more is None:
                return self.pool.seq(atom.kind, atom.items[slice(low, high, step or None)])
            if known and high is None and step in (None, 1) and (low or 0) >= 0:
                return self.pool.seq(atom.kind, atom.items[low or 0:], atom.more)
            return self.pool.seq(atom.kind, (), self.iterate(container)[1])
        text = constants(container)
        if known and len(text) == 1 and isinstance(text[0], (str, bytes)):
            return self.pool.const(text[0][slice(low, high, step or None)], container.tool)
        return self.pool.carrying(tuple(atom for atom in container.atoms if isinstance(atom, Lib)), container)

    def item(self, container: Value, key: Value, act, source: ast.expr | None = None, node: ast.AST | None = None) -> Value:
        """container[key]"""
        pool, whole = self.pool, self.opened(container)
        names, results, looked_up = constants(key), [], False
        for atom in whole.atoms:
            if isinstance(atom, Args):
                results += [pool.label(str(name)) for name in names] or [pool.label("arguments")]
            elif isinstance(atom, Map):
                if not names:
                    looked_up = atom.more is None and atom.spread is None
                    results += [value for _, value, _ in atom.entries]
                missing = not names or any((found := atom.find(name)) is None or not found[1] for name in names)
                results += [found[0] for name in names if (found := atom.find(name)) is not None]
                if missing:
                    results += [atom.more] if atom.more is not None else []
                    results += [self.item(atom.spread, key, act)] if atom.spread is not None else []
            elif isinstance(atom, Seq):
                index = names[0] if len(names) == 1 and type(names[0]) is int else None
                if index is not None and (0 <= index < len(atom.items) or (atom.more is None and -len(atom.items) <= index < 0)):
                    results.append(atom.items[index])
                else:
                    looked_up = atom.more is None and not names
                    results.append(self.iterate(pool.of(atom))[1])
            elif isinstance(atom, Const) and isinstance(atom.value, (str, bytes)):
                results += [pool.const(atom.value[name]) for name in names if type(name) is int and -len(atom.value) <= name < len(atom.value)] or [pool.nothing]
            elif isinstance(atom, Lib):
                results.append(self.environment(key, act, node) if atom.type in ("os.environ", "os.environ.copy") else pool.of(pool.atom(Lib, "data", None)))
            elif isinstance(atom, Request) and names:
                results.append(self.attribute(pool.of(atom), str(names[0]), act, node))
            elif isinstance(atom, Obj) and self.names.method(atom.cls, "__getitem__"):
                results.append(self.call_method(pool.of(atom), "__getitem__", self.given([key]), act, node))
            elif isinstance(atom, (Ext, Unknown)):
                results.append(pool.of(atom))                   # list[int], Generic[T]
        if whole.taint:
            results.append(pool.value((), whole.taint, whole.weak))
        result = pool.join(*results) if results else pool.nothing
        if key.deep and looked_up and not whole.taint:          # TABLE[argument]: the argument only selects one of the entries
            result = self.selected(result, key, whole, ast.unparse(source)[:80] if source is not None else "table")
        elif key.deep:
            result = pool.with_weak(result, key.labels)
        return pool.by_tool(result, key.tool or container.tool)

    def selected(self, result: Value, key: Value, table: Value, name: str) -> Value:
        entries = self.keys(table) if single(table, Map) else None
        limit = ("values", None, tuple(sorted(entries)), name) if key.exact and entries and all(isinstance(entry, str) for entry in entries) else None
        check = self.pool.check(f"lookup:{name}", True, limit)
        chosen = tuple((label, checks | {check}, opaque) for label, checks, opaque in key.deep)
        return self.pool.value(result.atoms, result.taint or chosen, result.weak, None, result.tool)

    # ------------------------------------------------------------ assignment

    def assign(self, target: ast.expr, value: Value, act) -> None:
        if isinstance(target, ast.Name):
            self.assign_name(target.id, value, act)
        elif isinstance(target, (ast.Tuple, ast.List)):
            self._unpack(target.elts, value, act)
        elif isinstance(target, ast.Starred):
            self.assign(target.value, value, act)
        elif isinstance(target, ast.Attribute):
            self.assign_attribute(target, value, act)
        elif isinstance(target, ast.Subscript):
            key = self.pool.nothing if isinstance(target.slice, ast.Slice) else self.ev(target.slice, act)
            self.write_back(target.value, self.stored(self.ev(target.value, act), key, value, act), act)

    def _unpack(self, targets: list[ast.expr], value: Value, act) -> None:
        items, element = self.iterate(value)
        starred = next((position for position, item in enumerate(targets) if isinstance(item, ast.Starred)), None)
        parts = [element] * len(targets)
        if items is not None and starred is None and len(items) == len(targets):
            parts = items
        elif items is not None and starred is not None and len(items) >= len(targets) - 1:
            after = len(targets) - starred - 1
            parts = [*items[:starred], self.pool.seq("list", items[starred:len(items) - after]), *items[len(items) - after:]]
        elif starred is not None:
            parts[starred] = self.pool.seq("list", (), element)
        elif (sequence := single(value, Seq)) is not None:
            parts = [*sequence.items[:len(targets)], *parts[len(sequence.items):]]
        for target, part in zip(targets, parts):
            self.assign(target, part, act)

    def stored(self, container: Value, key: Value, value: Value, act) -> Value:
        """The container after `container[key] = value`."""
        pool, whole, names = self.pool, self.opened(container), constants(key)
        name = names[0] if len(names) == 1 else None
        table, sequence = single(whole, Map), single(whole, Seq)
        if table is not None:
            if len(names) == 1:
                return pool.map([*(entry for entry in table.entries if entry[0] != name), (name, value, True)], table.more, table.spread)
            return pool.map(table.entries, pool.join(value, *([table.more] if table.more is not None else [])), table.spread)
        if sequence is not None:
            if type(name) is int and 0 <= name < len(sequence.items):
                return pool.seq(sequence.kind, [*sequence.items[:name], value, *sequence.items[name + 1:]], sequence.more)
            return pool.seq(sequence.kind, sequence.items, pool.join(value, *([sequence.more] if sequence.more is not None else [])))
        if any(isinstance(atom, (Lib, Ext)) for atom in whole.atoms):
            self.escape(value, act)                             # stored in an object of a library, which may call it
            return container
        if single(whole, Args) is not None and len(names) == 1:
            return self.merged(container, pool.map([(name, value, True)]))
        if whole.taint:
            return pool.join(container, pool.value((), value.deep))
        return pool.map([(name, value, False)], pool.nothing) if len(names) == 1 else pool.map((), value)

    def write_back(self, target: ast.expr, value: Value, act) -> None:
        """Put a changed container or object back where it was read from."""
        if isinstance(target, ast.Name):
            frame = act.frame
            while frame is not None:
                if target.id in frame.vars:
                    if frame is act.frame and act.function is not None and target.id not in act.rebound and any(arg.arg == target.id for arg in act.function.parameters):
                        act.summary.changed[target.id] = value
                    frame.vars[target.id] = value
                    return
                frame = frame.parent
            ref = self.names.resolve(target.id, act.function, act.module)
            home = self.being_built(ref.target, ref.name) if ref.kind == "constant" else None
            if home is not None:                                # a function that fills a table of its module
                home.vars[ref.name] = value
        elif isinstance(target, ast.Attribute):
            self.assign_attribute(target, value, act)
        elif isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            self.write_back(target.value, self.stored(self.ev(target.value, act), self.ev(target.slice, act), value, act), act)

    # ------------------------------------------------------------ what a target looks like

    def describe(self, target: Value) -> tuple[str | None, bool]:
        """Text of a target that no argument decides, and whether the code or its configuration decides it."""
        if target.uid not in self._shown:
            self._shown[target.uid] = None, False                 # a value that contains itself
            real = [atom for atom in target.atoms if not (isinstance(atom, Const) and atom.value is None)]      # None is never a target
            shown = [self._described(self.pool.of(atom)) for atom in real]
            if shown and all(known for _, known in shown):
                self._shown[target.uid] = " | ".join(sorted({text for text, _ in shown if text})[:4])[:300] or None, True
        return self._shown[target.uid]

    def readings(self, value: Value) -> list[str]:
        """All texts a value may stand for, also when an argument only selected one of them. Empty when it may be anything."""
        found = [""]
        for piece in pieces(value):
            options = [piece] if isinstance(piece, str) else [str(atom.value) for atom in piece.atoms if isinstance(atom, Const)]
            chosen = isinstance(piece, str) or (len(options) == len(piece.atoms) > 0 and all(any(check.text.startswith(("lookup:", "values:")) for check in checks) for _, checks, _ in piece.taint))
            if not chosen or len(found) * len(options) > 200:
                return []
            found = [before + option for before in found for option in options]
        return found

    def computed(self, name: str, sources: list[Value]) -> Value | None:
        """Plain data made only from what the code or its configuration decides is decided by them too."""
        if any(source.deep or not self.describe(source)[1] for source in sources):
            return None
        settings = [atom for source in sources for atom in source.atoms if isinstance(atom, Unknown) and atom.kind == "env"]
        return self.pool.of(settings[0] if settings else self.pool.atom(Unknown, "env", f"computed with {name}"))

    def _described(self, value: Value) -> tuple[str | None, bool]:
        atom = self.opened(value).atoms[0]
        if isinstance(atom, (Seq, Map)):
            items = [*atom.items, *([atom.more] if atom.more is not None else [])] if isinstance(atom, Seq) else [item for _, item, _ in atom.entries]
            shown = [self.describe(item) for item in items[:30]]
            return " ".join(text or UNSEEN for text, _ in shown), not shown or shown[0][1]
        if isinstance(atom, Unknown):
            return (f"<configured: {atom.note}>", True) if atom.kind == "env" else (None, False)
        if isinstance(atom, Lib):
            return self.describe(atom.text) if atom.text is not None else (f"<configured: {atom.type}>", atom.type != "data" and not atom.type.startswith(FROM_OUTSIDE))
        if isinstance(atom, Obj):
            return f"<configured: {atom.cls.name}>", True
        if isinstance(atom, Text):
            shown = [(piece, True) if isinstance(piece, str) else self.describe(piece) for piece in pieces(value)]
            return "".join(text or UNSEEN for text, _ in shown), shown[0][1]
        return literal_text(value), isinstance(atom, Const)

    @staticmethod
    def is_secret_file(text: str | None) -> bool:
        return bool(text) and SECRET_FILES.search(text) is not None
