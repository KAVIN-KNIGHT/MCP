"""Find the tools of a server, in the ways servers really register them.

Registration code is followed like any other code (flow.py), so names from constants, enums, loops and custom
decorators are seen with their values. What cannot be followed is then looked for by its form.
"""
import ast
from dataclasses import dataclass, field

from plumbline.static.flow import Flow
from plumbline.static.source import FUNCTIONS, Function, Module, last_name, own_nodes
from plumbline.static.values import Args, Func, Lib, Map, Obj, Request, Seq, Value, constants, literal_text, pieces, single

NOT_TOOLS = ("call_tool", "list_tools", "handle_call_tool", "handle_list_tools", "get_tool", "remove_tool")
DISPATCHERS = ("call_tool", "handle_call_tool", "_call_tool", "handle_tool_call", "_handle_call_tool", "on_call_tool", "execute_tool", "dispatch_tool", "run_tool", "handle_tool")
_FUNCTION_FIELDS = ("fn", "func", "function", "handler", "callback", "coroutine", "implementation", "run", "execute", "call", "target")
_RUN_METHODS = ("run", "execute", "run_tool", "call", "__call__", "invoke", "handle", "_run", "_arun", "arun", "execute_tool")
CONTEXT_TYPES = ("Context", "ServerRequestContext", "RequestContext", "ServerSession", "FastMCP", "Request", "ToolContext", "RunContext")
_NAME_PARAMETERS = ("name", "tool_name", "tool", "toolname", "name_or_request", "function_name")
_ARGUMENT_PARAMETERS = ("arguments", "args", "tool_args", "tool_input", "input", "parameters", "tool_arguments", "kwargs", "input_data", "arguments_dict")
_MESSAGES = ("params", "request", "req", "message", "msg", "data", "payload", "body", "rpc", "obj", "line")
_HINTS = {"read_only_hint": "readOnlyHint", "destructive_hint": "destructiveHint", "idempotent_hint": "idempotentHint", "open_world_hint": "openWorldHint"}
_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "list": "array", "List": "array", "Sequence": "array", "set": "array", "tuple": "array", "dict": "object", "Dict": "object", "Mapping": "object"}


@dataclass
class Tool:
    """One tool: its definition as far as the code shows it, and the code that serves it."""
    name: str
    description: str = ""
    schema: dict | None = None
    annotations: dict = field(default_factory=dict)
    handlers: list[Value] = field(default_factory=list)         # called with the tool's own arguments
    dispatchers: list[Value] = field(default_factory=list)      # called with the tool's name and its arguments
    module: Module | None = None


