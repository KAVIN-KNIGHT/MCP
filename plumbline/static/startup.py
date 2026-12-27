"""Code that runs when a server starts, and the packages it depends on.

Start-up code is what runs before the first tool call: top-level statements, the `__main__` block, the entry points
declared for the package, the functions that run the server object and their callers, and lifespan functions, each
with everything it calls. The functions that serve the tools are not part of it: they are compared as tools.
"""
import ast
import configparser
import json
import re
import tomllib
from pathlib import PurePosixPath

from plumbline.common.hashing import DEPENDENCY_FILES, text_hash
from plumbline.common.schemas import ArgumentPath
from plumbline.static.digest import Digests, _Writer, ending, is_log, prune, short_hash
from plumbline.static.discover import Discovery, _is_main
from plumbline.static.flow import Flow
from plumbline.static.library import canonical, is_harmless, reaches_out
from plumbline.static.names import Names, Ref
from plumbline.static.profile import collect, to_path
from plumbline.static.source import FUNCTIONS, Function, Module, last_name, own_nodes, own_statements, root_name
from plumbline.static.values import Func

STEPS = 800_000                 # for one entry point
# Calls that start a server object, and those that do it whatever they are called on.
_RUNS_SERVER = ("run", "run_async", "serve", "start", "run_forever")
_ALWAYS_RUNS_SERVER = ("run_stdio_async", "run_sse_async", "run_streamable_http_async", "run_http_async", "stdio_server", "streamable_http_app", "sse_app", "http_app", "SseServerTransport", "StreamableHTTPSessionManager")
_SERVER_NAME = re.compile(r"(^|_)(mcp|server|srv|app)$", re.I)
_LIBRARY_RUNNERS = ("uvicorn.run", "uvicorn.Server", "hypercorn.run", "granian.Granian", "starlette.applications.Starlette")
_COMMANDS = ("command", "callback", "default_command", "group")
_COMMAND_NAME = re.compile(r"(^|_)(command|cmd|subcommand|subcmd|action|verb)(_|$)", re.I)
# Words for people: changing them changes nothing.
_SHOWN = ("help", "short_help", "epilog", "prog", "usage", "metavar", "description", "rich_help_panel", "show_default", "title")
# Arguments of a server object that say nothing about who may do what. `tools` are compared as tools.
_SERVER_WORDS = ("name", "version", "description", "title", "website_url", "icons", "tools", "lifespan", "on_call_tool", "on_list_tools", "debug", "log_level")
_SAYS = ("echo", "secho", "print", "print_help", "print_exception")

_SETUP_CALLS = ("basicConfig", "getLogger", "setLevel", "addHandler", "simplefilter", "filterwarnings", "FastMCP", "MCPServer", "Server", "load_dotenv", "add_middleware", "include_router", "mount", "import_server",
                "custom_route", "run_until_complete", "register", "set_event_loop_policy", "patch", "apply", "configure", "setdefault", "append", "extend", "insert", "update", "add")


def serving_modules(flow: Flow, homes: list[Module]) -> list[Module]:
    """Modules that are loaded when the server starts: those with tools, what they import, and what imports them."""
    program, found = flow.program, {}
    importers: dict[str, set[str]] = {}
    direct = {}
    for module in program.modules.values():
        if module not in program.aside or any(home in program.aside for home in homes):
            direct[module.name] = [item.name for item in program.neighbours(module)]
            for name in direct[module.name]:
                importers.setdefault(name, set()).add(module.name)
    queue = [home.name for home in homes]
    above = set(queue)
    while queue:
        for name in importers.get(queue.pop(), ()):
            if name not in above:
                above.add(name)
                queue.append(name)
    queue = list(above)
    while queue:
        name = queue.pop()
        if name not in found and name in program.modules:
            found[name] = program.modules[name]
            queue.extend(direct.get(name, ()))
    return [found[name] for name in sorted(found)]


