"""Follow values through the code of one version: which arguments of a tool reach which operation, and past which checks.

The code is read, never run. Every variable holds an abstract value (see values.py); both sides of an `if` are
followed unless the condition is decided by literals or by the name of the called tool. Calling a local function
follows its body with the values it is given, and the result is reused when the same values come again.

Limits: loops are followed once or twice, exceptions are assumed possible anywhere in a `try`, and what a library
does with a value is only known for the calls in library.py. Everything else is recorded by name, never guessed.
"""
import ast
import sys
from typing import Iterable, NamedTuple

from plumbline.static.calls import Calls
from plumbline.static.checks import Checks, inside_test
from plumbline.static.digest import Digests, ending
from plumbline.static.evaluate import Expressions
from plumbline.static.listing import Call
from plumbline.static.names import Names, bound_as
from plumbline.static.objects import Objects
from plumbline.static.source import FUNCTIONS, Class, Function, Module, Program, own_nodes
from plumbline.static.values import Check, Cls, Func, Lib, Obj, Pool, Seq, Unknown, Value, constants, literal_text, pieces, single

MAX_STEPS = 2_500_000           # statements and expressions per tool
FAR = 1 << 30


class Reached(NamedTuple):
    """An operation, or a library call that is not recognised, with who decides its target."""
    argument: str | None
    kind: str | None
    call: str
    checks: frozenset[Check]
    opaque: bool                # an unknown call changed the value on the way
    fixed: bool                 # without an argument: decided by the code or its configuration
    target: str | None
    file: str
    line: int


class TooLarge(Exception):
    """The step limit for one tool is used up. Steps, not seconds, so that the result never depends on the machine."""


def fixed_folder(text: str | None) -> str | None:
    """A folder that is the same wherever the proxy runs: absolute, under the home folder, or next to the scanned code."""
    if not text or not text.startswith(("/", "~", "<server>")):
        return None
    parts: list[str] = []
    for part in text.split("/")[1:]:
        if part == ".." and not parts:
            return None if text.startswith(("<server>", "~")) else "/"      # leaves the folder we know
        if part == "..":
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join([text.partition("/")[0], *parts]) or "/"


def joined(value: Value, folder: str | None) -> bool:
    """Does the code put the caller's text directly behind exactly this folder? Then a bare name means a file inside it."""
    path = single(value, Lib)
    parts = pieces(path.text if path is not None and path.text is not None else value)
    return folder is not None and len(parts) == 2 and isinstance(parts[0], str) and parts[0].endswith("/") and fixed_folder(parts[0]) == folder and parts[1].exact is not None


class Frame:
    """The variables of one function call, and the frame around it for a nested function."""
    __slots__ = ("function", "module", "vars", "parent", "cls")

    def __init__(self, function: Function | None, module: Module, parent: "Frame | None" = None, cls: Class | None = None):
        self.function, self.module, self.parent, self.cls = function, module, parent, cls
        self.vars: dict[str, Value] = {}


class Summary:
    """What following one function with given values has shown."""
    __slots__ = ("function", "result", "passed", "reached", "fixed", "children", "receiver", "changed", "shared", "attrs", "problems", "unresolved",
                 "decided", "tables", "sites", "vague", "calls", "asked", "height", "returns", "steps")

    def __init__(self, function: Function | None):
        self.function = function
        self.result: Value | None = None
        self.passed: dict[str, frozenset[Check]] = {}               # argument -> checks passed on every way out
        self.reached: dict[tuple, Reached] = {}                     # operations decided by an argument
        self.fixed: dict[tuple, Reached] = {}                       # operations of this function that no argument decides
        self.children: dict["Summary", dict[int, ast.AST | None]] = {}      # called functions, with the calls (None: called by a library)
        self.receiver: Value | None = None                          # self afterwards, if it changed
        self.changed: dict[str, Value] = {}                         # parameters changed in place
        self.shared: dict[tuple[str, str], Value] = {}              # module variables assigned with `global`
        self.attrs: dict[str, Value] = {}                           # attributes assigned on self
        self.problems: dict[str, None] = {}
        self.unresolved: dict[str, None] = {}
        self.decided: dict[int, bool | None] = {}                   # tests whose outcome follows from the tool name
        self.tables: dict[int, object] = {}                         # names of tables read only at the tool's own key
        self.sites: dict[tuple, dict[int, ast.AST]] = {}            # where each operation stands: key of the entry -> calls
        self.vague: set[tuple] = set()                              # operations whose check does not say which address or folder comes first
        self.calls: dict[tuple, Call] = {}                          # every call made here: (place, name) -> what it was given
        self.asked: dict[int, set[str]] = {}                        # part of a condition -> tool arguments that flow into it
        self.height, self.returns, self.steps = 0, False, 0