class Registrar:
    """Notes what the followed code registers."""

    def __init__(self, flow: Flow):
        self.flow = flow
        self.tools: list[Tool] = []                             # with a handler of their own
        self.definitions: list[tuple[Tool, Module | None]] = [] # Tool(name=...) objects, and the module whose tool list they are in
        self.dispatchers: list[tuple[Value, Module]] = []
        self.listers: list[tuple[Value, Module]] = []
        self.dictionaries: list[tuple[Tool, Module]] = []       # tools written as dictionaries
        self.listing: Module | None = None
        self.prefixes: dict[tuple[str, str], str] = {}          # a server mounted in another one: (module, variable) -> prefix of its tools
        self.homes: dict[int, tuple[str, str]] = {}             # tool -> the server variable it was registered on

    # ------------------------------------------------------------ events reported by calls.py

    def decorated(self, hook, value: Value, act, node) -> None:
        if hook.kind == "call_tool":
            self.dispatchers.append((value, act.module))
        elif hook.kind == "list_tools":
            self.listers.append((value, act.module))
        elif hook.kind in ("tool", "add_tool", "register_tool"):
            fields = hook.data.keywords
            if hook.data.positional and "name" not in fields:
                fields["name"] = hook.data.positional[0]
            self._register(fields, value, act.module)
            self._remember(node, act)

    def _remember(self, node, act) -> None:
        """Note which server variable the last tool was registered on."""
        while isinstance(node, ast.Call):
            node = node.func
        if isinstance(node, ast.Attribute) and self.tools:
            ref = self.flow.names.dotted(node.value, act.function, act.module)
            if ref.kind == "constant":
                self.homes[id(self.tools[-1])] = (ref.target.name, ref.name)

    def mount(self, given, act, node: ast.Call) -> None:
        """main.mount(sub, "prefix"), main.mount("prefix", sub), main.import_server("prefix", sub)"""
        texts = [str(constants(value)[0]) for value in (*given.positional, *(given.keywords[key] for key in ("prefix", "namespace") if key in given.keywords)) if constants(value) and isinstance(constants(value)[0], str)]
        for item in (*node.args, *(keyword.value for keyword in node.keywords)):
            ref = self.flow.names.dotted(item, act.function, act.module)
            if ref.kind == "constant" and texts and not texts[0].startswith("/"):
                self.prefixes[(ref.target.name, ref.name)] = texts[0]

    def add(self, given, act, node) -> Value:
        """add_tool(function), add_tool(tool), add_tool("name", handler, ...)"""
        pool, fields = self.flow.pool, dict(given.keywords)
        handler = next((fields.pop(key) for key in _FUNCTION_FIELDS if key in fields and _callable(fields[key])), None)
        for value in given.positional:
            for part in self.flow.iterate(value)[0] or [value] if single(value, Seq) else [value]:
                if _callable(part) and handler is None:
                    handler = part
                elif single(part, Lib) is not None and part.atoms[0].type == "mcp.Tool":
                    self._from_object(part, fields, act.module)
                elif single(part, Obj) is not None:
                    self._from_instance(part, fields, act.module)
                elif constants(part) and isinstance(constants(part)[0], str) and "name" not in fields:
                    fields["name"] = part
        if "tool" in fields and single(fields["tool"], Obj) is not None:
            self._from_instance(fields.pop("tool"), fields, act.module)
        if handler is not None:
            self._register(fields, handler, act.module)
        return pool.nothing

    def defined(self, fields: dict[str, Value], value: Value, act, node) -> None:
        tool = self._tool(fields, act.module)
        if tool.name:
            handler = next((fields[key] for key in _FUNCTION_FIELDS if key in fields and _callable(fields[key])), None)
            if handler is not None:
                tool.handlers.append(handler)
                self._complete(tool, handler)
            self.definitions.append((tool, self.listing or act.module))
        elif any(key in fields and _callable(fields[key]) for key in _FUNCTION_FIELDS):
            self._register(fields, next(fields[key] for key in _FUNCTION_FIELDS if key in fields and _callable(fields[key])), act.module)

    def described(self, fields: dict[str, Value], act) -> None:
        """A tool written as a dictionary, the way servers do that speak the protocol themselves."""
        tool = self._tool({key: value for key, value in fields.items() if isinstance(key, str)}, act.module)
        if tool.name:
            self.dictionaries.append((tool, act.module))

    def server(self, given, act, node) -> None:
        if "on_call_tool" in given.keywords:
            self.dispatchers.append((given.keywords["on_call_tool"], act.module))
        if "on_list_tools" in given.keywords:
            self.listers.append((given.keywords["on_list_tools"], act.module))
        for value in self.flow.iterate(given.keywords["tools"])[0] or [] if "tools" in given.keywords else []:
            if _callable(value):
                self._register({}, value, act.module)
            elif single(value, Lib) is not None and value.atoms[0].type == "mcp.Tool":
                self._from_object(value, {}, act.module)

    # ------------------------------------------------------------ making tools

    def _from_object(self, value: Value, fields: dict, module: Module) -> None:
        table = single(value.atoms[0].text, Map)
        known = {key: item for key, item, _ in table.entries} if table else {}
        handler = next((known[key] for key in _FUNCTION_FIELDS if key in known and _callable(known[key])), None)
        if handler is not None:
            self._register({**known, **fields}, handler, module)

    def _from_instance(self, value: Value, fields: dict, module: Module) -> None:
        """An object with a name and a method that runs it."""
        flow, cls = self.flow, value.atoms[0].cls
        act = flow.top_level(module)
        known = {key: flow.attribute(value, key, act) for key in ("name", "description", "annotations", "parameters", "input_schema", "inputSchema") if self._has(cls, key, value)}
        handler = next((flow.attribute(value, key, act) for key in _FUNCTION_FIELDS if any(name == key for name, _ in value.atoms[0].attrs)), None)
        if handler is None or not _callable(handler):
            handler = next((flow.attribute(value, key, act) for key in _RUN_METHODS if flow.names.method(cls, key)), None)
        if handler is not None and _callable(handler):
            self._register({**known, **fields}, handler, module)

    def _has(self, cls, key: str, value: Value) -> bool:
        ancestry, _ = self.flow.names.ancestry(cls)
        return any(name == key for name, _ in value.atoms[0].attrs) or any(key in item.values or key in item.writers or key in item.methods for item in ancestry)

    def _register(self, fields: dict[str, Value], handler: Value, module: Module) -> None:
        tool = self._tool(fields, module)
        tool.handlers.append(handler)
        self._complete(tool, handler)
        if tool.name:
            self.tools.append(tool)

    def _complete(self, tool: Tool, handler: Value) -> None:
        """Fill what the definition leaves out from the function itself."""
        function = original(handler)
        if function is None:
            return
        tool.name = tool.name or function.name
        tool.module = function.module
        if not tool.description and not function.is_lambda:
            tool.description = ast.get_docstring(function.node) or ""
        if tool.schema is None:
            tool.schema = Schemas(self.flow).of_function(function, handler)

    def _tool(self, fields: dict[str, Value], module: Module) -> Tool:
        def text(*keys: str) -> str:
            found = next((fields[key] for key in keys if key in fields), None)
            if found is None:
                return ""
            whole = literal_text(found)
            if whole is None:                                   # text with parts only known at run time
                shown = [part if isinstance(part, str) else "{}" for part in pieces(found)]
                return "".join(shown) if any(part.strip("{}") for part in shown) else ""
            return "" if constants(found) == [None] else whole
        name = constants(fields["name"]) if "name" in fields else []
        schema = next((_plain(self.flow, fields[key]) for key in ("inputSchema", "input_schema", "parameters", "schema", "args_schema") if key in fields), None)
        return Tool(str(name[0]) if len(name) == 1 and isinstance(name[0], str) else "", text("description"), schema if isinstance(schema, dict) and schema else None, self._annotations(fields), module=module)

    def _annotations(self, fields: dict[str, Value]) -> dict:
        found = {}
        for value in [fields["annotations"]] if "annotations" in fields else []:
            for atom in self.flow.opened(value).atoms:
                entries = [(key, item) for key, item, _ in atom.entries] if isinstance(atom, Map) else list(atom.attrs) if isinstance(atom, Obj) else \
                    [(key, item) for key, item, _ in single(atom.text, Map).entries] if isinstance(atom, Lib) and atom.text is not None and single(atom.text, Map) else []
                for key, item in entries:
                    known = constants(item)
                    if len(known) == 1 and isinstance(known[0], (bool, str)):
                        found[_HINTS.get(key, key)] = known[0]
        return dict(sorted(found.items()))