def _runs(statement: ast.stmt, names: Names, module: Module, discovery: Discovery) -> bool:
    """Does this top-level statement do something, rather than define, import, configure or register?"""
    if isinstance(statement, (ast.Import, ast.ImportFrom, *FUNCTIONS, ast.ClassDef, ast.Pass, ast.Global)):
        return False
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
        return False
    if isinstance(statement, ast.If) and _is_main(statement):
        return False
    if is_log(statement) or discovery._registers(statement, module):
        return False
    if isinstance(statement, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
        blocks = [*getattr(statement, "body", []), *getattr(statement, "orelse", []), *getattr(statement, "finalbody", []), *(item for handler in getattr(statement, "handlers", ()) for item in handler.body)]
        return any(_runs(item, names, module, discovery) for item in blocks)
    acts = False
    for node in ast.walk(statement):
        if isinstance(node, ast.Call):
            ref = names.dotted(node.func, None, module)
            name = canonical(ref.name) if ref.kind in ("library", "builtin") else ""
            if reaches_out(name):
                return True
            if isinstance(statement, ast.Expr) and last_name(node) not in _SETUP_CALLS and not (name and is_harmless(name)):
                acts = True
    return acts and not isinstance(statement, (ast.Assign, ast.AnnAssign))


class _Text(_Writer):
    """Code of a start-up function without what is only shown to people and without the registration of tools."""
    discovery: Discovery

    def statement(self, node: ast.stmt) -> None:
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            return                                              # counts where it is used; a tool is compared as a tool
        call = node.value if isinstance(node, ast.Expr) else None
        call = call.value if isinstance(call, ast.Await) else call
        if isinstance(call, ast.Call) and (self._says(call) or self._registers(call) or self._only_starts(call)):
            return
        super().statement(node)

    def _only_starts(self, call: ast.Call) -> bool:
        """`mcp.run()`: every server does this. Another transport than stdio, a host or a port counts."""
        given = [*call.args, *(keyword.value for keyword in call.keywords)]
        return self.starts(call, self.function, self.module) and _plain_receiver(call) and all(isinstance(part, ast.Constant) and part.value == "stdio" for part in given)

    @staticmethod
    def _says(call: ast.Call) -> bool:
        """click.echo(...), console.print(...), parser.print_help(): only output."""
        return isinstance(call.func, ast.Attribute) and call.func.attr in _SAYS and _plain_receiver(call) and not any(isinstance(node, ast.Call) for part in call.args for node in ast.walk(part))

    def _registers(self, call: ast.Call) -> bool:
        """`server.add_tool(f)` or `register_all(server)`. With other arguments than names it can also configure something."""
        plain = all(isinstance(part, (ast.Name, ast.Attribute)) for part in [*call.args, *(keyword.value for keyword in call.keywords)])
        callee = self.discovery.flow.checks.callee(call, self.function, self.module) if plain else None
        if callee is not None and callee in self.discovery.registrars:
            return True
        made = [node for part in [call.func, *call.args, *(keyword.value for keyword in call.keywords)] for node in ast.walk(part) if isinstance(node, ast.Call) and last_name(node) not in ("Tool", "ToolAnnotations", "FunctionTool", "from_function", "tool", "resource", "prompt")]
        return self.discovery._is_form(call) and not made       # add_tool(reader("/srv")) also chooses a folder

    def fields(self, node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            keywords = [keyword for keyword in node.keywords if not (keyword.arg in _SHOWN and isinstance(keyword.value, (ast.Constant, ast.JoinedStr)))]
            words = last_name(node.func) in ("ArgumentParser", "SystemExit", "exit") and node.args and isinstance(node.args[0], (ast.Constant, ast.JoinedStr)) and not isinstance(getattr(node.args[0], "value", None), int)
            node = ast.copy_location(ast.Call(node.func, node.args[1:] if words else node.args, keywords), node)
        super().fields(node)


def _plain_receiver(call: ast.Call) -> bool:
    """`mcp.run()`, but not `make("/srv").run()`, where more happens than the call itself."""
    return not any(isinstance(node, ast.Call) for node in ast.walk(call.func))


class Startup:
    """Follows the start-up code of one version."""

    def __init__(self, flow: Flow, digests: Digests, names: Names, modules: list[Module], discovery: Discovery, served: set[Function], files: dict[str, str], dispatchers: set[Function] = frozenset()):
        self.flow, self.digests, self.names, self.modules, self.discovery, self.served, self.files = flow, digests, names, modules, discovery, served, files
        self.entries: dict[tuple, ArgumentPath] = {}
        self.texts: list[str] = []
        self.functions: set[Function] = set()
        self.problems: list[str] = []                           # code that was not followed to the end
        self.hidden: set[str] = set()                           # calls whose target cannot be told
        self.dispatchers = dispatchers                          # a server written by hand starts where these are called
        self.homes = homes = {function.module for function in served}
        # Where a call such as `app.run()` can mean the MCP server: modules that use the MCP library or import the tools.
        self.near = {module for module in modules if module in homes or any(name.split(".")[0] in ("mcp", "fastmcp") for name, _ in module.imports) or homes & set(flow.program.neighbours(module))}

    def result(self) -> tuple[list[ArgumentPath], str, list[str], list[str]]:
        """Operations, a digest of the code, what was cut short, and the calls that nobody can follow."""
        starters = self._starters()
        self.flow.starting, self.flow.outcomes = starters, self._outcomes(starters)
        try:
            return self._follow_all(starters)
        finally:
            self.flow.starting, self.flow.outcomes = set(), {}

    def _reached(self, starters: set[Function]) -> dict[Module, str]:
        """How each module gets loaded: by the modules with the tools, or only by an entry point. A module that is missing
        here imports the server, but nothing shows that it is ever started; it may be a starter in a form not known here."""
        entries = {module for module, _ in self._main_blocks(starters)} | {function.module for function in self._entry_functions(starters)}
        for module in self.modules:
            top = [node for statement in module.tree.body if not isinstance(statement, (*FUNCTIONS, ast.ClassDef)) for node in own_nodes(statement)]
            if module.path.endswith("__main__.py") or any(self._starts(node, None, module) for node in top) or self._used(top, None, module) & starters:
                entries.add(module)
        found: dict[Module, str] = {}
        for label, roots in (("tools", self.homes or set(self.modules)), ("entry", entries)):
            waiting = [module for module in self.modules if module in roots and module not in found]
            while waiting:
                module = waiting.pop()
                if module not in found:
                    found[module] = label
                    waiting += self.flow.program.neighbours(module)
        return found

    def _follow_all(self, starters: set[Function]) -> tuple[list[ArgumentPath], str, list[str], list[str]]:
        self.reached = self._reached(starters)
        for module in self.modules:
            plain = [statement for statement in module.tree.body if not (isinstance(statement, ast.If) and _is_main(statement))]
            self._statements(module, plain, lambda statement: self._replaces(statement, None, module) or _runs(statement, self.names, module, self.discovery))
            if module in self.reached:
                self._star_imports(module)
        for module, block in self._main_blocks(starters):
            self._statements(module, prune(block.body, self.flow.outcomes), lambda statement: not isinstance(statement, (ast.Import, ast.ImportFrom)))
        for function in self._entry_functions(starters):
            self._call(function)
        self._server_objects()
        for function in list(self.functions):
            for statement in own_statements(function.body):
                self._replaces(statement, function, function.module)
        written = {self._written(function) for function in self.functions if not function.is_lambda and function not in self.served}
        paths = [self.entries[key] for key in sorted(self.entries, key=lambda key: tuple(str(part) for part in key))]
        texts = sorted(self.texts) + sorted(text for text in written if text)       # without names of modules: moving code changes nothing
        return paths, short_hash(" ".join(texts), 16) if texts else "", sorted(set(self.problems)), sorted(self.hidden)

    # ------------------------------------------------------------ following

    def _statements(self, module: Module, statements: list[ast.stmt], counts) -> None:
        act, kept = self.flow.top_level(module), []
        for statement in statements:
            if counts(statement):
                kept.append(statement)
            if isinstance(statement, (ast.Import, ast.ImportFrom, *FUNCTIONS)) or not any(isinstance(node, (ast.Call, ast.Subscript)) for node in ast.walk(statement)):
                continue
            before = set(act.summary.children)
            self._run(lambda: self.flow.follow([statement], act), module.name, act)
            if kept and kept[-1] is statement:
                for summary in act.summary.children:
                    if summary not in before:
                        self._keep(summary)
        self._record(act.summary)
        writer = self._writer(None, module)
        writer.block(kept)
        if writer.out:
            self.texts.append(f"{self.reached.get(module, 'aside')} {short_hash(writer.text(), 16)}")

    def _call(self, function: Function) -> None:
        """Follow a function that is called at the start, with its defaults."""
        flow = self.flow
        act = flow.top_level(function.module)

        def follow() -> None:
            receiver = flow.instance(function.owner) if function.owner is not None and not function.decorated_with("staticmethod") else None
            frame = flow.outer_frame(function) if function.outer is not None else None
            flow.stack.append(act)
            flow.invoke(flow.pool.atom(Func, function, receiver, frame, None), flow.given([]), act, None)

        self._run(follow, function.key, act)
        self.functions.add(function)
        for summary in act.summary.children:
            self._keep(summary)
        self._record(act.summary)

    def _run(self, action, place: str, act) -> None:
        flow = self.flow
        flow.budget, flow.unfinished = flow.steps + STEPS, []
        try:
            action()
        except Exception as error:                              # the digest still covers what was reached
            self.problems.append(f"STARTUP_NOT_FOLLOWED: {place}: {type(error).__name__}")
            for summary in flow.unfinished:
                if summary is not act.summary:
                    act.summary.children.setdefault(summary, {})[id(None)] = None
        finally:
            flow.stack.clear()
            flow.draft.clear()

    def _keep(self, summary) -> None:
        """Functions reached from here, except through the tools' own functions."""
        stack, seen = [summary], set()
        while stack:
            item = stack.pop()
            if item in seen or item.function in self.served:
                continue
            seen.add(item)
            if item.function is not None:
                self.functions.add(item.function)
            stack.extend(item.children)

    def _record(self, summary) -> None:
        found = collect(summary, self.served)
        for entry in (*found.fixed, *found.reached):
            if entry.kind is not None:
                self.entries[(entry.kind, entry.call, entry.target, entry.file, entry.line)] = to_path(entry)
        self.hidden.update(found.problems)

    # ------------------------------------------------------------ functions that are replaced

    def _replaces(self, statement: ast.stmt, function: Function | None, module: Module) -> bool:
        """`server.note = other.note`, `json.dumps = other.note`, `Notes.get = ...`: from then on other code runs under this
        name. The new function counts with everything it calls."""
        if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)) or statement.value is None or (function is None and module not in self.reached):
            return False
        for target in statement.targets if isinstance(statement, ast.Assign) else [statement.target]:
            if isinstance(target, ast.Attribute) and self.names.dotted(target.value, function, module).kind in ("module", "class", "library"):
                self._replacement(self.names.dotted(statement.value, function, module))
                return True
        return False

    def _server_objects(self) -> None:
        """What protects every tool: the arguments of the server object, such as auth and scopes, and middleware hooks."""
        homes = set(self.reached)
        scopes = [(None, module, own_nodes(module.tree)) for module in self.reached]
        scopes += [(function, function.module, own_nodes(function.node)) for function in self.flow.program.functions.values() if function.module in homes and function not in self.functions]
        for function, module, nodes in scopes:
            for node in nodes:
                if isinstance(node, ast.Call) and last_name(node.func).endswith(("MCP", "Server")) and self.names.dotted(node.func, function, module).kind in ("library", "class"):
                    kept = [keyword for keyword in node.keywords if keyword.arg not in _SERVER_WORDS]
                    if kept:
                        writer = self._writer(function, module)
                        writer.expression(ast.copy_location(ast.Call(ast.Name("server", ast.Load()), [], sorted(kept, key=lambda keyword: keyword.arg or "")), node))
                        self.texts.append(f"server object {short_hash(writer.text(), 16)}")
                        for keyword in kept:
                            for used in self._used(own_nodes(keyword.value), function, module) - self.served:
                                self._replacement(self.names.dotted(ast.Name(used.name, ast.Load()), function, module))
        for cls in self.flow.program.classes.values():
            if cls.module in homes and any(last_name(base).endswith("Middleware") for item in self.names.ancestry(cls)[0] for base in item.node.bases):
                for methods in cls.methods.values():
                    for method in methods:
                        self._replacement(Ref("function", method, method.name))

    def _replacement(self, ref) -> None:
        waiting = [ref.target] if ref.kind == "function" else [method for methods in ref.target.methods.values() for method in methods] if ref.kind == "class" else []
        while waiting:
            function = waiting.pop()
            if function not in self.functions:
                self.functions.add(function)
                waiting += self._used(own_nodes(function.node), function, function.module)

    def _star_imports(self, module: Module) -> None:
        """`from other import *` after `def note` replaces note, if other has one."""
        for statement in module.tree.body:
            if isinstance(statement, ast.ImportFrom) and any(alias.name == "*" for alias in statement.names):
                source = self.flow.program.module_for(self.flow.program.absolute(module, statement.module or "", statement.level), module, bool(statement.level))
                for name in sorted(module.touched) if source is not None else ():
                    if name in source.touched and not name.startswith("_") and module.touched[name][0].lineno < statement.lineno:
                        ref = self.names.in_module(source, name)
                        self.texts.append(f"{self.reached[module]} {name} is replaced" + (f" by {self.digests.constant(ref.target, ref.name)}" if ref.kind == "constant" else ""))
                        self._replacement(ref)

    # ------------------------------------------------------------ text

    def _writer(self, function: Function | None, module: Module) -> _Text:
        writer = _Text(self.digests, function, module, {}, False)
        writer.discovery, writer.starts = self.discovery, self._starts
        return writer

    def _written(self, function: Function) -> str:
        """Digest of one function: its statements, and the defaults of its parameters and options."""
        writer = self._writer(function, function.module)
        spec = function.node.args
        for arg in [*function.parameters, spec.vararg, spec.kwarg]:
            if arg is not None:
                writer.local(arg.arg)
        size = len(writer.out)
        for default in [*spec.defaults, *(item for item in spec.kw_defaults if item is not None)]:
            writer.expression(default)
        for decorator in function.decorators:
            if last_name(decorator) in ("option", "argument"):
                writer.expression(decorator)
        writer.block(self.digests.pruned(function, self.flow.outcomes) if function in self.flow.starting else self.digests.pruned(function))
        return short_hash(writer.text(), 16) if len(writer.out) > size else ""

    # ------------------------------------------------------------ where a server starts

    def _starters(self) -> set[Function]:
        """Functions that run a server object, and the functions that call them."""
        homes = set(self.modules)
        functions = [function for function in self.flow.program.functions.values() if function.module in homes and function not in self.served]
        found = {function for function in functions if any(self._starts(node, function, function.module) for node in own_nodes(function.node))}
        self._users: dict[Function, set[Function]] = {}
        for function in functions:
            for used in self._used(own_nodes(function.node), function, function.module):
                self._users.setdefault(used, set()).add(function)
        found |= {user for dispatcher in self.dispatchers for user in self._users.get(dispatcher, ()) if not dispatcher.decorators}
        queue = list(found)
        while queue:
            for user in self._users.get(queue.pop(), ()):
                if user not in found:
                    found.add(user)
                    queue.append(user)
        return found

    def _outcomes(self, starters: set[Function]) -> dict[int, bool]:
        """Branches that serve another command of the same program: `if args.command == "scan": scan()`. They are left out
        only when the test compares the command given on the command line with words that no branch leading to the server
        uses. Any other condition could hold when the server is started, so its branches stay."""
        found = {}
        scopes = [(function, function.module, function.body) for function in starters]
        scopes += [(None, module, statement.body) for module in self.modules for statement in module.tree.body if isinstance(statement, ast.If) and _is_main(statement)]
        for function, module, statements in scopes:
            tests = [(statement, words) for statement in own_statements(statements) if isinstance(statement, ast.If) and (words := self._command_words(statement.test, function, module))]
            leading = {id(statement): any(self._starts(node, function, module) for item in statement.body for node in own_nodes(item))
                       or bool(self._used([node for item in statement.body for node in own_nodes(item)], function, module) & starters) for statement, _ in tests}
            leads = [statement for statement, _ in tests if leading[id(statement)]]
            needed = {word for statement, words in tests if leading[id(statement)] for word in words}
            if len(leads) == 1 and ending(leads[0].body) is not None:
                found[id(leads[0].test)] = True                 # what comes after it belongs to the other commands
                self.texts.append("started with " + ast.unparse(leads[0].test))
            found.update({id(statement.test): False for statement, words in tests if not leading[id(statement)] and not words & needed})
        return found

    def _command_words(self, test: ast.expr, function: Function | None, module: Module) -> set[str]:
        """The words in `args.command == "scan"`, `sys.argv[1] in ("a", "b")`; empty for every other condition."""
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):       # len(sys.argv) > 1 and sys.argv[1] == "serve"
            return next(filter(None, (self._command_words(part, function, module) for part in test.values)), set())
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.In))):
            return set()
        right = test.comparators[0]
        words = right.elts if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else [right]
        if not words or not all(isinstance(word, ast.Constant) and isinstance(word.value, str) and word.value for word in words):
            return set()
        return {word.value for word in words} if self._is_command(test.left, function, module) else set()

    def _is_command(self, node: ast.expr, function: Function | None, module: Module, depth: int = 0) -> bool:
        if isinstance(node, ast.Subscript):                     # sys.argv[1]
            return self.names.dotted(node.value, function, module).name == "sys.argv" and isinstance(node.slice, ast.Constant) and node.slice.value == 1
        if isinstance(node, ast.Attribute):                     # args.command, with args = parser.parse_args()
            return _COMMAND_NAME.search(node.attr) is not None and isinstance(node.value, ast.Name) and self._parsed(node.value.id, function)
        if isinstance(node, ast.Name) and _COMMAND_NAME.search(node.id) and depth < 2:
            values = self._assigned(node.id, function)
            return bool(values) and all(self._is_command(value, function, module, depth + 1) for value in values)
        return False

    def _parsed(self, name: str, function: Function | None) -> bool:
        """Does this variable hold the parsed command line? A parameter called args does too."""
        values = self._assigned(name, function)
        if not values:
            return function is not None and name in ("args", "ns", "namespace", "options", "opts", "parsed") and name in {arg.arg for arg in function.parameters}
        return all(isinstance(value, ast.Call) and last_name(value) in ("parse_args", "parse_known_args") for value in values)

    @staticmethod
    def _assigned(name: str, function: Function | None) -> list[ast.expr]:
        found = []
        for statement in own_statements(function.body) if function is not None else ():
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, (ast.AnnAssign, ast.AugAssign, ast.For)) else []
            for target in targets:
                if any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(target)):
                    found.append(getattr(statement, "value", None) or ast.Constant(None))
        return found

    def _used(self, nodes, function: Function | None, module: Module) -> set[Function]:
        """Functions that a piece of code calls or hands on."""
        found = set()
        for node in nodes:
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                ref = self.names.dotted(node, function, module)
                if ref.kind == "function":
                    found.add(ref.target)
            elif isinstance(node, ast.Call):
                callee = self.flow.checks.callee(node, function, module)
                if callee is not None:
                    found.add(callee)
        return found

    def _starts(self, node: ast.AST, function: Function | None, module: Module) -> bool:
        if not isinstance(node, ast.Call):
            return False
        name, ref = last_name(node.func), self.names.dotted(node.func, function, module)
        if name in _ALWAYS_RUNS_SERVER or (ref.kind == "library" and ref.name in _LIBRARY_RUNNERS):
            return True
        if module not in self.near or name not in _RUNS_SERVER or not isinstance(node.func, ast.Attribute) or ref.kind in ("library", "function"):
            return False
        owner = node.func.value
        return isinstance(owner, ast.Call) or _SERVER_NAME.search(last_name(owner)) is not None

    def _main_blocks(self, starters: set[Function]) -> list[tuple[Module, ast.If]]:
        """`if __name__ == "__main__":` blocks that start a server. A helper module may have one for trying it out."""
        blocks = [(module, statement) for module in self.modules for statement in module.tree.body if isinstance(statement, ast.If) and _is_main(statement)]
        started = [(module, block) for module, block in blocks
                   if any(self._starts(node, None, module) for node in own_nodes(block)) or self._used(own_nodes(block), None, module) & starters]
        return started or blocks

    def _entry_functions(self, starters: set[Function]) -> list[Function]:
        """Declared entry points and the first functions of every chain that runs the server, then lifespan functions."""
        declared = self._declared()
        wanted = [function for function in declared if function in starters] or declared
        wanted += [function for function in starters if not self._users.get(function, set()) & starters - {function}]
        wanted += self._hooks()
        return list(dict.fromkeys(function for function in sorted(wanted, key=lambda item: item.order) if function not in self.served and function not in self.functions))

    def _declared(self) -> list[Function]:
        """Functions behind declared entry points. A click group or typer app stands for its commands."""
        program, found = self.flow.program, []
        for target in declared_entry_points(self.files):
            place, _, name = target.partition(":")
            module = program.modules.get(program._find(place.strip(), "", False) or "")
            parts = name.split("[")[0].strip().split(".")
            if module is None or not parts[0]:
                continue
            ref = self.names.in_module(module, parts[0])
            for part in parts[1:]:
                ref = self.names.member(ref, part)
            if ref.kind == "function":
                found.append(ref.target)
            for function in program.functions.values() if ref.kind in ("constant", "function") else ():
                for decorator in function.decorators:
                    target = decorator.func if isinstance(decorator, ast.Call) else decorator
                    if last_name(target) in _COMMANDS and isinstance(target, ast.Attribute) and self.names.dotted(target.value, function.outer, function.module) == ref:
                        found.append(function)
        return found

    def _hooks(self) -> list[Function]:
        """lifespan=..., on_startup=[...] and @app.on_event("startup")"""
        found, homes = [], set(self.modules)
        scopes = [(None, module, own_nodes(module.tree)) for module in self.modules]
        scopes += [(function, function.module, own_nodes(function.node)) for function in self.flow.program.functions.values() if function.module in homes]
        for function, module, nodes in scopes:
            owner = self.digests.owner(function) if function is not None else None
            for node in nodes:
                for keyword in node.keywords if isinstance(node, ast.Call) else ():
                    if keyword.arg in ("lifespan", "on_startup"):
                        for part in keyword.value.elts if isinstance(keyword.value, (ast.List, ast.Tuple)) else [keyword.value]:
                            ref = self.names.dotted(part.func if isinstance(part, ast.Call) else part, function, module)
                            method = self.names.method(owner, part.attr) if owner is not None and isinstance(part, ast.Attribute) and root_name(part) == "self" else None
                            found += [ref.target] if ref.kind == "function" else [method] if method is not None else []
            if function is not None and any(isinstance(item, ast.Call) and last_name(item) == "on_event" and item.args and isinstance(item.args[0], ast.Constant) and item.args[0].value == "startup"
                                            for item in function.decorators):
                found.append(function)
        return found


