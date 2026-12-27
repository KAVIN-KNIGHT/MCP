"""Read one server version as text and index its modules, functions, classes and names.

Nothing here imports or runs the scanned code: files are parsed with `ast` and never executed.
"""
import ast
import codecs
import hashlib
import re
import sys
import tokenize
from io import BytesIO
from pathlib import Path, PurePosixPath

from plumbline.common.hashing import IGNORED_PARTS, source_files

MAX_FILES = 3_000
MAX_FILE_CHARS = 3_000_000
# Code that ships with a server but does not serve its tools.
SIDE_FOLDERS = re.compile(r"(^|/)(tests?|testing|examples?|samples?|docs?|benchmarks?|scripts?|evals?|fixtures?|migrations)/|(^|/)(test_[^/]*|[^/]*_test|conftest|setup|noxfile|tasks)\.py$", re.I)
# Methods that change the container they are called on.
MUTATORS = frozenset("append extend insert add update setdefault pop popitem remove discard clear appendleft extendleft popleft sort reverse".split())
# Modules that Python has loaded, or always takes from itself, before a server's folder is searched.
_LOADED_FIRST = frozenset(
    "sys builtins os io abc codecs encodings stat site posixpath ntpath genericpath zipimport marshal time posix nt errno itertools gc atexit faulthandler pwd _abc _ast _codecs _collections _collections_abc "
    "_functools _imp _io _locale _operator _signal _sre _stat _string _symtable _thread _tracemalloc _typing _warnings _weakref _frozen_importlib _frozen_importlib_external _sitebuiltins".split())
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_ASSIGNMENTS = (ast.Assign, ast.AnnAssign, getattr(ast, "TypeAlias", ast.AnnAssign))
_BLOCKS = ("body", "orelse", "finalbody")


# ---------------------------------------------------------------- lowering

class _MatchToIf(ast.NodeTransformer):
    """Rewrite `match` as an if/elif chain, so that every later step only has to know `if`."""

    def __init__(self):
        self.count = 0

    def visit_Match(self, node: ast.Match):
        self.generic_visit(node)
        setup, subject = [], node.subject
        if not isinstance(subject, (ast.Name, ast.Attribute)):
            self.count += 1
            name = f"_subject{self.count}"
            setup.append(ast.copy_location(ast.Assign([ast.Name(name, ast.Store())], subject), node))
            subject = ast.Name(name, ast.Load())
        chain: list[ast.stmt] = []
        for case in reversed(node.cases):
            test, bound = self._pattern(case.pattern, subject)
            body = [ast.Assign([ast.Name(name, ast.Store())], value) for name, value in bound] + case.body
            if case.guard is not None:
                test = case.guard if test is None else ast.BoolOp(ast.And(), [test, case.guard])
            chain = body if test is None else [ast.If(test, body, chain)]
        for statement in chain:
            for child in ast.walk(statement):
                if "lineno" in child._attributes and not hasattr(child, "lineno"):
                    ast.copy_location(child, node)
        return setup + (chain or [ast.copy_location(ast.Pass(), node)])

    def _pattern(self, pattern, subject):
        """The test a pattern makes (None when it always matches) and the names it binds."""
        if isinstance(pattern, ast.MatchValue):
            return ast.Compare(subject, [ast.Eq()], [pattern.value]), []
        if isinstance(pattern, ast.MatchSingleton):
            return ast.Compare(subject, [ast.Is()], [ast.Constant(pattern.value)]), []
        if isinstance(pattern, ast.MatchAs):
            test, bound = (None, []) if pattern.pattern is None else self._pattern(pattern.pattern, subject)
            return test, bound + ([(pattern.name, subject)] if pattern.name else [])
        if isinstance(pattern, ast.MatchOr):
            if all(isinstance(option, ast.MatchValue) for option in pattern.patterns):
                return ast.Compare(subject, [ast.In()], [ast.Tuple([option.value for option in pattern.patterns], ast.Load())]), []
            parts = [self._pattern(option, subject) for option in pattern.patterns]
            tests = [test for test, _ in parts]
            return (None if None in tests else ast.BoolOp(ast.Or(), tests)), [pair for _, bound in parts for pair in bound]
        names = [child.name for child in ast.walk(pattern) if isinstance(child, (ast.MatchAs, ast.MatchStar)) and child.name]
        names += [child.rest for child in ast.walk(pattern) if isinstance(child, ast.MatchMapping) and child.rest]
        if isinstance(pattern, ast.MatchClass):
            return ast.Call(ast.Name("isinstance", ast.Load()), [subject, pattern.cls], []), [(name, subject) for name in names]
        shape = ast.Call(ast.Name("isinstance", ast.Load()), [subject, ast.Name("dict" if isinstance(pattern, ast.MatchMapping) else "list", ast.Load())], [])
        return shape, [(name, subject) for name in names]