def _callable(value: Value) -> bool:
    return any(isinstance(atom, Func) for atom in value.atoms)


def original(handler: Value) -> Function | None:
    """The function the author wrote, behind the wrappers of decorators."""
    atom = next((atom for atom in handler.atoms if isinstance(atom, Func)), None)
    while atom is not None and atom.wraps is not None:
        atom = atom.wraps
    return atom.function if atom is not None else None


def wrapped(handler: Value) -> list[Function]:
    """The function the author wrote and the wrappers that decorators put around it."""
    found, waiting = [], [atom for atom in handler.atoms if isinstance(atom, Func)]
    while waiting:
        atom = waiting.pop()
        found.append(atom.function)
        waiting += [atom.wraps] if atom.wraps is not None else []
    return found


def _plain(flow: Flow, value: Value, depth: int = 0):
    """A value as JSON-like data; parts that are not known are left out."""
    value = flow.opened(value)
    known = constants(value)
    if len(known) == 1:
        return known[0] if not isinstance(known[0], (bytes, complex)) else str(known[0])
    if depth > 12 or len(value.atoms) != 1:
        return None
    atom = value.atoms[0]
    if isinstance(atom, Map):
        return {str(key): plain for key, item, _ in atom.entries if (plain := _plain(flow, item, depth + 1)) is not None}
    if isinstance(atom, Seq):
        return [plain for item in atom.items if (plain := _plain(flow, item, depth + 1)) is not None]
    return "".join(part if isinstance(part, str) else "{}" for part in pieces(value)) if type(atom).__name__ == "Text" else None


