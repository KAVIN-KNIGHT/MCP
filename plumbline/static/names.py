"""What a name in the source refers to, found without running anything: a local variable, a function, a class, a
constant of some module, or something from a library. Imports are followed to where the thing is defined."""
import ast
from typing import NamedTuple

from plumbline.static.library import BUILTINS, canonical
from plumbline.static.source import FUNCTIONS, Class, Function, Module, Program, own_statements

MAX_HOPS = 12


class Ref(NamedTuple):
    """kind: local, function, class, module, constant, library, builtin or unknown."""
    kind: str
    target: object = None           # Function, Class, Module, or for constants the Module that defines it
    name: str = ""                  # original name, dotted for libraries


UNKNOWN = Ref("unknown")


def bound_as(statement: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
    return alias.asname or (alias.name.split(".")[0] if isinstance(statement, ast.Import) else alias.name)


class Names:
    def __init__(self, program: Program):
        self.program = program
        self._module: dict[tuple[str, str], Ref] = {}
        self._imports: dict[Function, dict[str, Ref]] = {}
        self._ancestry: dict[Class, tuple[list[Class], list[str]]] = {}

    def resolve(self, name: str, function: Function | None, module: Module) -> Ref:
        scope = function
        while scope is not None:
            if name in scope.scope[0]:
                return self.nested(scope, name) or self.local_imports(scope).get(name) or Ref("local", scope, name)
            scope = scope.outer
        return self.in_module(module, name)

    def nested(self, function: Function, name: str) -> Ref | None:
        """A function or class defined inside a function."""
        found = self.program.functions.get(f"{function.key}.{name}")
        if found is not None and found.outer is function:
            return Ref("function", found, name)
        found = self.program.classes.get(f"{function.key}.{name}")
        return Ref("class", found, name) if found is not None and found.outer is function else None

    def local_imports(self, function: Function) -> dict[str, Ref]:
        """Names a function imports itself."""
        if function not in self._imports:
            found = self._imports[function] = {}
            for statement in own_statements(function.body):
                if isinstance(statement, (ast.Import, ast.ImportFrom)):
                    for alias in statement.names:
                        found[bound_as(statement, alias)] = self.imported(statement, alias, function.module, 0)
        return self._imports[function]

    def in_module(self, module: Module, name: str, hops: int = 0) -> Ref:
        key = (module.name, name)
        if key not in self._module:
            self._module[key] = UNKNOWN                     # guards against modules that import each other
            self._module[key] = self._in_module(module, name, hops)
        return self._module[key]

    def _in_module(self, module: Module, name: str, hops: int) -> Ref:
        if hops > MAX_HOPS:
            return UNKNOWN
        imported = UNKNOWN
        for statement in module.touched.get(name, ()):
            for inner in own_statements([statement]):
                if isinstance(inner, FUNCTIONS) and inner.name == name and name in module.functions:
                    return Ref("function", module.functions[name][0], name)
                if isinstance(inner, ast.ClassDef) and inner.name == name and name in module.classes:
                    return Ref("class", module.classes[name][0], name)
                if isinstance(inner, (ast.Import, ast.ImportFrom)) and imported.kind == "unknown":
                    for alias in inner.names:
                        if bound_as(inner, alias) == name:
                            imported = self.imported(inner, alias, module, hops)
        if imported.kind != "unknown":
            return imported
        if name in module.touched:
            return Ref("constant", module, name)
        libraries = []
        for star, level in module.stars:
            target = self.program.module_for(self.program.absolute(module, star, level), module, bool(level))
            if target is None:
                libraries.append(star)
                continue
            found = self.in_module(target, name, hops + 1)
            if found.kind not in ("unknown", "builtin"):
                return found
        if name in BUILTINS:
            return Ref("builtin", None, name)
        return Ref("library", None, canonical(f"{libraries[0]}.{name}")) if len(libraries) == 1 else UNKNOWN

    def imported(self, statement: ast.Import | ast.ImportFrom, alias: ast.alias, module: Module, hops: int) -> Ref:
        program = self.program
        if isinstance(statement, ast.Import):
            dotted = alias.name if alias.asname else alias.name.split(".")[0]
            target = program.module_for(dotted, module)
            return Ref("module", target, dotted) if target else Ref("library", None, canonical(dotted))
        source = program.absolute(module, statement.module or "", statement.level)
        relative = bool(statement.level)
        target = program.module_for(source, module, relative)
        if target is not None and target is not module:
            found = self.in_module(target, alias.name, hops + 1)
            if found.kind not in ("unknown", "builtin"):
                return found
        inner = program.module_for(f"{source}.{alias.name}", module, relative)
        if inner is not None:
            return Ref("module", inner, f"{source}.{alias.name}")
        if target is not None or relative or program.unread_import(source, module, relative):
            return Ref("unknown", target, f"{source}.{alias.name}")
        return Ref("library", None, canonical(f"{source}.{alias.name}"))

    # -------------------------------------------------------- attributes

    def member(self, owner: Ref, name: str) -> Ref:
        """What `owner.name` refers to, for modules, classes and libraries."""
        if owner.kind == "module":
            found = self.in_module(owner.target, name)
            if found.kind not in ("unknown", "builtin"):
                return found
            inner = self.program.modules.get(f"{owner.target.name}.{name}")
            return Ref("module", inner, name) if inner else UNKNOWN
        if owner.kind == "library":
            return Ref("library", None, canonical(f"{owner.name}.{name}"))
        if owner.kind == "class":
            method = self.method(owner.target, name)
            return Ref("function", method, name) if method else UNKNOWN
        return UNKNOWN

    def dotted(self, node: ast.expr, function: Function | None, module: Module) -> Ref:
        """What a chain such as `config.limits.MAX` refers to."""
        if isinstance(node, ast.Name):
            return self.resolve(node.id, function, module)
        if isinstance(node, ast.Attribute):
            return self.member(self.dotted(node.value, function, module), node.attr)
        return UNKNOWN

    # -------------------------------------------------------- classes

    def bases(self, cls: Class) -> list[Ref]:
        return [self.dotted(base.value if isinstance(base, ast.Subscript) else base, cls.outer, cls.module) for base in cls.node.bases]

    def ancestry(self, cls: Class) -> tuple[list[Class], list[str]]:
        """The class and its local ancestors in lookup order, and the library classes among its ancestors."""
        if cls not in self._ancestry:
            order, libraries = [], []

            def visit(current: Class) -> None:
                if current in order or len(order) > 60:
                    return
                order.append(current)
                for base in self.bases(current):
                    if base.kind == "class":
                        visit(base.target)
                    elif base.name != "object":
                        libraries.append(base.name or "unknown")

            visit(cls)
            self._ancestry[cls] = order, libraries
        return self._ancestry[cls]

    def plain(self, cls: Class) -> bool:
        """Is an object of this class only what its attributes and methods say? Not so for a kind of text, tuple or enum,
        nor for a class whose methods a library calls."""
        return all(name.rpartition(".")[2] in ("object", "Generic", "Protocol", "ABC", "BaseModel", "BaseSettings") for name in self.ancestry(cls)[1])

    def method(self, cls: Class, name: str) -> Function | None:
        return next((ancestor.methods[name][-1] for ancestor in self.ancestry(cls)[0] if name in ancestor.methods), None)