class _MapToLoop(ast.NodeTransformer):
    """`all(map(ok, items))` is `all(ok(item) for item in items)`: one form for checks on every element."""

    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        inner = node.args[0] if isinstance(node.func, ast.Name) and node.func.id in ("all", "any") and len(node.args) == 1 else None
        if not (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == "map" and len(inner.args) == 2 and not inner.keywords):
            return node
        test, items = inner.args
        if isinstance(test, ast.Lambda):
            if len(test.args.args) != 1 or test.args.defaults or test.args.vararg or test.args.kwonlyargs or test.args.kwarg:
                return node
            name, element = test.args.args[0].arg, test.body
        elif isinstance(test, (ast.Name, ast.Attribute)):
            name = "_item"
            element = ast.Call(test, [ast.Name(name, ast.Load())], [])
        else:
            return node
        node.args = [ast.GeneratorExp(element, [ast.comprehension(ast.Name(name, ast.Store()), items, [], 0)])]
        for child in ast.walk(node):
            if "lineno" in child._attributes and not hasattr(child, "lineno"):
                ast.copy_location(child, inner)
        return node


# ---------------------------------------------------------------- scopes

def own_statements(statements: list[ast.stmt]):
    """Statements of one scope, including those inside if, for, while, with and try."""
    for statement in statements:
        yield statement
        if isinstance(statement, (*FUNCTIONS, ast.ClassDef)):
            continue
        for field in _BLOCKS:
            block = getattr(statement, field, None)
            if isinstance(block, list):
                yield from own_statements(block)
        for handler in getattr(statement, "handlers", ()):
            yield from own_statements(handler.body)