class Schemas:
    """The input schema of a function, as the MCP library would derive it from the signature. An approximation."""

    def __init__(self, flow: Flow):
        self.flow = flow

    def of_function(self, function: Function, handler: Value | None = None) -> dict:
        properties, required = {}, []
        for arg, default in visible_parameters(self.flow, function):
            properties[arg.arg] = self.of_parameter(arg.annotation, default, function.module, function)
            if default is None or (isinstance(default, ast.Call) and last_name(default) == "Field" and not _has_default(default)):
                required.append(arg.arg)
        schema = {"type": "object", "properties": properties}
        return {**schema, "required": required} if required else schema

    def of_parameter(self, annotation, default, module: Module, function: Function | None, depth: int = 0) -> dict:
        schema = self.of_type(annotation, module, function, depth)
        extras = [node for node in (default, *_metadata(annotation, self.flow, module, function)) if isinstance(node, ast.Call) and last_name(node) in ("Field", "Query", "Body")]
        for node in extras:
            for keyword in node.keywords:
                key = {"description": "description", "ge": "minimum", "le": "maximum", "gt": "exclusiveMinimum", "lt": "exclusiveMaximum", "max_length": "maxLength", "min_length": "minLength", "pattern": "pattern",
                       "default": "default"}.get(keyword.arg or "")
                if key:
                    value = _plain(self.flow, self._value(keyword.value, module))
                    if value is not None:
                        schema[key] = value
        if isinstance(annotation, ast.Subscript) and last_name(annotation.value) == "Annotated" and "description" not in schema:
            texts = [item.value for item in _elements(annotation)[1:] if isinstance(item, ast.Constant) and isinstance(item.value, str)]
            schema.update({"description": texts[0]} if texts else {})
        if default is not None and not isinstance(default, ast.Call):
            value = _plain(self.flow, self._value(default, module))
            if value is not None:
                schema["default"] = value
        return schema

    def _value(self, node: ast.expr, module: Module) -> Value:
        flow, act = self.flow, self.flow.top_level(module)
        flow.stack.append(act)
        try:
            return flow.ev(node, act)
        finally:
            flow.stack.pop()

    def of_type(self, node, module: Module, function: Function | None, depth: int = 0) -> dict:
        flow = self.flow
        if depth > 6:
            return {}
        if node is None:
            return {"type": "string"}
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except (SyntaxError, ValueError):
                return {}
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self._either([node.left, node.right], module, function, depth)
        if isinstance(node, ast.Subscript):
            name, inner = last_name(node.value), _elements(node)
            if name == "Annotated":
                return self.of_type(inner[0], module, function, depth + 1)
            if name == "Optional":
                return self.of_type(inner[0], module, function, depth + 1)
            if name == "Union":
                return self._either(inner, module, function, depth)
            if name == "Literal":
                values = [item.value for item in inner if isinstance(item, ast.Constant)]
                return {"type": _TYPES.get(type(values[0]).__name__, "string") if values else "string", "enum": values}
            kind = _TYPES.get(name)
            return {"type": "array", "items": self.of_type(inner[0], module, function, depth + 1)} if kind == "array" else {"type": kind} if kind else {}
        ref = flow.names.dotted(node, function, module)
        if ref.kind == "builtin":
            return {"type": _TYPES[ref.name]} if ref.name in _TYPES else {}
        if ref.kind == "class":
            if flow.is_enum(ref.target):
                return {"type": "string", "enum": flow.enum_values(ref.target)}
            fields = flow.fields(ref.target)
            properties = {name: self.of_parameter(annotation, owner.values.get(name, [None])[-1], owner.module, None, depth + 1) for name, (annotation, owner) in fields.items()}
            required = [name for name, (_, owner) in fields.items() if name not in owner.values or (isinstance(owner.values[name][-1], ast.Call) and last_name(owner.values[name][-1]) == "Field" and not _has_default(owner.values[name][-1]))]
            return {"type": "object", "properties": properties, **({"required": required} if required else {})}
        if ref.kind == "constant":
            values = [statement.value for statement in ref.target.touched.get(ref.name, ()) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None]
            return self.of_type(values[0], ref.target, None, depth + 1) if len(values) == 1 else {}
        return {"type": "string"} if ref.name in ("pathlib.Path", "uuid.UUID", "datetime.date", "datetime.datetime") or ref.name.endswith("Url") else {}

    def _either(self, nodes, module, function, depth) -> dict:
        options = [self.of_type(item, module, function, depth + 1) for item in nodes if not (isinstance(item, ast.Constant) and item.value is None)]
        options = [option for position, option in enumerate(options) if option not in options[:position]]
        return options[0] if len(options) == 1 else {"anyOf": options}


def _elements(node: ast.Subscript) -> list[ast.expr]:
    return list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]


def _metadata(annotation, flow: Flow, module: Module, function: Function | None, depth: int = 0) -> list[ast.expr]:
    """What stands beside the type in `Annotated[type, ...]`, also through an alias."""
    if isinstance(annotation, ast.Subscript) and last_name(annotation.value) == "Annotated":
        return _elements(annotation)[1:]
    if isinstance(annotation, (ast.Name, ast.Attribute)) and depth < 4:
        ref = flow.names.dotted(annotation, function, module)
        if ref.kind == "constant":
            values = [statement.value for statement in ref.target.touched.get(ref.name, ()) if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None]
            return _metadata(values[0], flow, ref.target, None, depth + 1) if len(values) == 1 else []
    return []