def declared_entry_points(files: dict[str, str]) -> list[str]:
    """`package.module:function` of every command and plugin the package declares."""
    found: list[str] = []
    for path in sorted(files):
        name = PurePosixPath(path).name
        try:
            if name == "pyproject.toml":
                data = tomllib.loads(files[path])
                project, poetry = data.get("project", {}), data.get("tool", {}).get("poetry", {})
                tables = [project.get("scripts", {}), project.get("gui-scripts", {}), poetry.get("scripts", {}), *project.get("entry-points", {}).values(), *poetry.get("plugins", {}).values()]
                for value in [value for table in tables if isinstance(table, dict) for value in table.values()]:
                    found.append(value if isinstance(value, str) else str(value.get("callable") or value.get("reference") or "") if isinstance(value, dict) else "")
            elif name == "setup.cfg":
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(files[path])
                if parser.has_section("options.entry_points"):
                    found += [line.partition("=")[2].strip() for _, text in parser.items("options.entry_points") for line in text.splitlines()]
            elif name == "setup.py":
                for node in ast.walk(ast.parse(files[path])):
                    if isinstance(node, ast.keyword) and node.arg == "entry_points":
                        found += [line.partition("=")[2].strip() for item in ast.walk(node.value) if isinstance(item, ast.Constant) and isinstance(item.value, str) for line in item.value.splitlines()]
        except (tomllib.TOMLDecodeError, configparser.Error, ValueError, SyntaxError, RecursionError, AttributeError, TypeError):
            continue                                            # the file itself is compared as a dependency list
    return sorted({item for item in found if ":" in item})