class Act:
    """A function call being followed."""
    __slots__ = ("function", "module", "frame", "seen", "exits", "yields", "loops", "summary", "index", "low", "labels", "receiver", "rebound", "stopped", "cls", "low_line")

    def __init__(self, function: Function | None, module: Module, frame: Frame, index: int):
        self.function, self.module, self.frame, self.index = function, module, frame, index
        self.seen: dict[str, frozenset[Check]] = {}
        self.exits: list[tuple[Value, dict]] = []
        self.yields: list[Value] = []
        self.loops: list[list] = []
        self.summary = Summary(function)
        self.low = FAR
        self.labels: dict[int, tuple[str, ...]] = {}
        self.receiver: str | None = None
        self.rebound: set[str] = set()
        self.stopped = False
        self.cls: Class | None = None
        self.low_line = 0

    @property
    def vars(self) -> dict[str, Value]:
        return self.frame.vars

    def save(self) -> tuple[dict, dict]:
        return dict(self.frame.vars), dict(self.seen)

    def restore(self, state: tuple[dict, dict]) -> None:
        self.frame.vars, self.seen = dict(state[0]), dict(state[1])


class Flow(Expressions, Calls, Objects):
    def __init__(self, program: Program, names: Names, digests: Digests, checks: Checks, max_depth: int = 45):
        self.program, self.names, self.digests, self.checks, self.max_depth = program, names, digests, checks, max_depth
        self.pool = Pool()
        self.memo: dict[tuple, Summary] = {}
        self.draft: dict[tuple, Summary] = {}                       # results that depend on a call still being followed
        self.stack: list[Act] = []
        self.steps, self.budget = 0, MAX_STEPS
        self.registrar = None                                       # set while tools are being discovered
        self.visited: set[Function] = set()
        self.unfinished: list[Summary] = []                         # calls that were being followed when an analysis stopped
        self._expressions = {name[2:]: getattr(self, name) for name in dir(self) if name.startswith("x_")}
        self._statements = {name[2:]: getattr(self, name) for name in dir(self) if name.startswith("s_")}
        self._globals: dict[tuple[str, str], Value] = {}
        self._pending: dict[tuple[str, str], int] = {}
        self._class_attrs: dict[tuple[str, str], Value] = {}
        self._captured: dict[Function, tuple[str, ...]] = {}
        self._literals: dict[int, Value] = {}
        self._additions = None
        self.named_reads: set[int] = set()                          # uses of os.environ that read or test one name
        self.awaited: set[int] = set()                              # calls that stand directly behind `await`
        self._shown: dict[int, tuple[str | None, bool]] = {}
        self._enclosing_functions = {function.outer for function in program.functions.values() if function.outer is not None}
        self._frames: dict[Summary, Frame] = {}                     # variables of functions that have others inside
        self._lifespan: Value | None = None
        self.behind: dict[str, set] = {}                            # reason for not following -> where the code behind it may be
        self.computed_on: dict[str, set] = {}                       # note of a computed name -> objects it was looked up on
        self.literals = None                                        # finds every text an expression can be; set by the analyzer
        self.starting: set[Function] = set()                        # functions on the way to starting the server, while start-up code is followed
        self.outcomes: dict[int, bool] = {}                         # tests in them with the outcome that leads there
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 12_000))

    # ------------------------------------------------------------ running functions

    def captured(self, function: Function) -> tuple[str, ...]:
        """Variables of enclosing functions that this one, or a function it can call there, reads."""
        if function not in self._captured:
            self._captured[function] = ()
            found: dict[str, None] = {}
            for name in function.free:
                scope = function.outer
                while scope is not None and name not in scope.scope[0]:
                    scope = scope.outer
                if scope is not None:
                    found[name] = None
                    inner = self.names.nested(scope, name)
                    if inner and inner.kind == "function" and inner.target is not function:
                        found.update(dict.fromkeys(self.captured(inner.target)))
            self._captured[function] = tuple(sorted(found))
        return self._captured[function]

    def run(self, function: Function, values: dict[str, Value], frame: Frame | None = None, receiver: str | None = None, cls: Class | None = None) -> Summary:
        """Follow a function called with these values."""
        closure = tuple(self._enclosing(frame, name).uid for name in self.captured(function)) if function.outer is not None and frame is not None else ()
        key = (function, tuple((name, value.uid) for name, value in values.items()), closure, cls, function in self.starting)
        known = self.memo.get(key) or self.draft.get(key)
        if known is not None:
            return known
        active = [act for act in self.stack if act.function is function]
        if active and (len(active) > 2 or any(getattr(act.summary, "key", None) == key for act in active)):
            return self._cut(active[0], function, values)
        same = [act for act in active if act.frame.vars is not None]
        if len(same) > 1:
            return self._cut(active[0], function, values)
        self.visited.add(function)
        act = Act(function, function.module, Frame(function, function.module, frame), len(self.stack))
        act.frame.vars.update(values)
        act.receiver, act.cls = receiver, cls
        before = self.steps
        self.stack.append(act)
        try:
            alive = self.block(function.body, act)
        except Exception:
            self.unfinished = self.unfinished or [item.summary for item in self.stack]
            raise
        finally:
            self.stack.pop()
        summary = act.summary
        if alive:
            act.exits.append((self.pool.none, act.seen))
        summary.returns = bool(act.exits)
        summary.result = self.pool.join(*[value for value, _ in act.exits]) if act.exits else self.pool.nothing
        if act.yields:
            produced = self.pool.join(*act.yields)
            manager = function.decorated_with("contextmanager", "asynccontextmanager")
            summary.result, summary.returns = produced if manager else self.pool.seq("list", (), produced), True
        if act.exits:
            labels = set.intersection(*[set(seen) for _, seen in act.exits])
            summary.passed = {label: checks for label in sorted(labels) if (checks := frozenset.intersection(*[seen[label] for _, seen in act.exits]))}
        if receiver is not None and act.vars.get(receiver) is not None and act.vars[receiver] is not values.get(receiver) and receiver not in act.rebound:
            summary.receiver = act.vars[receiver]
        summary.steps = self.steps - before
        if function in self._enclosing_functions:
            self._frames[summary] = act.frame
        if act.low >= act.index:
            self.memo[key] = summary
        else:
            self.draft[key] = summary
            if self.stack:
                self.stack[-1].low = min(self.stack[-1].low, act.low)
        if not self.stack:
            self.draft.clear()
        return summary

    def _cut(self, active: Act, function: Function, values: dict[str, Value]) -> Summary:
        """A recursive call: its effects are those of the call already being followed."""
        self.stack[-1].low = min(self.stack[-1].low, active.index)
        summary = Summary(function)
        summary.result = self.pool.carrying((), *values.values()) if values else self.pool.nothing
        summary.returns = True
        summary.children[active.summary] = {}
        return summary

    def _enclosing(self, frame: Frame | None, name: str) -> Value:
        while frame is not None:
            if name in frame.vars:
                return frame.vars[name]
            frame = frame.parent
        return self.pool.nothing

    def run_unknown(self, function: Function, frame: Frame | None = None, receiver: Value | None = None) -> Summary:
        """Follow a function without knowing its arguments, only their declared types."""
        values, name = {}, None
        parameters = function.parameters
        if function.owner is not None and parameters and not function.decorated_with("staticmethod"):
            name = parameters[0].arg
            values[name] = receiver or (self.pool.of(self.pool.atom(Cls, function.owner, None)) if function.decorated_with("classmethod") else self.instance(function.owner))
            parameters = parameters[1:]
        if frame is None and function.outer is not None:
            frame = self.outer_frame(function)
        for parameter in parameters:
            if function.name == "__init__" and function.owner is not None and not any(isinstance(atom, (Obj, Cls)) for atom in self.typed(parameter.annotation, function).atoms):
                # Decided where the object is made, which is code or configuration and not the caller of a tool.
                values[parameter.arg] = self.pool.of(self.pool.atom(Unknown, "env", f"{function.owner.name}({parameter.arg})"))
                continue
            values[parameter.arg] = self.typed(parameter.annotation, function) if parameter.annotation is not None else self.pool.of(self.pool.atom(Unknown, "param", parameter.arg))
        spec = function.node.args
        if spec.vararg:
            values[spec.vararg.arg] = self.pool.seq("tuple", (), self.pool.anything)
        if spec.kwarg:
            values[spec.kwarg.arg] = self.pool.map((), self.pool.anything)
        return self.run(function, values, frame, name, function.owner)

    def outer_frame(self, function: Function) -> Frame:
        """The variables around a nested function, from following the outer function without known arguments."""
        return self._frames.get(self.run_unknown(function.outer)) or Frame(function.outer, function.module)

    # ------------------------------------------------------------ statements

    def block(self, statements: list[ast.stmt], act: Act) -> bool:
        """Follow statements in order; False when the code never gets past them."""
        for statement in statements:
            self.steps += 1
            if self.steps > self.budget:
                raise TooLarge()
            handler = self._statements.get(type(statement).__name__)
            if handler is not None and handler(statement, act) is False:
                return False
            if act.stopped:
                act.stopped = False
                return False
        return True

    def note(self, act: Act | None, node: ast.AST | None, name: str, given=None, receiver: Value | None = None) -> None:
        """Remember a call for the list of everything the tool calls."""
        if act is None or not isinstance(node, (ast.Call, ast.Subscript)):
            return
        call = Call(name, receiver, tuple(given.positional), tuple(given.keywords.items()), given.star, given.spread, id(node) in self.awaited, given.nodes)
        known = act.summary.calls.get((id(node), name))
        act.summary.calls[(id(node), name)] = call if known is None else known.joined(call, self.pool)

    def s_Expr(self, node, act):
        self.ev(node.value, act)

    def s_Assign(self, node, act):
        value = self.bake(self.ev(node.value, act), act)
        for target in node.targets:
            self.assign(target, value, act)

    def s_AnnAssign(self, node, act):
        if node.value is not None:
            value = self.bake(self.ev(node.value, act), act)
            if not value.atoms and not value.taint:
                value = self.pool.with_weak(self.typed(node.annotation, act.function, act.module), value.weak)
            self.assign(node.target, value, act)

    def s_AugAssign(self, node, act):
        load = node.target
        before = self.ev(load, act)
        value = self.bake(self.combine(node.op, before, self.ev(node.value, act)), act)
        self.assign(node.target, value, act)

    def s_Return(self, node, act):
        value = self.bake(self.ev(node.value, act), act) if node.value is not None else self.pool.none
        act.exits.append((value, act.seen))
        return False

    def s_Raise(self, node, act):
        for part in (node.exc, node.cause):
            if part is not None:
                self.ev(part, act)
        return False

    def s_Assert(self, node, act):
        self.test(node.test, act)
        self.assume(node.test, True, act)

    def s_Delete(self, node, act):
        pass

    def s_If(self, node, act):
        outcome = self.test(node.test, act)
        outcome = self.outcomes.get(id(node.test), outcome)
        if outcome is not None:
            return self.block(node.body if outcome else node.orelse, act)
        before = act.save()
        self.assume(node.test, True, act)
        first = self.block(node.body, act)
        after = act.save()
        act.restore(before)
        self.assume(node.test, False, act)
        second = self.block(node.orelse, act)
        if first and second:
            self.merge(act, after)
        elif first:
            act.restore(after)
        return first or second

    def merge(self, act: Act, other: tuple[dict, dict]) -> None:
        """Continue with what may hold after either of two routes."""
        variables, seen = other
        mine = act.vars
        for name, value in variables.items():
            here = mine.get(name)
            if here is None:
                mine[name] = value
            elif here is not value:
                mine[name] = self.pool.join(here, value)
        act.seen = {label: checks & seen[label] for label, checks in act.seen.items() if label in seen}

    def s_While(self, node, act):
        if self.test(node.test, act) is False:
            return self.block(node.orelse, act)
        endless = isinstance(node.test, ast.Constant) and bool(node.test.value)
        before = act.save()
        act.loops.append([])
        for _ in range(2 if len(act.loops) < 3 else 1):
            self.assume(node.test, True, act)
            alive = self.block(node.body, act)
            start = {name: value.uid for name, value in before[0].items()}
            if alive:
                act.loops[-1].append(act.save())
            settled = all(start.get(name) == value.uid for name, value in act.vars.items())
            act.restore(before)
            for state in act.loops[-1]:
                variables, _ = state
                self.merge(act, (variables, act.seen))
            if settled:
                break
            before = act.save()
            self.test(node.test, act)
        states = act.loops.pop()
        if endless and not states:
            return False
        if not endless:
            self.assume(node.test, False, act)
        return self.block(node.orelse, act)

    def s_For(self, node, act):
        items, element = self.iterate(self.ev(node.iter, act))
        if items is not None and len(items) <= self.unroll:
            for item in items:
                act.loops.append([])
                self.assign(node.target, item, act)
                alive = self.block(node.body, act)
                states = act.loops.pop()
                alive = self._after_round(act, alive, states)
                if not alive:
                    return False
            return self.block(node.orelse, act)
        before = act.save()
        for _ in range(2):
            act.loops.append([])
            self.assign(node.target, element, act)
            alive = self.block(node.body, act)
            states = act.loops.pop()
            if not self._after_round(act, alive, states):       # every round returns or raises, but there may be none
                act.restore(before)
                break
            settled = all(name in before[0] and before[0][name] is value for name, value in act.vars.items())
            seen = act.seen                                      # checks in the loop hold for every element that was used
            self.merge(act, (before[0], seen))
            if settled or len(act.loops) > 1 or not self._carried(node):
                break
            before = act.save()
        return self.block(node.orelse, act)

    s_AsyncFor = s_For

    def _after_round(self, act: Act, alive: bool, states: list) -> bool:
        if not alive:
            if not states:
                return False
            act.restore(states[0])
            states = states[1:]
        for state in states:
            self.merge(act, state)
        return True

    @staticmethod
    def _carried(node: ast.For) -> bool:
        """Does a later round use a variable that an earlier round changed?"""
        if not hasattr(node, "carried"):
            first: dict[str, tuple] = {}
            loads: dict[str, tuple] = {}
            for statement in node.body:
                for child in ast.walk(statement):
                    if isinstance(child, ast.Name):
                        place = (child.lineno, child.col_offset)
                        table = loads if isinstance(child.ctx, ast.Load) else first
                        table[child.id] = min(table.get(child.id, place), place)
            node.carried = any(name in loads and loads[name] <= place for name, place in first.items())
        return node.carried

    def s_Continue(self, node, act):
        if act.loops:
            act.loops[-1].append(act.save())
        return False

    s_Break = s_Continue

    def s_With(self, node, act):
        if any(self._swallows(item.context_expr, act) for item in node.items):
            before = act.save()                                 # an error in the block, such as one from a check, ends it and goes on behind it
            self._with(node, act)
            after = act.save()
            act.restore(before)
            self.merge(act, after)
            return True
        return self._with(node, act)

    def _swallows(self, node: ast.expr, act: Act) -> bool:
        """`with suppress(ValueError):`, or an own context manager whose `__exit__` can return something true."""
        target = node.func if isinstance(node, ast.Call) else node
        ref = self.names.dotted(target, act.function, act.module)
        if ref.kind == "library":
            return ref.name in ("contextlib.suppress", "anyio.CancelScope")
        leave = [self.names.method(ref.target, name) for name in ("__exit__", "__aexit__")] if ref.kind == "class" else []
        if any(isinstance(item, ast.Return) and item.value is not None and not (isinstance(item.value, ast.Constant) and not item.value.value) for method in leave if method for item in own_nodes(method.node)):
            return True
        if ref.kind == "function" and ref.target.decorated_with("contextmanager", "asynccontextmanager"):
            return any(isinstance(item, (ast.Try, getattr(ast, "TryStar", ast.Try))) and any(ending(handler.body) != "raise" for handler in item.handlers) and any(isinstance(inner, ast.Yield) for part in item.body for inner in ast.walk(part))
                       for item in own_nodes(ref.target.node))
        return False

    def _with(self, node, act):
        for item in node.items:
            value = self.enter(self.ev(item.context_expr, act), act, item.context_expr)
            if item.optional_vars is not None:
                self.assign(item.optional_vars, self.bake(value, act), act)
        return self.block(node.body, act)

    s_AsyncWith = s_With

    def s_Try(self, node, act):
        before = act.save()
        alive = self.block(node.body, act)
        middle = act.save()
        if alive:
            alive = self.block(node.orelse, act)
        ends = [act.save()] if alive else []
        for handler in node.handlers:
            act.restore(before)
            self.merge(act, (middle[0], act.seen))
            if handler.name:
                act.vars[handler.name] = self.pool.of(self.pool.atom(Unknown, "error", ""))
            if self.block(handler.body, act):
                ends.append(act.save())
        if ends:
            act.restore(ends[0])
            for state in ends[1:]:
                self.merge(act, state)
        else:
            act.restore(before)
        if any(isinstance(item, (ast.Return, ast.Break, ast.Continue)) for statement in node.finalbody for item in own_nodes(statement)):
            self.merge(act, before)                             # it runs after an error too, and leaving here drops the error
        return self.block(node.finalbody, act) and bool(ends)

    s_TryStar = s_Try

    def s_FunctionDef(self, node, act):
        key = f"{act.function.key if act.function else act.module.name}.{node.name}"
        function = self.program.functions.get(key)
        while function is not None and function.node is not node:
            key += "'"
            function = self.program.functions.get(key)
        if function is None:
            return
        value = self.pool.of(self.pool.atom(Func, function, None, act.frame if act.function else None, None))
        act.vars[node.name] = value
        act.vars[node.name] = self.decorate(value, function, act)

    s_AsyncFunctionDef = s_FunctionDef

    def s_ClassDef(self, node, act):
        key = f"{act.function.key if act.function else act.module.name}.{node.name}"
        cls = self.program.classes.get(key)
        if cls is not None:
            act.vars[node.name] = self.pool.of(self.pool.atom(Cls, cls, act.frame if act.function else None))
            for decorator in reversed(node.decorator_list):     # a decorator may register the class
                if self.names.dotted(decorator.func if isinstance(decorator, ast.Call) else decorator, act.function, act.module).kind in ("function", "unknown"):
                    self.apply(self.ev(decorator, act), self.given([act.vars[node.name]]), act, decorator)

    def s_Import(self, node, act):
        for alias in node.names:
            if alias.name != "*":
                act.vars[bound_as(node, alias)] = self.of_ref(self.names.imported(node, alias, act.module, 0), act)

    s_ImportFrom = s_Import

    # ------------------------------------------------------------ tests and checks

    def test(self, node: ast.expr, act: Act) -> bool | None:
        """Outcome of a condition if it is known. Remembers which arguments each part looks at."""
        if isinstance(node, ast.BoolOp):
            stop = isinstance(node.op, ast.Or)
            outcomes = []
            for value in node.values:
                outcomes.append(self.test(value, act))
                if outcomes[-1] is stop:
                    break
            return stop if stop in outcomes else None if None in outcomes else not stop
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self.test(node.operand, act)
            return None if inner is None else not inner
        value = self.ev(node, act)
        act.labels[id(node)] = value.labels
        act.summary.asked.setdefault(id(node), set()).update(value.labels)
        outcome = self.truth(value)
        decided = act.summary.decided
        wanted = outcome if value.tool else None
        decided[id(node)] = wanted if decided.get(id(node), wanted) == wanted else None
        return outcome

    def assume(self, test: ast.expr, holds: bool, act: Act) -> None:
        """From here on the condition holds (or does not): note it as a check on the arguments it looks at."""
        if not any(act.labels.get(id(node)) for node in self._leaves(test)):
            return
        decided = {key: value for key, value in act.summary.decided.items() if value is not None}
        for condition in self.checks.conditions(act.function, act.module, test, not holds, decided):
            labels = dict.fromkeys(label for origin in condition.origins for label in act.labels.get(id(origin), ()))
            if not labels:
                continue
            limit, owners = self._limit(condition, act) if condition.bound else (None, ())
            for label in labels:
                check = self.pool.check("if:" + condition.text, condition.strict, limit if label in owners else None)
                act.seen[label] = act.seen.get(label, frozenset()) | {check}

    def _leaves(self, node: ast.expr) -> Iterable[ast.expr]:
        if isinstance(node, ast.BoolOp):
            for value in node.values:
                yield from self._leaves(value)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            yield from self._leaves(node.operand)
        else:
            yield node

    def _limit(self, condition, act: Act) -> tuple[tuple | None, tuple[str, ...]]:
        """The limit a check applies, when a proxy could apply it to the argument as the caller sent it."""
        kind, tested, bound = condition.bound
        summary, seen = act.summary, act.seen
        act.summary, act.seen = Summary(act.function), dict(seen)   # a copy of code that was followed where it stands: nothing new to record
        try:
            value, allowed = self.ev(tested, act), self.ev(bound, act)
        except RecursionError:
            return None, ()
        finally:
            act.summary, act.seen = summary, seen
        source = ast.unparse(bound)[:200]
        if kind == "folder":
            folder = fixed_folder(literal_text(allowed))
            return ("folder", folder, (), source, joined(value, folder)), tuple(label for label, _, opaque in value.deep if not opaque)
        if value.exact is None:
            return None, ()
        entries = self.keys(allowed)
        return (("values", None, tuple(sorted(entries)), source), (value.exact,)) if entries and all(isinstance(entry, str) for entry in entries) else (None, ())

    portable = staticmethod(fixed_folder)

    def keys(self, table: Value) -> list | None:
        """Everything a fixed list or table contains."""
        table = self.opened(table)
        found = []
        for atom in table.atoms:
            if isinstance(atom, Seq) and atom.more is None and all(len(constants(item)) == 1 for item in atom.items):
                found += [constants(item)[0] for item in atom.items]
            elif type(atom).__name__ == "Map" and atom.more is None and atom.spread is None:
                found += [key for key, _, _ in atom.entries]
            else:
                return None
        return found if table.atoms and not table.taint else None

    def bake(self, value: Value, act: Act) -> Value:
        """Keep the checks passed so far with the value itself, for when the variable outlives a loop round."""
        if not value.taint or not act.seen:
            return value
        taint = tuple((label, checks | act.seen[label] if label in act.seen else checks, opaque) for label, checks, opaque in value.taint)
        return self.pool.with_taint(value, taint) if taint != value.taint else value

    def each(self, act: Act, runs: list) -> list[Value]:
        """Follow several functions one call may go to. Only the checks that all of them make count behind it."""
        if len(runs) == 1:
            return [runs[0]()]
        before, stopped, seen, results = act.seen, act.stopped, [], []
        for run in runs:
            act.seen, act.stopped = dict(before), False
            results.append(run())
            if not act.stopped:
                seen.append(act.seen)
        act.stopped = stopped or not seen
        act.seen = {label: frozenset.intersection(*[state[label] for state in seen]) for label in (seen[0] if seen else before) if all(label in state for state in seen)} if seen else before
        return results

    # ------------------------------------------------------------ recording

    def reach(self, kind: str | None, call: str, target: Value, act: Act, node: ast.AST, marks: Iterable[Check] = (), place: str | None = None) -> None:
        """Record an operation (or with kind None an unknown call) on a target."""
        file, line = act.module.path, getattr(node, "lineno", 0)
        found = target.deep
        if not found:
            if kind is None:
                return
            text, fixed = self.describe(target) if place is None else (place, True)
            entry = Reached(None, kind, call, frozenset(), False, fixed, text, file, line)
            act.summary.sites.setdefault((kind, call, text, fixed), {})[id(node)] = node
            known = act.summary.fixed.get((kind, call, text, fixed))
            if known is None or (file, line) < (known.file, known.line):
                act.summary.fixed[(kind, call, text, fixed)] = entry
            return
        marks = frozenset(marks)
        vague = any(check.text.endswith("chosen by the code") or "<configured: not in the code>" in check.text for check in marks if check.text.startswith("start:"))
        for label, checks, opaque in found:
            act.summary.sites.setdefault((label, kind, call), {})[id(node)] = node
            if vague:
                act.summary.vague.add((label, kind, call))
            self._add(act.summary, Reached(label, kind, call, checks | marks | act.seen.get(label, frozenset()), opaque, False, None, file, line))

    @staticmethod
    def _add(summary: Summary, entry: Reached) -> None:
        key = (entry.argument, entry.kind, entry.call)
        known = summary.reached.get(key)
        if known is not None and known != entry:
            first = min((known.file, known.line), (entry.file, entry.line))
            entry = Reached(*key, known.checks & entry.checks, known.opaque and entry.opaque, False, None, *first)
        summary.reached[key] = entry

    def absorb(self, summary: Summary, act: Act, passes: bool = True, node: ast.AST | None = None) -> None:
        """Take over what a called function has shown."""
        act.summary.children.setdefault(summary, {})[id(node)] = node
        act.summary.height = max(act.summary.height, summary.height + 1)
        for entry in summary.reached.values():
            seen = act.seen.get(entry.argument)
            self._add(act.summary, entry._replace(checks=entry.checks | seen) if seen else entry)
        if passes:
            for label, checks in summary.passed.items():
                act.seen[label] = act.seen.get(label, frozenset()) | checks

    def problem(self, code: str, act: Act, text: str, behind: Iterable = ()) -> None:
        """Something that could not be followed and could matter. The text has no line numbers, so versions stay comparable.
        `behind`: modules, classes or uses that say which local code it may be; empty when nothing is known about it."""
        where = act.function.key if act.function else act.module.name
        reason = f"{code} {where}: {text}"
        act.summary.problems[reason] = None
        self.behind.setdefault(reason, set()).update(behind or ("near",))
        self.unresolved(code, act, None, text)

    def unresolved(self, code: str, act: Act, node: ast.AST | None, text: str) -> None:
        line = f":{node.lineno}" if node is not None and hasattr(node, "lineno") else ""
        act.summary.unresolved[f"{code}: {act.module.path}{line}: {text}"] = None

    def folder_raise(self, node: ast.Call, act: Act) -> None:
        """`x.relative_to(folder)` lets only paths inside the folder through, unless the error is swallowed."""
        test = inside_test(node)
        act.labels[id(test)] = self.ev(node.func.value, act).labels
        act.summary.asked.setdefault(id(test), set()).update(act.labels[id(test)])
        self.assume(test, True, act)