def _has_default(node: ast.Call) -> bool:
    if any(keyword.arg in ("default", "default_factory") for keyword in node.keywords):
        return not any(keyword.arg == "default" and isinstance(keyword.value, ast.Constant) and keyword.value.value is ... for keyword in node.keywords)
    return bool(node.args) and not (isinstance(node.args[0], ast.Constant) and node.args[0].value is ...)


def visible_parameters(flow: Flow, function: Function) -> list[tuple[ast.arg, ast.expr | None]]:
    """Parameters a caller fills. Context objects and injected dependencies are left out."""
    spec, ordered = function.node.args, [*function.node.args.posonlyargs, *function.node.args.args]
    defaults = dict(zip(reversed([arg.arg for arg in ordered]), reversed(spec.defaults)))
    defaults.update({arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None})
    if function.owner is not None and ordered and not function.decorated_with("staticmethod"):
        ordered = ordered[1:]
    return [(arg, defaults.get(arg.arg)) for arg in [*ordered, *spec.kwonlyargs] if not is_context(arg, defaults.get(arg.arg))]


def is_context(arg: ast.arg, default: ast.expr | None = None) -> bool:
    annotation = arg.annotation
    names = {last_name(node) for node in ast.walk(annotation) if isinstance(node, (ast.Name, ast.Attribute))} if annotation is not None else set()
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        names = {part for part in CONTEXT_TYPES if annotation.value.startswith(part)}
    if isinstance(default, ast.Call) and last_name(default) in ("Depends", "CurrentContext", "CurrentRequest", "CurrentHeaders", "Provide"):
        return True
    return bool(names & set(CONTEXT_TYPES)) or (annotation is None and arg.arg in ("ctx", "context"))


# ---------------------------------------------------------------- the search