def own_nodes(node: ast.AST):
    """Every node of one function or statement, without the bodies of functions and classes defined inside it."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if current is not node and isinstance(current, (*FUNCTIONS, ast.ClassDef)):
            stack.extend(current.decorator_list)
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(current))))


def _targets(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del))}


def bound_names(statements: list[ast.stmt]) -> tuple[set[str], set[str], set[str]]:
    """Names a scope binds itself, and the ones it declares global or nonlocal."""
    bound, outer, shared = set(), set(), set()
    for statement in own_statements(statements):
        if isinstance(statement, (*FUNCTIONS, ast.ClassDef)):
            bound.add(statement.name)
            continue
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            bound.update(alias.asname or alias.name.split(".")[0] for alias in statement.names if alias.name != "*")
        elif isinstance(statement, ast.Global):
            shared.update(statement.names)
        elif isinstance(statement, ast.Nonlocal):
            outer.update(statement.names)
        for handler in getattr(statement, "handlers", ()):
            if handler.name:
                bound.add(handler.name)
        for field, value in ast.iter_fields(statement):
            if field in _BLOCKS or field == "handlers":
                continue
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, ast.AST):
                    bound |= _targets(item)
    return bound - outer - shared, shared, outer


class Function:
    """A function, method, nested function or lambda."""
    __slots__ = ("key", "name", "node", "module", "owner", "outer", "body", "order", "_scope", "_free", "_captured")

    def __init__(self, key: str, name: str, node, module: "Module", owner: "Class | None", outer: "Function | None"):
        self.key, self.name, self.node, self.module, self.owner, self.outer = key, name, node, module, owner, outer
        self.body = [ast.copy_location(ast.Return(node.body), node)] if isinstance(node, ast.Lambda) else node.body
        self.order = 0
        self._scope = self._free = self._captured = None

    def __repr__(self):
        return f"<{self.key}>"

    @property
    def is_lambda(self) -> bool:
        return isinstance(self.node, ast.Lambda)

    @property
    def parameters(self) -> list[ast.arg]:
        """Parameters that can be filled by position or name, in order."""
        spec = self.node.args
        return [*spec.posonlyargs, *spec.args, *spec.kwonlyargs]

    @property
    def scope(self) -> tuple[set[str], set[str], set[str]]:
        if self._scope is None:
            bound, shared, outer = bound_names(self.body)
            spec = self.node.args
            bound = bound | {arg.arg for arg in self.parameters} | {arg.arg for arg in (spec.vararg, spec.kwarg) if arg}
            self._scope = bound, shared, outer
        return self._scope

    @property
    def free(self) -> tuple[str, ...]:
        """Names read here, or in functions defined here, that this function does not bind."""
        if self._free is None:
            loads = {child.id for statement in self.body for child in ast.walk(statement) if isinstance(child, ast.Name)}
            self._free = tuple(sorted(loads - self.scope[0]))
        return self._free

    @property
    def decorators(self) -> list[ast.expr]:
        return getattr(self.node, "decorator_list", [])

    def decorated_with(self, *names: str) -> bool:
        return any(last_name(decorator) in names for decorator in self.decorators)


class Class:
    __slots__ = ("key", "name", "node", "module", "outer", "methods", "values", "classes", "annotations", "_writers")

    def __init__(self, key: str, node: ast.ClassDef, module: "Module", outer: Function | None):
        self.key, self.name, self.node, self.module, self.outer = key, node.name, node, module, outer
        self.methods: dict[str, list[Function]] = {}
        self.values: dict[str, list[ast.expr]] = {}
        self.classes: dict[str, Class] = {}
        self.annotations: dict[str, ast.expr] = {}
        self._writers = None

    def __repr__(self):
        return f"<class {self.key}>"

    @property
    def writers(self) -> dict[str, list[Function]]:
        """Methods that assign each attribute of self."""
        if self._writers is None:
            self._writers = {}
            for name in sorted(self.methods):
                for method in self.methods[name]:
                    spec = [*method.node.args.posonlyargs, *method.node.args.args]
                    if not spec:
                        continue
                    receiver = spec[0].arg
                    for child in ast.walk(method.node):
                        if isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Store) and isinstance(child.value, ast.Name) and child.value.id == receiver:
                            found = self._writers.setdefault(child.attr, [])
                            if method not in found:
                                found.append(method)
        return self._writers


class Module:
    __slots__ = ("name", "path", "tree", "package", "stars", "functions", "classes", "touched", "side", "standard", "imports", "writers")

    def __init__(self, name: str, path: str, tree: ast.Module, package: bool):
        self.name, self.path, self.tree, self.package = name, path, tree, package
        self.side = SIDE_FOLDERS.search(path) is not None
        self.standard = ""                                  # name of the standard module that this file stands in front of
        self.stars: list[tuple[str, int]] = []
        self.functions: dict[str, list[Function]] = {}
        self.classes: dict[str, list[Class]] = {}
        self.imports: list[tuple[str, int]] = []            # every import anywhere in the file, for the import graph
        self.touched: dict[str, list[ast.stmt]] = {}        # name -> top-level statements that bind or change it
        self.writers: dict[str, list[Function]] = {}        # name -> functions that assign it with `global`

    def __repr__(self):
        return f"<module {self.name}>"

    def values(self, name: str) -> list[ast.expr]:
        """What top-level assignments, and `type X = ...`, give a name."""
        return [statement.value for statement in self.touched.get(name, ()) if isinstance(statement, _ASSIGNMENTS) and statement.value is not None]


def last_name(node: ast.AST) -> str:
    """Last part of a dotted name, looking through a call: `mcp.tool()` gives "tool"."""
    while isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def root_name(node: ast.AST) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _touches(statement: ast.stmt) -> set[str]:
    """Names a top-level statement binds or changes in place."""
    names, _, _ = bound_names([statement])
    if isinstance(statement, (*FUNCTIONS, ast.ClassDef, ast.Import, ast.ImportFrom)):
        return names
    for inner in own_statements([statement]):
        targets = inner.targets if isinstance(inner, ast.Assign) else [inner.target] if isinstance(inner, (ast.AugAssign, ast.AnnAssign)) else []
        names.update(root for target in targets if isinstance(target, (ast.Subscript, ast.Attribute)) and (root := root_name(target)))
        call = inner.value if isinstance(inner, ast.Expr) else None
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in MUTATORS and (root := root_name(call.func)):
            names.add(root)
    return names


# ---------------------------------------------------------------- the program

class Unreadable(str):
    """A file that takes part but whose code cannot be read, with the reason. The text only serves to notice changes."""
    reason = "SOURCE_READ"

    @classmethod
    def because(cls, reason: str, text: str = "") -> "Unreadable":
        found = cls(text)
        found.reason = reason
        return found


# Encodings in which every ASCII character is written as itself, so that code cannot hide in what looks like a comment.
_ENCODINGS = frozenset(("utf-8", "utf-8-sig", "ascii", "iso8859-1", "iso8859-15", "cp1252"))


def decode(data: bytes) -> str:
    """Source text exactly as Python reads it: byte order mark first, then the encoding line, otherwise UTF-8. Another
    encoding, or bytes that do not fit, make the file unreadable: a guess could show other code than the one that runs."""
    try:
        encoding, _ = tokenize.detect_encoding(BytesIO(data).readline)
        if codecs.lookup(encoding).name not in _ENCODINGS:
            return Unreadable.because("SOURCE_ENCODING", data.decode("latin-1"))
        return data.decode(encoding)
    except (SyntaxError, LookupError, UnicodeError, ValueError):
        return Unreadable.because("SOURCE_ENCODING", data.decode("latin-1"))


def declared_encoding(text: str) -> str | None:
    """Reason not to trust text that somebody else decoded: its encoding line asks for another encoding."""
    try:
        encoding, _ = tokenize.detect_encoding(BytesIO("\n".join(text.split("\n", 2)[:2]).encode("utf-8", "surrogatepass")).readline)
        return None if codecs.lookup(encoding).name in _ENCODINGS else encoding
    except (SyntaxError, LookupError, UnicodeError, ValueError):
        return "unknown"


def read_folder(root: Path) -> tuple[dict[str, str], list[str]]:
    """The files that decide a server's behaviour, as text, and the data files that could not be read."""
    files, problems = {}, []
    for path in source_files(root):
        name = path.relative_to(root).as_posix()
        try:
            if path.stat().st_size > 4 * MAX_FILE_CHARS:
                files[name] = Unreadable.because("SOURCE_LIMIT", str(path.stat().st_size))
                continue
            data = path.read_bytes()
            files[name] = decode(data) if name.endswith(".py") else data.decode("utf-8-sig", "replace")
        except OSError as error:
            files[name] = Unreadable.because("SOURCE_READ", type(error).__name__)
        if isinstance(files[name], Unreadable) and not name.endswith(".py"):
            problems.append(f"{files[name].reason}: {name}")
    return files, problems