# ---------------------------------------------------------------- dependencies

def dependencies(files: dict[str, str]) -> dict[str, str]:
    """Digest of what each dependency file asks for. The package's own version and name do not count."""
    found = {}
    for path in sorted(files):
        if PurePosixPath(path).name in DEPENDENCY_FILES:
            try:
                wanted = _wanted(PurePosixPath(path).name, files[path])
            except (tomllib.TOMLDecodeError, ValueError, configparser.Error, SyntaxError, RecursionError, AttributeError, TypeError):
                wanted = files[path]
            found[path] = text_hash(json.dumps(wanted, sort_keys=True, default=str))
    return found


def _wanted(name: str, text: str):
    if name.startswith("requirements"):
        lines = [re.sub(r"\s+#.*$", "", line).strip() for line in text.splitlines()]
        return sorted(line for line in lines if line and not line.startswith("#"))
    if name == "pyproject.toml":
        data = tomllib.loads(text)
        project, tools = data.get("project", {}), data.get("tool", {})
        poetry = tools.get("poetry", {})
        return [sorted(project.get("dependencies", [])), project.get("optional-dependencies"), project.get("requires-python"), data.get("build-system"), data.get("dependency-groups"),
                {key: poetry.get(key) for key in ("dependencies", "dev-dependencies", "group", "source", "extras")}, tools.get("uv", {}).get("sources"), tools.get("uv", {}).get("index"), tools.get("pdm", {}).get("source")]
    if name in ("uv.lock", "poetry.lock", "pdm.lock"):
        packages = tomllib.loads(text).get("package", [])
        return sorted([package.get("name"), package.get("version"), str(package.get("source", ""))] for package in packages if not {"editable", "virtual"} & set(package.get("source", {}) or {}))
    if name == "Pipfile":
        return tomllib.loads(text)
    if name == "Pipfile.lock":
        data = json.loads(text)
        return {key: {package: info.get("version") for package, info in data.get(key, {}).items()} for key in ("default", "develop")}
    if name == "setup.cfg":
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        return {section: dict(parser[section]) for section in parser.sections() if section.startswith("options")}
    if name == "setup.py":                                      # code that runs when the package is installed
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                node.keywords = [keyword for keyword in node.keywords if keyword.arg not in ("version", "description", "long_description", "classifiers", "keywords", "url", "author", "author_email", "license")]
        return ast.dump(tree)
    return text