class Discovery:
    def __init__(self, flow: Flow):
        self.flow, self.program, self.registrar = flow, flow.program, Registrar(flow)
        self.issues: dict[str, None] = {}
        self.registrars: set[Function] = set()

    def run(self) -> list[Tool]:
        flow, registrar = self.flow, self.registrar
        flow.registrar, usual, flow.unroll = registrar, flow.unroll, 400      # long lists of tools are followed one by one
        try:
            for side in (False, True):                          # tests and examples only count when nothing else serves tools
                modules = [module for _, module in sorted(self.program.modules.items()) if (module in self.program.aside) is side]
                self._follow(modules)
                self._by_form(modules)
                tools = self._tools()
                if tools:
                    return tools
            return []
        finally:
            flow.registrar, flow.unroll = None, usual

    def _attempt(self, action, place: str) -> None:
        self.flow.budget = self.flow.steps + 600_000
        try:
            action()
        except Exception as error:                              # registration code we cannot follow; other tools may still be found
            self.issues[f"REGISTRATION_NOT_FOLLOWED: {place}: {type(error).__name__}"] = None
        finally:
            self.flow.stack.clear()
            self.flow.draft.clear()

    def _follow(self, modules: list[Module]) -> None:
        flow = self.flow
        self.registrars = self._registrars(modules)
        for module in modules:
            for statement in module.tree.body:
                if isinstance(statement, ast.If) and _is_main(statement):
                    continue
                if self._registers(statement, module):
                    self._attempt(lambda: flow.follow([statement], flow.top_level(module)), module.name)
        called = {inner for function in self.registrars for inner in self._calls(function) if inner is not function}
        waiting = sorted(self.registrars - flow.visited, key=lambda function: (function in called, function.outer is not None, function.order))
        for function in waiting:
            if function not in flow.visited and function.outer is None:
                self._attempt(lambda: flow.run_unknown(function), function.key)
        for value, module in list(self.registrar.listers):
            self.registrar.listing = module
            self._attempt(lambda: self._listed(value, module), module.name)
            self.registrar.listing = None

    def _listed(self, value: Value, module: Module) -> None:
        """Follow the function that lists the tools; objects of the server's own tool class count as definitions too."""
        flow, act = self.flow, self.flow.top_level(module)
        result = flow.apply(value, flow.given([flow.pool.of(flow.pool.atom(Lib, "mcp.Context", None)), flow.pool.nothing][:_wanted(value)]), act)
        items, element = flow.iterate(result)
        for item in items if items is not None else [element]:
            if single(item, Obj) is not None:
                fields = {key: flow.attribute(item, key, act) for key in ("name", "description", "inputSchema", "input_schema", "annotations") if flow.has(item.atoms[0], key)}
                tool = self.registrar._tool(fields, module)
                if tool.name:
                    self.registrar.definitions.append((tool, module))

    def _registrars(self, modules: list[Module]) -> set[Function]:
        """Functions that register tools, or call a function that does."""
        inside = {module.name for module in modules}
        functions = [function for function in self.program.functions.values() if function.module.name in inside]
        found = {function for function in functions if any(self._is_form(node) for node in own_nodes(function.node) if node not in function.decorators)}
        callers: dict[Function, set[Function]] = {}
        for function in functions:
            for called in self._calls(function):
                callers.setdefault(called, set()).add(function)
        queue = list(found)
        while queue:
            function = queue.pop()
            around = [function.outer] if function.outer is not None else []         # a decorator registers in the function it returns
            for caller in (*callers.get(function, ()), *around):
                if caller not in found:
                    found.add(caller)
                    queue.append(caller)
        return found

    def _calls(self, function: Function) -> set[Function]:
        found = set()
        for node in own_nodes(function.node):
            if isinstance(node, ast.Call):
                callee = self.flow.checks.callee(node, function, function.module)
                if callee is not None:
                    found.add(callee)
                ref = self.flow.names.dotted(node.func, function, function.module)
                constructor = self.flow.names.method(ref.target, "__init__") if ref.kind == "class" else None
                if constructor is not None:
                    found.add(constructor)
        return found

    @staticmethod
    def _is_form(node: ast.AST) -> bool:
        """Does this piece of code look like registration?"""
        if isinstance(node, FUNCTIONS):
            return any(last_name(item).endswith("tool") or last_name(item) in ("call_tool", "list_tools") for item in node.decorator_list)
        if not isinstance(node, ast.Call):
            return False
        name = last_name(node)
        if isinstance(node.func, ast.Call) and last_name(node.func.func).endswith("tool"):
            return True
        return name in ("add_tool", "register_tool", "add_tools", "Tool", "FunctionTool", "mount", "import_server") or (name == "from_function") or any(keyword.arg in ("on_call_tool", "on_list_tools") for keyword in node.keywords) or \
            (name.endswith(("MCP", "Server")) and any(keyword.arg == "tools" for keyword in node.keywords)) or (name == "tool" and bool(node.args))

    def _registers(self, statement: ast.stmt, module: Module) -> bool:
        for node in own_nodes(statement):
            if node is not statement and isinstance(node, FUNCTIONS) and not node.decorator_list:
                continue
            if self._is_form(node):
                return True
            if isinstance(node, ast.Call):
                ref = self.flow.names.dotted(node.func, None, module)
                target = ref.target if ref.kind == "function" else self.flow.names.method(ref.target, "__init__") if ref.kind == "class" else None
                if target in self.registrars:
                    return True
        return isinstance(statement, FUNCTIONS) and self._is_form(statement)

    # ------------------------------------------------------------ found by form only

    def _by_form(self, modules: list[Module]) -> None:
        registrar, inside = self.registrar, {module.name for module in modules}
        known = {original(handler) for tool in registrar.tools for handler in tool.handlers} | {original(handler) for tool, _ in registrar.definitions for handler in tool.handlers}
        for function in list(self.program.functions.values()):
            if function.module.name in inside and function not in known:
                self._attempt(lambda: self._decorated_form(function), function.key)
        if not registrar.dispatchers and (registrar.definitions or not registrar.tools):
            named = [function for function in self.program.functions.values() if function.module.name in inside and function.name in DISPATCHERS and len(function.parameters) >= 2 + (function.owner is not None)]
            for function in named:
                self._attempt(lambda: self._dispatches(function), function.key)
        if not registrar.tools and not registrar.definitions:
            self._by_hand(modules)

    def _dispatches(self, function: Function) -> None:
        flow = self.flow
        receiver = flow.instance(function.owner) if function.owner is not None else None
        frame = flow.outer_frame(function) if function.outer is not None else None
        self.registrar.dispatchers.append((flow.pool.of(flow.pool.atom(Func, function, receiver, frame, None)), function.module))

    def _by_hand(self, modules: list[Module]) -> None:
        """A server that speaks the protocol itself: functions that look for "tools/list" and "tools/call"."""
        def asks_for(function: Function, method: str) -> bool:
            return any(isinstance(node, ast.Compare) and any(isinstance(part, ast.Constant) and part.value == method for part in (node.left, *node.comparators)) for node in own_nodes(function.node))

        functions = [function for function in self.program.functions.values() if function.module in modules and function.parameters]
        for function in functions:
            if asks_for(function, "tools/list"):
                self._attempt(lambda: self._asked_to_list(function), function.key)
        for module in modules:
            for node in ast.walk(module.tree):                  # dictionaries at the top level of a module
                if isinstance(node, ast.Dict) and {"inputSchema", "input_schema"} & {key.value for key in node.keys if isinstance(key, ast.Constant)} and all(isinstance(key, ast.Constant) for key in node.keys):
                    names = [value for key, value in zip(node.keys, node.values) if key.value == "name"]
                    if names and isinstance(names[0], ast.Constant):
                        self._attempt(lambda: Schemas(self.flow)._value(node, module), module.name)
        self.registrar.definitions += self.registrar.dictionaries
        for function in functions if self.registrar.definitions else []:
            if asks_for(function, "tools/call"):
                self._attempt(lambda: self._dispatches(function), function.key)

    def _asked_to_list(self, function: Function) -> None:
        flow, pool = self.flow, self.flow.pool
        receiver = flow.instance(function.owner) if function.owner is not None and not function.decorated_with("staticmethod") else None
        frame = flow.outer_frame(function) if function.outer is not None else None
        request = pool.map([("method", pool.const("tools/list"), True), ("params", pool.map(()), True), ("id", pool.nothing, True), ("jsonrpc", pool.const("2.0"), True)])
        parameters = function.parameters[1:] if receiver is not None else function.parameters
        values = {arg.arg: pool.const("tools/list") if arg.arg == "method" else request if arg.arg in _MESSAGES else pool.nothing for arg in parameters}
        flow.apply(pool.of(pool.atom(Func, function, receiver, frame, None)), flow.given([], values), flow.top_level(function.module))

    def _decorated_form(self, function: Function) -> None:
        flow, registrar = self.flow, self.registrar
        decorator = next((item for item in function.decorators if last_name(item).endswith("tool") and last_name(item) not in NOT_TOOLS), None)
        if decorator is None:
            return
        fields: dict[str, Value] = {}
        if isinstance(decorator, ast.Call):
            schemas = Schemas(flow)
            fields = {keyword.arg: schemas._value(keyword.value, function.module) for keyword in decorator.keywords if keyword.arg in ("name", "description", "annotations", "input_schema", "inputSchema")}
            if decorator.args and "name" not in fields and isinstance(decorator.args[0], ast.Constant) and isinstance(decorator.args[0].value, str) and decorator.args[0].value.isidentifier():
                fields["name"] = flow.pool.const(decorator.args[0].value)
        receiver = flow.instance(function.owner) if function.owner is not None and not function.decorated_with("staticmethod") else None
        frame = flow.outer_frame(function) if function.outer is not None else None
        registrar._register(fields, flow.pool.of(flow.pool.atom(Func, function, receiver, frame, None)), function.module)

    # ------------------------------------------------------------ putting it together

    def _tools(self) -> list[Tool]:
        registrar, found = self.registrar, {}
        for tool in registrar.tools:
            prefix = registrar.prefixes.get(registrar.homes.get(id(tool), ("", "")))
            if prefix and not tool.name.startswith(f"{prefix}_"):
                tool.name = f"{prefix}_{tool.name}"
        for tool in registrar.tools:
            _merge(found, tool)
        served = {original(value) for value, _ in registrar.dispatchers}
        for tool, module in registrar.definitions:
            if tool.name in found and found[tool.name].handlers:
                continue
            if not tool.handlers:
                near = [value for value, home in registrar.dispatchers if home is module] or [value for value, _ in registrar.dispatchers]
                tool.dispatchers = list(dict.fromkeys(near))
            _merge(found, tool)
        return [tool for tool in found.values() if original_name(tool) not in served]