def _digest(text: str) -> str:
    """Tells whether a file that could not be read changed between two versions."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


class Program:
    """All modules of one version, with the indexes the analysis needs."""

    def __init__(self, files: dict[str, str], problems: list[str] | None = None):
        self.files = files
        self.problems = list(problems or [])
        self.modules: dict[str, Module] = {}
        self.functions: dict[str, Function] = {}
        self.classes: dict[str, Class] = {}
        self.methods_named: dict[str, list[Function]] = {}
        self.unread: set[str] = set()                       # modules that exist but could not be parsed or were skipped
        self._suffixes: dict[str, list[str]] = {}
        self._importers: dict[tuple[str, str], Module | None] = {}
        self._outside_writes: set[str] | None = None
        self._aside: set[Module] | None = None
        names = sorted(name for name in files if name.endswith(".py") and not any(part in IGNORED_PARTS for part in PurePosixPath(name).parts))
        if len(names) > MAX_FILES:
            self.problems.append(f"SOURCE_FILE_LIMIT: more than {MAX_FILES} Python files")
        for position, path in enumerate(names):
            module, package = self.module_name(path)
            text = files[path]
            strange = declared_encoding(text) if not isinstance(text, Unreadable) else None
            if isinstance(text, Unreadable) or strange:
                self.problems.append(f"{text.reason if not strange else 'SOURCE_ENCODING'}: {path}: this file cannot be read as Python reads it #{_digest(text)}")
                self.unread.add(module)
                continue
            if position >= MAX_FILES or len(text) > MAX_FILE_CHARS:
                if position < MAX_FILES:
                    self.problems.append(f"SOURCE_LIMIT: {path}: {len(text)} characters #{_digest(text)}")
                self.unread.add(module)
                continue
            try:
                tree = ast.parse(text.lstrip("\ufeff"))
                if "map(" in text:
                    tree = _MapToLoop().visit(tree)
                if "match " in text:
                    tree = _MatchToIf().visit(tree)
            except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
                self.problems.append(f"SOURCE_PARSE: {path}: {type(error).__name__} #{_digest(text)}")
                self.unread.add(module)
                continue
            self._index(Module(module, path, tree, package))
        for module in self.modules.values():
            folder, _, last = module.name.rpartition(".")
            if last in sys.stdlib_module_names and last not in _LOADED_FIRST and not (folder in self.modules and self.modules[folder].package):
                module.standard = last
        for name in [*self.modules, *sorted(self.unread)]:
            parts = name.split(".")
            for start in range(len(parts)):
                self._suffixes.setdefault(".".join(parts[start:]), []).append(name)

    @classmethod
    def from_folder(cls, root: Path) -> "Program":
        return cls(*read_folder(root))

    @staticmethod
    def module_name(path: str) -> tuple[str, bool]:
        parts = path[:-3].split("/")
        package = parts[-1] == "__init__"
        if package:
            parts = parts[:-1] or ["__init__"]
        return ".".join(parts), package

    def _index(self, module: Module) -> None:
        self.modules[module.name] = module
        self._scope(module, module.tree.body, module.name, None, None)
        for statement in module.tree.body:
            for name in _touches(statement):
                module.touched.setdefault(name, []).append(statement)
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Constant) and type(node.value) is int and node.value.bit_length() > 4_096:
                node.value = f"a number of {node.value.bit_length()} bits #{_digest(hex(node.value))}"       # too long to be written in digits
            elif isinstance(node, ast.Import):
                module.imports.extend((alias.name, 0) for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module.imports.append((node.module or "", node.level))
                module.imports.extend((f"{node.module}.{alias.name}" if node.module else alias.name, node.level) for alias in node.names)

    def _scope(self, module: Module, statements, prefix: str, owner: Class | None, outer: Function | None) -> None:
        for statement in own_statements(statements):
            if isinstance(statement, FUNCTIONS):
                key = f"{prefix}.{statement.name}"
                while key in self.functions:
                    key += "'"
                function = Function(key, statement.name, statement, module, owner, outer)
                function.order = len(self.functions)
                self.functions[key] = function
                if owner is not None:
                    owner.methods.setdefault(statement.name, []).append(function)
                    self.methods_named.setdefault(statement.name, []).append(function)
                elif outer is None:
                    module.functions.setdefault(statement.name, []).append(function)
                for inner in own_statements(statement.body):
                    if isinstance(inner, ast.Global):
                        for name in inner.names:
                            module.writers.setdefault(name, []).append(function)
                self._scope(module, statement.body, key, None, function)
            elif isinstance(statement, ast.ClassDef):
                key = f"{prefix}.{statement.name}"
                while key in self.classes:
                    key += "'"
                found = Class(key, statement, module, outer)
                self.classes[key] = found
                if owner is not None:
                    owner.classes[statement.name] = found
                elif outer is None:
                    module.classes.setdefault(statement.name, []).append(found)
                for inner in own_statements(statement.body):
                    if isinstance(inner, ast.Assign):
                        for target in inner.targets:
                            for name in _targets(target):
                                found.values.setdefault(name, []).append(inner.value if isinstance(target, ast.Name) else ast.Constant(None))
                    elif isinstance(inner, ast.AnnAssign) and isinstance(inner.target, ast.Name):
                        found.annotations[inner.target.id] = inner.annotation
                        if inner.value is not None:
                            found.values.setdefault(inner.target.id, []).append(inner.value)
                self._scope(module, statement.body, key, found, outer)
            elif isinstance(statement, ast.ImportFrom) and outer is None and owner is None and any(alias.name == "*" for alias in statement.names):
                module.stars.append((statement.module or "", statement.level))

    @property
    def outside_writes(self) -> set[str]:
        """Attribute names assigned on something other than self, so a class cannot vouch for their value."""
        if self._outside_writes is None:
            self._outside_writes = {
                node.attr for module in self.modules.values() for node in ast.walk(module.tree)
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"))
            }
        return self._outside_writes

    # -------------------------------------------------------- imports

    def absolute(self, module: Module, name: str, level: int) -> str:
        """Dotted name an import refers to, with leading dots resolved."""
        if not level:
            return name
        parts = module.name.split(".") if module.package else module.name.split(".")[:-1]
        parts = parts[: len(parts) - (level - 1)] if level > 1 else parts
        return ".".join([*parts, *([name] if name else [])])

    def module_for(self, dotted: str, importer: Module, relative: bool = False) -> Module | None:
        """The local module an import refers to, or None when it is a library."""
        name = self._local_name(dotted, importer.name, relative)
        return self.modules.get(name) if name else None

    def unread_import(self, dotted: str, importer: Module, relative: bool = False) -> bool:
        return self._local_name(dotted, importer.name, relative) in self.unread

    def _local_name(self, dotted: str, importer: str, relative: bool) -> str | None:
        key = (dotted, importer)
        if key not in self._importers:
            self._importers[key] = self._find(dotted, importer, relative)
        return self._importers[key]

    def _find(self, dotted: str, importer: str, relative: bool) -> str | None:
        if not relative and dotted.split(".")[0] in _LOADED_FIRST:
            return None                                         # loaded before the server: a file of that name is never used
        if dotted in self.modules or dotted in self.unread:
            return dotted
        if relative or not dotted:
            return None
        beside = f"{importer.rpartition('.')[0]}.{dotted}"
        if beside in self.modules and self.modules[beside].standard:
            return beside                                       # json.py next to a script comes before the library
        found = self._suffixes.get(dotted, [])
        if not found:
            return None
        own = importer.split(".")

        def importable(name: str) -> bool:
            # The folders before the import name must be a path entry such as src/, not a package.
            prefix = name[: len(name) - len(dotted) - 1]
            return prefix not in self.modules

        def shared(name: str) -> int:
            count = 0
            for left, right in zip(name.split("."), own):
                if left != right:
                    break
                count += 1
            return count

        standard = dotted.split(".")[0] in sys.stdlib_module_names
        good = [name for name in found if importable(name) and not standard]
        # Scripts started from inside a package import their neighbours by bare name.
        good = good or [name for name in found if not standard and name.split(".")[:-1] == own[:-1] and "." not in dotted]
        return min(good, key=lambda name: (-shared(name), len(name), name)) if good else None

    @property
    def aside(self) -> set[Module]:
        """Modules in folders such as tests/ or scripts/ that no other module imports, so they take no part in the server."""
        if self._aside is None:
            taking = [module for module in self.modules.values() if not module.side]
            seen = set(taking) if taking else set(self.modules.values())        # everything lies in such a folder: the rule cannot be used
            while taking:
                for module in self.neighbours(taking.pop()):
                    if module not in seen:
                        seen.add(module)
                        taking.append(module)
            self._aside = set(self.modules.values()) - seen
        return self._aside

    def neighbours(self, module: Module) -> list[Module]:
        """Local modules a module imports, including the packages above them."""
        found = {}
        for name, level in module.imports:
            dotted = self.absolute(module, name, level)
            target = self.module_for(dotted, module, bool(level))
            while target is None and "." in dotted:
                dotted = dotted.rpartition(".")[0]
                target = self.module_for(dotted, module, bool(level))
            if target is not None and target is not module:
                found[target.name] = target
        for name in [module.name, *found]:
            while "." in name:
                name = name.rpartition(".")[0]
                if name in self.modules and self.modules[name] is not module:
                    found[name] = self.modules[name]
        return [found[name] for name in sorted(found)]
