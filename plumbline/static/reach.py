"""Bounded local AST reachability. Never imports or executes scanned source."""
import ast
from pathlib import Path

from plumbline.common.schemas import Observed, Sink

IGNORED = {".venv", "venv", ".git", ".plumbline", "__pycache__", "node_modules"}
PURE_BUILTINS = {"str", "int", "float", "len", "dict", "list", "tuple", "set", "range", "bool", "min", "max", "abs", "sum", "sorted", "enumerate", "zip", "isinstance", "print"}


def body_nodes(statements):
    """Visit executable handler statements, not dormant nested bodies."""
    for node in statements:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield from body_nodes(ast.iter_child_nodes(node))


class Analyzer:
    def __init__(self, root: Path, max_depth: int = 6):
        self.root, self.max_depth = root, max_depth
        self.modules, self.functions, self.imports = {}, {}, {}
        self.rebound_globals = {}
        self.parse_errors = []
        paths = sorted(p for p in root.rglob("*.py") if not any(part in IGNORED for part in p.relative_to(root).parts))
        if len(paths) > 300:
            self.parse_errors.append("SOURCE_FILE_LIMIT: more than 300 Python files")
        for path in paths[:300]:
            if path.is_symlink() or path.stat().st_size > 2_000_000:
                self.parse_errors.append(f"SOURCE_LIMIT: {path.relative_to(root).as_posix()}")
                continue
            module = path.relative_to(root).with_suffix("").as_posix().replace("/", ".")
            if module.endswith(".__init__"):
                module = module[:-9]
            try:
                tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            except (SyntaxError, UnicodeError) as exc:
                self.parse_errors.append(f"SOURCE_PARSE: {path.name}: {type(exc).__name__}")
                continue
            self.modules[module] = (path, tree)
            self.imports[module] = self._imports(tree.body, module, path.name == "__init__.py")
            self.rebound_globals[module] = {
                child.id for statement in tree.body if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                for child in ast.walk(statement) if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store)
            }
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[f"{module}.{node.name}"] = node

    def _imports(self, statements, module, is_package=False):
        result = {}
        for node in statements:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    result[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                prefix = node.module or ""
                if node.level:
                    parts = module.split(".") if is_package else module.split(".")[:-1]
                    if node.level > 1:
                        parts = parts[:-(node.level - 1)]
                    prefix = ".".join(parts + ([prefix] if prefix else []))
                for alias in node.names:
                    result[alias.asname or alias.name] = f"{prefix}.{alias.name}".strip(".")
        return result

    @staticmethod
    def name(node, aliases):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return Analyzer.name(node.value, aliases) + "." + node.attr
        return ast.unparse(node)

    def analyze(self, entry: str) -> Observed:
        sinks, unresolved, visited = {}, list(self.parse_errors), set()

        def visit(key, depth):
            if key in visited:
                return
            if depth > self.max_depth:
                unresolved.append(f"DEPTH_LIMIT: {key}")
                return
            node = self.functions.get(key)
            if node is None:
                unresolved.append(f"HANDLER_UNRESOLVED: {key}")
                return
            visited.add(key)
            module = key.rsplit(".", 1)[0]
            path, _ = self.modules[module]
            file = path.relative_to(self.root).as_posix()
            nodes = list(body_nodes(node.body))
            aliases = dict(self.imports[module])
            aliases.update(self._imports(nodes, module))
            bound = {arg.arg for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
            bound.update(arg.arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None)
            bound.update(self.rebound_globals[module])
            bound.update(child.id for child in nodes if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store))
            for name in bound:
                aliases.pop(name, None)

            def add(kind, line):
                sinks[(kind, file, line)] = Sink(kind=kind, file=file, line=line)

            for child in nodes:
                if isinstance(child, ast.Attribute) and self.name(child, aliases) == "os.environ":
                    add("credential_read", child.lineno)
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and self.name(child, aliases) == "os.environ":
                    add("credential_read", child.lineno)
                if not isinstance(child, ast.Call):
                    continue
                fn = self.name(child.func, aliases)
                receiver = child.func
                while isinstance(receiver, ast.Attribute):
                    receiver = receiver.value
                if isinstance(receiver, ast.Name) and receiver.id in bound and receiver.id in self.imports[module]:
                    unresolved.append(f"SHADOWED_IMPORT: {file}:{child.lineno}: {fn}")
                    continue
                if isinstance(child.func, ast.Name) and child.func.id in bound:
                    unresolved.append(f"DYNAMIC_CALL: {file}:{child.lineno}: {fn}")
                    continue
                local = f"{module}.{fn}"
                if fn in self.functions or local in self.functions:
                    visit(fn if fn in self.functions else local, depth + 1)
                    continue
                kinds, unknown = self.call_sinks(child, fn)
                for kind in kinds:
                    add(kind, child.lineno)
                if unknown:
                    unresolved.append(f"UNRESOLVED_CALL: {file}:{child.lineno}: {fn}")

        visit(entry, 0)
        return Observed(sinks=list(sinks.values()), unresolved_calls=len(unresolved), unresolved_evidence=unresolved, analyzed_functions=sorted(visited))

    @staticmethod
    def call_sinks(call: ast.Call, fn: str) -> tuple[list[str], bool]:
        if fn == "open" or fn == "io.open" or fn.endswith(".open"):
            mode = next((kw.value for kw in call.keywords if kw.arg == "mode"), None)
            if mode is None and len(call.args) > 1:
                mode = call.args[1]
            if fn.endswith(".open") and fn != "io.open":
                return ["fs_read", "fs_write"], True
            if any(kw.arg is None for kw in call.keywords):
                return ["fs_read", "fs_write"], True
            if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
                return ["fs_read", "fs_write"], True
            value = mode.value if mode is not None else "r"
            return (["fs_write"] if any(flag in value for flag in "wax+") else ["fs_read"]), False
        if fn in {"eval", "exec", "os.system", "os.popen"} or fn.startswith("subprocess."):
            return ["exec"], fn in {"eval", "exec"}
        if fn in {"os.remove", "os.unlink", "os.rmdir", "shutil.rmtree"} or fn.endswith(".unlink"):
            return ["fs_delete"], False
        if fn in {"os.rename", "os.replace", "shutil.move", "shutil.copy", "shutil.copy2"}:
            return ["fs_write"], False
        if fn in {"os.getenv", "os.environ.get"}:
            return ["credential_read"], False
        if fn.startswith(("requests.", "httpx.")):
            method = fn.rsplit(".", 1)[-1]
            if method in {"get", "head", "options"}:
                return ["network_read"], False
            if method in {"post", "put", "patch", "delete"}:
                return ["network_write"], False
            return ["network_read", "network_write"], True
        if fn in {"urllib.request.urlopen", "urllib.request.Request"}:
            return ["network_read", "network_write"], True
        if fn.endswith((".write_text", ".write_bytes", ".write", ".writelines")):
            return ["fs_write"], True
        if fn.endswith((".read_text", ".read_bytes", ".read", ".readlines")):
            return ["fs_read"], True
        if fn in PURE_BUILTINS or fn == "pathlib.Path":
            return [], False
        return [], True