def original_name(tool: Tool) -> Function | None:
    return original(tool.handlers[0]) if tool.handlers else None


def _merge(found: dict[str, Tool], tool: Tool) -> None:
    """Two registrations under one name are one tool: either may serve the call."""
    known = found.get(tool.name)
    if known is None:
        found[tool.name] = tool
        return
    functions = {original(handler) for handler in known.handlers}
    known.handlers += [handler for handler in tool.handlers if original(handler) not in functions]
    known.dispatchers += [value for value in tool.dispatchers if value not in known.dispatchers]
    known.description, known.schema, known.annotations = known.description or tool.description, known.schema or tool.schema, known.annotations or tool.annotations


def _wanted(value: Value) -> int:
    function = original(value)
    return len(function.parameters) - (function.owner is not None) if function else 0


def _is_main(statement: ast.If) -> bool:
    return isinstance(statement.test, ast.Compare) and isinstance(statement.test.left, ast.Name) and statement.test.left.id == "__name__"


# ---------------------------------------------------------------- calling a tool

def argument(flow: Flow, arg: ast.arg, default: ast.expr | None, function: Function, act) -> Value:
    """The caller's value for one parameter, with the restrictions its type brings."""
    pool = flow.pool
    kind = single(flow.typed(arg.annotation, function), Obj)
    if kind is not None and flow.fields(kind.cls):
        attrs = {}
        for name, (annotation, owner) in flow.fields(kind.cls).items():
            checks = flow.annotation_checks(annotation, owner.module, owner.values.get(name, [None])[-1])
            attrs[name] = flow.validated(pool.label(f"{arg.arg}.{name}", frozenset(checks)), annotation, None, owner.module, act)
        result = pool.of(pool.atom(Obj, kind.cls, tuple(sorted(attrs.items())), True))
        for ancestor in flow.names.ancestry(kind.cls)[0]:
            for methods in ancestor.methods.values():
                for method in methods:
                    result = flow._validate(method, kind.cls, attrs, result, act, None)
        for name, (annotation, owner) in flow.fields(kind.cls).items():
            flow.check_models(attrs[name], annotation, None, owner.module, act, {kind.cls})
        return result
    flow.check_models(pool.label(arg.arg), arg.annotation, function, function.module, act)
    return flow.validated(pool.label(arg.arg, frozenset(flow.annotation_checks(arg.annotation, function.module, default))), arg.annotation, function, function.module, act)


def call_tool(flow: Flow, tool: Tool, act) -> None:
    """Follow one call of a tool, with the caller's arguments unknown."""
    pool = flow.pool
    context = pool.of(pool.atom(Lib, "mcp.Context", None))
    for handler in tool.handlers:
        function = original(handler)
        if function is None:
            continue
        keywords: dict[str, Value] = {}
        spec = function.node.args
        visible = {arg.arg: default for arg, default in visible_parameters(flow, function)}
        ordered = [*spec.posonlyargs, *spec.args, *spec.kwonlyargs]
        defaults = dict(zip(reversed([arg.arg for arg in [*spec.posonlyargs, *spec.args]]), reversed(spec.defaults)))
        defaults.update({arg.arg: value for arg, value in zip(spec.kwonlyargs, spec.kw_defaults) if value is not None})
        bound = function.owner is not None and not function.decorated_with("staticmethod")
        for arg in ordered[1:] if bound else ordered:
            if arg.arg in visible:
                keywords[arg.arg] = argument(flow, arg, visible[arg.arg], function, act)
            elif arg.arg in defaults and isinstance(defaults[arg.arg], ast.Call) and last_name(defaults[arg.arg]) in ("Depends", "Provide") and defaults[arg.arg].args:
                keywords[arg.arg] = flow.apply(flow.ev(defaults[arg.arg].args[0], act), flow.given([]), act)
            else:
                keywords[arg.arg] = context
        for atom in handler.atoms:                              # a wrapper may add parameters of its own
            if isinstance(atom, Func) and atom.wraps is not None:
                for arg, default in visible_parameters(flow, atom.function):
                    if arg.arg not in keywords and default is not None:
                        keywords[arg.arg] = argument(flow, arg, default, atom.function, act)
        flow.apply(handler, flow.given([], keywords), act)
        act.stopped = False
    for dispatcher in tool.dispatchers:
        function = original(dispatcher)
        if function is None:
            continue
        flow.apply(dispatcher, flow.given([], dispatch_values(flow, function, tool.name, context)), act)
        act.stopped = False


def dispatch_values(flow: Flow, function: Function, name: str, context: Value) -> dict[str, Value]:
    """Arguments for a function that serves several tools: the name is known, the tool's arguments are not."""
    pool = flow.pool
    request, arguments, wanted = pool.of(pool.atom(Request, name)), pool.of(pool.atom(Args)), pool.const(name, tool=True)
    parameters = function.parameters[1:] if function.owner is not None and not function.decorated_with("staticmethod") else function.parameters
    values: dict[str, Value] = {}
    named = next((arg.arg for arg in parameters if arg.arg in _NAME_PARAMETERS), None)
    for position, arg in enumerate(parameters):
        shown = ast.unparse(arg.annotation) if arg.annotation is not None else ""
        if arg.arg == named:
            values[arg.arg] = wanted
        elif arg.arg == "method":
            values[arg.arg] = pool.const("tools/call")
        elif "CallTool" in shown or (named is None and arg.arg in _MESSAGES):
            values[arg.arg] = request
        elif is_context(arg):
            values[arg.arg] = context
        elif arg.arg in _ARGUMENT_PARAMETERS or (named is not None and arg.arg == "params"):
            values[arg.arg] = arguments
        elif named is None and position == 0 and len(parameters) > 1:
            values[arg.arg], named = wanted, arg.arg
        elif named is not None and "arguments" not in values and position == 1:
            values[arg.arg] = arguments
        else:
            values[arg.arg] = pool.nothing
    return values
