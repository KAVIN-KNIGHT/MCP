"""Names, attributes, classes and types: where a value comes from when it is not computed on the spot."""
import ast

from plumbline.static.library import CONTEXT_MANAGERS, canonical, is_harmless, is_secret_name, sounds_secret
from plumbline.static.names import Ref
from plumbline.static.source import MUTATORS, Class, Function, Module, last_name, own_nodes
from plumbline.static.calls import FrozenGiven
from plumbline.static.evaluate import is_plain
from plumbline.static.values import (
    Args, Atom, Check, Cls, Const, Ext, Func, Hook, Late, Lib, Map, Mod, Obj, Request, Seq, Super, Text, Unknown, Value, constants, literal_text, single,
)

_ENUMS = {"enum.Enum", "enum.StrEnum", "enum.IntEnum", "enum.Flag", "enum.IntFlag"}
_MODELS = ("pydantic.BaseModel", "pydantic.main.BaseModel", "pydantic_settings.BaseSettings", "pydantic.BaseSettings", "typing.NamedTuple", "msgspec.Struct", "sqlmodel.SQLModel")
_SETTINGS = ("pydantic_settings.BaseSettings", "pydantic.BaseSettings")
_FIELD_CALLS = ("Field", "field", "Query", "Body", "Form", "Header", "PrivateAttr", "attrib", "ib")
_NOT_CHECKED = ("Literal", "type", "Type", "Callable", "ClassVar")
_HINT_VALIDATORS = ("AfterValidator", "BeforeValidator", "PlainValidator", "WrapValidator")
_VALIDATORS = ("field_validator", "validator", "model_validator", "root_validator")
_TEXT_VALUES = {"os.sep": "/", "os.linesep": "\n", "os.devnull": "/dev/null", "os.pathsep": ":", "os.curdir": ".", "os.pardir": ".."}
_DATA_TYPES = frozenset("str int float bool bytes list dict set tuple frozenset object complex bytearray".split())
_CONSTRAINTS = ("ge", "gt", "le", "lt", "max_length", "min_length", "pattern", "regex", "multiple_of")


class Objects:
    # ------------------------------------------------------------ names

    def lookup(self, name: str, act) -> Value:
        frame = act.frame
        while frame is not None:
            value = frame.vars.get(name)
            if value is not None:
                return value
            function = frame.function
            if function is not None and name in function.scope[0]:
                nested = self.names.nested(function, name)
                if nested is not None:                          # defined further down
                    return self.of_ref(nested, act, frame)
                return self.pool.nothing
            frame = frame.parent
        if name == "__file__":                                  # "<server>" stands for the scanned folder
            return self.pool.const(f"<server>/{act.module.path}")
        if name == "__name__":
            return self.pool.as_setting(self.pool.const(act.module.name))
        value = self.module_value(act.module, name)
        if single(value, Unknown) is not None and value.atoms[0].kind == "undefined":
            self.unresolved("UNDEFINED_NAME", act, None, name)
        return value

    def of_ref(self, ref: Ref, act, frame=None) -> Value:
        pool = self.pool
        if ref.kind == "function":
            function = ref.target
            if function.outer is None and function.owner is None:
                return self.taken_from(function.module, function.name, act)
            return pool.of(pool.atom(Func, function, None, frame, None))
        if ref.kind == "class":
            return pool.of(pool.atom(Cls, ref.target, frame))
        if ref.kind == "module":
            return pool.of(pool.atom(Mod, ref.target))
        if ref.kind == "constant":
            return self.taken_from(ref.target, ref.name, act)
        if ref.kind in ("library", "builtin"):
            return self.library_value(ref.name)
        return pool.of(pool.atom(Unknown, "missing" if ref.name else "undefined", ref.name))

    def taken_from(self, module: Module, name: str, act) -> Value:
        """A name of another module. A local file with the name of a standard module stands in front of it, unless something
        loaded the standard one earlier: nobody can tell, so both are followed."""
        value = self.module_value(module, name)
        if not module.standard or (act is not None and act.module is module):
            return value
        library = self.library_value(f"{module.standard}.{name}")
        return library if single(value, Unknown) is not None and value.atoms[0].kind == "undefined" else self.pool.join(value, library)

    def library_value(self, name: str) -> Value:
        name = canonical(name)
        if name in _TEXT_VALUES:
            return self.pool.const(_TEXT_VALUES[name])
        if name == "os.environ":
            return self.pool.of(self.pool.atom(Lib, name, None))
        if name in ("sys.executable", "sys.argv", "sys.path", "os.name", "sys.platform", "sys.prefix"):
            return self.pool.of(self.pool.atom(Unknown, "env", name))
        return self.pool.of(self.pool.atom(Ext, name))

    def module_value(self, module: Module, name: str) -> Value:
        """Value of a name at the top level of a module, from only the statements that set it."""
        key = (module.name, name)
        known = self._globals.get(key)
        if known is not None:
            return known
        if key in self._pending:                                # still being worked out: what is known of it so far
            if self.stack:
                self.stack[-1].low = min(self.stack[-1].low, self._pending[key])
            home = self.being_built(module, name)
            return home.vars[name] if home is not None else self.pool.nothing
        self._pending[key] = len(self.stack)
        try:
            value = self._module_value(module, name)
        finally:
            del self._pending[key]
        self._globals[key] = value
        return value

    def _module_value(self, module: Module, name: str) -> Value:
        statements = module.touched.get(name)
        if not statements:
            ref = self.names.in_module(module, name)
            return self.of_ref(ref, None) if ref.kind != "unknown" else self.pool.of(self.pool.atom(Unknown, "undefined", name))
        act = self.top_level(module)
        for statement in statements:
            if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None and isinstance(statement.value, (ast.Dict, ast.List, ast.Tuple, ast.Set)) and is_plain(statement.value):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                if len(targets) == 1 and isinstance(targets[0], ast.Name):
                    act.vars[targets[0].id] = self.literal(statement.value, module)
                    continue
            self.follow([statement], act)
        if name in act.vars and (module, name) in self.additions:
            self.stack.append(act)
            try:
                for other, statement in self.additions[(module, name)]:
                    self.follow([statement], self.top_level(other))
            finally:
                self.stack.remove(act)
        value = act.vars.get(name, self.pool.nothing)
        written = [summary.shared[(module.name, name)] for function in module.writers.get(name, ()) if (module.name, name) in (summary := self.run_unknown(function)).shared]
        return self.pool.as_setting(self.pool.join(value, *written) if written else value)

    def being_built(self, module: Module, name: str):
        """The place where the value of a module variable is being worked out, if that is happening right now."""
        return next((act for act in reversed(self.stack) if act.function is None and act.module is module and name in act.vars), None)

    @property
    def additions(self) -> dict[tuple[Module, str], list[tuple[Module, ast.stmt]]]:
        """Top-level statements that fill a table or a registry through a function: `add(Handler())`, `registry.register(x)`, `@register`."""
        if self._additions is None:
            self._additions, fillers = {}, {}
            for function in self.program.functions.values():
                for node in own_nodes(function.node):
                    target = node.value if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) else \
                        node.func.value if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATORS else None
                    ref = self.names.dotted(target, function, function.module) if target is not None else None
                    if ref is not None and ref.kind == "constant":
                        owner = function
                        while owner.outer is not None:              # a decorator fills the table in the function inside it
                            owner = owner.outer
                        fillers.setdefault(owner, set()).add((ref.target, ref.name))
            for module in self.program.modules.values():
                for statement in module.tree.body:
                    calls = [statement.value] if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call) else getattr(statement, "decorator_list", [])
                    for call in calls:
                        for key in sorted(self._filled(call, module, fillers), key=lambda item: (item[0].name, item[1])):
                            self._additions.setdefault(key, []).append((module, statement))
        return self._additions

    def _filled(self, call: ast.expr, module: Module, fillers: dict) -> set[tuple[Module, str]]:
        """Module variables that this call changes."""
        function = call.func if isinstance(call, ast.Call) else call
        ref = self.names.dotted(function, None, module)
        if ref.kind == "function":
            return fillers.get(ref.target, set())
        if isinstance(function, ast.Attribute) and function.attr in self.program.methods_named:
            owner = self.names.dotted(function.value, None, module)
            return {(owner.target, owner.name)} if owner.kind == "constant" else set()
        return set()

    def top_level(self, module: Module):
        """A place to follow top-level statements of a module."""
        from plumbline.static.flow import Act, Frame
        return Act(None, module, Frame(None, module), len(self.stack))

    def follow(self, statements: list[ast.stmt], act) -> None:
        self.stack.append(act)
        try:
            self.block(statements, act)
        finally:
            self.stack.pop()
            if self.stack and act.low < act.index:
                self.stack[-1].low = min(self.stack[-1].low, act.low)

    def assign_name(self, name: str, value: Value, act) -> None:
        function = act.function
        if function is not None:
            _, shared, outer = function.scope
            if name in shared:
                key = (function.module.name, name)
                act.summary.shared[key] = self.pool.join(value, *([act.summary.shared[key]] if key in act.summary.shared else []))
            elif name in outer:
                frame = act.frame.parent
                while frame is not None and name not in frame.vars:
                    frame = frame.parent
                if frame is not None:
                    frame.vars[name] = self.pool.join(frame.vars[name], value)
        act.vars[name] = value
        act.rebound.add(name)

    # ------------------------------------------------------------ attributes

    def attribute(self, owner: Value, name: str, act, node: ast.AST | None = None) -> Value:
        """owner.name, when it is read and not called."""
        pool, results = self.pool, []
        for atom in self.holders(owner, name):
            found = self._attribute(atom, name, act, node)
            results.append(found if not owner.tool else pool.by_tool(found))
        if owner.taint:
            results.append(pool.value((), owner.taint, owner.weak))
        if not results:                                         # of something unknown, but the attribute has a name
            return pool.with_weak(pool.of(pool.atom(Unknown, "named", name)), owner.weak)
        return pool.with_weak(pool.join(*results), owner.weak)

    def holders(self, owner: Value, name: str) -> list[Atom]:
        """The possibilities that have this attribute. When some do, code that uses it cannot be dealing with the others."""
        atoms = [atom for atom in owner.atoms if not (isinstance(atom, Const) and atom.value is None)] or list(owner.atoms)
        having = [atom for atom in atoms if not isinstance(atom, Obj) or self.has(atom, name) is not False]
        return having or atoms

    def has(self, atom: Obj, name: str) -> bool | None:
        """Does an object have this attribute? None when a library class or outside code may add it."""
        ancestry, libraries = self.names.ancestry(atom.cls)
        if any(attr == name for attr, _ in atom.attrs) or any(name in table for cls in ancestry for table in (cls.methods, cls.values, cls.annotations, cls.writers, cls.classes)):
            return True
        return None if libraries or name in self.program.outside_writes or "__getattr__" in {key for cls in ancestry for key in cls.methods} or name.startswith("__") else False

    def _attribute(self, atom: Atom, name: str, act, node) -> Value:
        pool = self.pool
        if isinstance(atom, Obj):
            return self.object_attribute(atom, name, act, node)
        if isinstance(atom, Cls):
            return self.class_attribute(atom, name, act)
        if isinstance(atom, Mod):
            value = self.taken_from(atom.module, name, act)
            if single(value, Unknown) is not None and value.atoms[0].kind == "undefined":
                inner = self.program.modules.get(f"{atom.module.name}.{name}")
                computed = atom.module.functions.get("__getattr__")
                if inner is None and computed:                  # the module works its attributes out itself
                    return self.call_function(pool.atom(Func, computed[0], None, None, None), self.given([pool.const(name)]), act, node)
                return pool.of(pool.atom(Mod, inner)) if inner else pool.of(pool.atom(Unknown, "missing", f"{atom.module.name}.{name}"))
            return value
        if isinstance(atom, Ext):
            if name in ("tool", "call_tool", "list_tools") and not is_harmless(atom.name + "." + name):
                return pool.of(self.hook(name))
            return self.library_value(f"{atom.name}.{name}")
        if isinstance(atom, Lib):
            return self.library_attribute(atom, name)
        if isinstance(atom, Request):
            if name == "name":
                return pool.const(atom.tool, tool=True)
            if name in ("arguments", "args", "input"):
                return pool.of(pool.atom(Args))
            return pool.of(atom) if name in ("params", "root") else pool.const("tools/call") if name == "method" else pool.nothing
        if isinstance(atom, Func):
            inner = atom
            while inner.wraps is not None:
                inner = inner.wraps
            if name in ("__name__", "__qualname__"):
                return pool.const(inner.function.name)
            return pool.const(ast.get_docstring(inner.function.node) or "") if name == "__doc__" and not inner.function.is_lambda else pool.nothing
        if isinstance(atom, Const):
            return pool.of(atom) if name == "value" else pool.nothing
        if isinstance(atom, Super):
            return self._super_attribute(atom, name, act)
        if isinstance(atom, Unknown):
            if name == "lifespan_context":
                return self.lifespan()
            if name == "tool" and atom.kind in ("param", "undefined", "data", "missing"):
                return pool.of(self.hook(name))
            if atom.kind not in ("undefined", "missing", "computed", "env"):
                return pool.of(pool.atom(Unknown, "named", name))
            return pool.of(pool.atom(Unknown, atom.kind, f"{atom.note}.{name}" if atom.note and atom.note.count(".") < 4 else atom.note))
        return pool.nothing

    def library_attribute(self, atom: Lib, name: str) -> Value:
        pool, kind = self.pool, atom.type
        if name == "lifespan_context":
            return self.lifespan()
        if kind == "mcp.Tool" and atom.text is not None:        # a tool definition: its fields are known
            table = single(atom.text, Map)
            found = table.find(name) or table.find({"inputSchema": "input_schema", "input_schema": "inputSchema"}.get(name, name)) if table else None
            return found[0] if found else pool.nothing
        if kind == "pathlib.Path" and atom.text is not None:
            text = literal_text(atom.text)
            if name in ("name", "stem", "suffix"):
                part = text.rstrip("/").rpartition("/")[2] if text is not None else None
                if part is not None:
                    return pool.const(part if name == "name" else part.rpartition(".")[0] or part if name == "stem" else "." + part.rpartition(".")[2] if "." in part else "")
                return pool.carrying((), atom.text, checks=[pool.check(f"clean:pathlib.Path.{name}")])
            if name == "parent":
                return self.path(pool.const(text.rpartition("/")[0] or ("/" if text.startswith("/") else "."))) if text is not None else self.path(pool.changed(atom.text))
            if name == "parents":
                return pool.seq("list", (), self.path(pool.text([pool.changed(atom.text), "/.."])))
            return pool.seq("list", (), pool.changed(atom.text)) if name == "parts" else pool.changed(atom.text) if name in ("root", "anchor") else pool.carrying((pool.atom(Lib, f"{kind}.{name}", None),), atom.text)
        if kind == "git.Repo" and name in ("working_dir", "working_tree_dir", "git_dir", "common_dir") and atom.text is not None:
            return pool.changed(atom.text)
        if kind in ("git.Repo", "git.Repo.remotes", "docker.from_env", "docker.DockerClient", "docker.from_env.containers", "docker.DockerClient.containers"):
            return pool.of(pool.atom(Lib, f"{kind}.{name}", atom.text))
        if kind in ("data", "mcp.Context"):
            return pool.of(atom)
        if name == "tool":
            return pool.of(self.hook(name))
        return pool.of(pool.atom(Lib, f"{kind}.{name}" if kind.count(".") < 6 else kind, None))

    def lifespan(self) -> Value:
        """What the server's lifespan function yields. The MCP library hands it to every tool call. The function itself runs
        when the server starts, so what it does is no part of a tool."""
        if self._lifespan is None:
            self._lifespan = self.pool.anything
            found = []
            for module in self.program.modules.values():
                if module in self.program.aside:
                    continue
                for scope, node in [(None, node) for node in own_nodes(module.tree)] + [(function, node) for function in self.program.functions.values() if function.module is module for node in own_nodes(function.node)]:
                    for keyword in node.keywords if isinstance(node, ast.Call) else ():
                        if keyword.arg != "lifespan":
                            continue
                        target = keyword.value.func if isinstance(keyword.value, ast.Call) else keyword.value
                        ref, owner = self.names.dotted(target, scope, module), self.digests.owner(scope) if scope is not None else None
                        method = self.names.method(owner, target.attr) if owner is not None and isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self" else None
                        if ref.kind == "function" or method is not None:
                            result = self.run_unknown(method or ref.target).result
                            if isinstance(keyword.value, ast.Call):     # lifespan=make_lifespan(...) returns the function
                                inner = [atom for atom in result.atoms if isinstance(atom, Func)]
                                result = self.pool.join(*[self.run_unknown(atom.function, atom.frame, atom.receiver).result for atom in inner]) if inner else self.pool.anything
                            found.append(self.item_of_yields(result))
            self._lifespan = self.pool.join(*found) if found else self.pool.anything
        return self._lifespan

    def item_of_yields(self, value: Value) -> Value:
        """The yielded value, when the decorator that makes a generator a context manager was not recognised."""
        sequence = single(value, Seq)
        return sequence.more if sequence is not None and sequence.more is not None and not sequence.items else value

    def object_attribute(self, atom: Obj, name: str, act, node=None) -> Value:
        """An attribute of an object: set in its constructor, by another method, or by its class."""
        pool = self.pool
        known = next((value for attr, value in atom.attrs if attr == name), None)
        if known is not None:
            late = [part for part in known.atoms if isinstance(part, Late)]
            if not late:
                return pool.as_setting(known)
            rest = pool.value(tuple(part for part in known.atoms if not isinstance(part, Late)), known.taint, known.weak)
            return pool.join(rest, *[self.class_value(part.cls, part.name) for part in late])
        ancestry, libraries = self.names.ancestry(atom.cls)
        for cls in ancestry:
            if name in cls.methods:
                method = cls.methods[name][0]
                if method.decorated_with("property", "cached_property"):
                    return self.call_function(pool.atom(Func, method, pool.of(atom), None, None), self.given([]), act, node)
                receiver = None if method.decorated_with("staticmethod") else pool.of(pool.atom(Cls, atom.cls, None)) if method.decorated_with("classmethod") else pool.of(atom)
                return self.decorated(pool.atom(Func, method, receiver, None, None))
            if name in cls.writers and not atom.whole:
                return self.class_value(atom.cls, name)
            if name in cls.writers and all(method.name != "__init__" for method in cls.writers[name]):
                return self.class_value(atom.cls, name)
            if name in cls.values:
                value = self.class_attribute(pool.atom(Cls, cls, None), name, act)
                return self.overridable(value, name) if any(base in _SETTINGS for base in libraries) else value
            if name in cls.annotations:
                return self.typed(cls.annotations[name], None, cls.module)
        if name in ("__class__",):
            return pool.of(pool.atom(Cls, atom.cls, None))
        if name in ("__dict__", "__name__", "__doc__", "__module__"):
            return pool.nothing
        computed = self.names.method(atom.cls, "__getattr__")
        if computed is not None and not name.startswith("__"):
            return self.call_function(pool.atom(Func, computed, pool.of(atom), None, None), self.given([pool.const(name)]), act, node)
        if libraries:
            if name == "tool":
                return pool.of(self.hook(name))
            return pool.of(pool.atom(Lib, f"{libraries[0]}.{name}", None))
        for cls in ancestry:                                    # set in the constructor of a parent, or by a sibling mixin
            if name in cls.writers:
                return self.class_value(atom.cls, name)
        named = [method for method in self.program.methods_named.get(name, ()) if atom.cls in self.names.ancestry(method.owner)[0] or self._shares_child(atom.cls, method.owner)]
        if named:
            return pool.join(*[pool.of(pool.atom(Func, method, pool.of(atom), None, None)) for method in named[:4]])
        if not atom.whole and not any(item.function is not None and self.digests.owner(item.function) is atom.cls for item in self.stack[-1:]):
            return pool.anything                                # only declared to be of this class: another object may stand here
        return pool.of(pool.atom(Unknown, "missing", f"{atom.cls.name}.{name}"))

    def _shares_child(self, one: Class, two: Class) -> bool:
        """Do two classes meet in a common subclass, the way mixins do?"""
        if not hasattr(self, "_families"):
            self._families = {}
            for cls in self.program.classes.values():
                for ancestor in self.names.ancestry(cls)[0]:
                    self._families.setdefault(ancestor, set()).add(cls)
        return bool(self._families.get(one, set()) & self._families.get(two, set()))

    def class_value(self, cls: Class, name: str) -> Value:
        """An attribute as any method of the class may have set it."""
        key = (cls.key, name)
        if key in self._class_attrs:
            return self._class_attrs[key]
        self._class_attrs[key] = self.pool.nothing              # depends on itself
        found = []
        for ancestor in self.names.ancestry(cls)[0]:
            for method in ancestor.writers.get(name, ()):
                summary = self.run_unknown(method, None, self.instance(cls))
                if name in summary.attrs:
                    found.append(summary.attrs[name])
        if name in self.program.outside_writes:
            found.append(self.pool.anything)
        value = self.pool.join(*found) if found else self.pool.anything
        value = self.pool.value(tuple(atom for atom in value.atoms if not isinstance(atom, Late)), (), ())
        self._class_attrs[key] = value
        return value

    def class_attribute(self, atom: Cls, name: str, act) -> Value:
        pool, cls = self.pool, atom.cls
        ancestry, libraries = self.names.ancestry(cls)
        for current in ancestry:
            if name in current.methods:
                method = current.methods[name][-1]
                bound = pool.of(atom) if method.decorated_with("classmethod") else None
                return self.decorated(pool.atom(Func, method, bound, atom.frame, None))
            if name in current.values:
                return self.class_constant(current, name)
            if name in current.classes:
                return pool.of(pool.atom(Cls, current.classes[name], atom.frame))
        if name in ("__name__", "__qualname__"):
            return pool.const(cls.name)
        if name == "__members__":
            return pool.map([(key, self.class_constant(cls, key), True) for key in cls.values])
        return pool.of(pool.atom(Lib, f"{libraries[0]}.{name}", None)) if libraries else pool.of(pool.atom(Unknown, "missing", f"{cls.name}.{name}"))

    def class_constant(self, cls: Class, name: str) -> Value:
        key = (cls.key, f".{name}")
        if key not in self._class_attrs:
            self._class_attrs[key] = self.pool.nothing
            act = self.top_level(cls.module)
            for other, values in cls.values.items():            # names of the class body are visible inside it
                if other != name and isinstance(values[-1], ast.Constant):
                    act.vars[other] = self.pool.const(values[-1].value)
            values = []
            self.stack.append(act)
            try:
                for node in cls.values[name]:
                    if isinstance(node, ast.Call) and last_name(node) in _FIELD_CALLS:
                        values.append(self.field_default(node, act))
                    elif isinstance(node, ast.Call) and last_name(node) == "auto":
                        values.append(self.pool.const(name.lower()))
                    else:
                        values.append(self.ev(node, act))
            finally:
                self.stack.pop()
            self._class_attrs[key] = self.pool.join(*values) if self.is_enum(cls) else self.pool.as_setting(self.pool.join(*values))
        return self._class_attrs[key]

    def assign_attribute(self, target: ast.Attribute, value: Value, act) -> None:
        owner = self.ev(target.value, act)
        atoms, changed = [], False
        if act.function is None or act.function.name not in ("__init__", "__post_init__", "__new__"):
            value = self.state(value, target.attr)
        for atom in owner.atoms:
            if isinstance(atom, Obj):
                attrs = tuple(sorted([*((name, known) for name, known in atom.attrs if name != target.attr), (target.attr, value)], key=lambda item: item[0]))
                atom, changed = self.pool.atom(Obj, atom.cls, attrs, atom.whole), True
            elif isinstance(atom, (Lib, Ext, Unknown)):
                self.escape(value, act)
            atoms.append(atom)
        if isinstance(target.value, ast.Name) and target.value.id == act.receiver:
            known = act.summary.attrs.get(target.attr)
            act.summary.attrs[target.attr] = value if known is None else self.pool.join(known, value)
        if changed:
            self.write_back(target.value, self.pool.value(tuple(atoms), owner.taint, owner.weak), act)

    def state(self, value: Value, name: str) -> Value:
        """What an attribute holds that changes while the program runs. Its passing content decides nothing, so plain values
        share one stand-in and lists keep only what they may contain; otherwise every step would be a case of its own."""
        pool = self.pool
        if not value.deep and value.atoms and all(isinstance(atom, (Const, Text)) and not (isinstance(atom, Const) and atom.value is None) for atom in value.atoms):
            return pool.of(pool.atom(Unknown, "env", f"{name}, set while running"))
        sequence = single(value, Seq)
        return pool.seq(sequence.kind, (), self.iterate(value)[1]) if sequence is not None and sequence.items else value

    def _super_attribute(self, atom: Super, name: str, act) -> Value:
        ancestry, libraries = self.names.ancestry(atom.receiver.atoms[0].cls) if isinstance(atom.receiver.atoms[0], (Obj, Cls)) else ([], [])
        later = ancestry[ancestry.index(atom.cls) + 1:] if atom.cls in ancestry else ancestry
        for cls in later:
            if name in cls.methods:
                return self.pool.of(self.pool.atom(Func, cls.methods[name][-1], atom.receiver, None, None))
        return self.pool.of(self.pool.atom(Ext, f"{libraries[0] if libraries else 'object'}.{name}"))

    # ------------------------------------------------------------ making objects

    def instance(self, cls: Class) -> Value:
        """Some object of a class, created where we did not look."""
        return self.pool.of(self.pool.atom(Obj, cls, (), False))

    def path(self, text: Value) -> Value:
        """A pathlib.Path for a text."""
        return self.pool.value((self.pool.atom(Lib, "pathlib.Path", text),), text.deep, text.weak, None, text.tool)

    def overridable(self, value: Value, name: str) -> Value:
        """The default of a setting that the environment can replace: known, but not certain. Shown as `<configured: default>`."""
        texts = constants(value)
        if any(texts) and sounds_secret(name):                  # its text must not end up in a report
            return self.pool.of(self.pool.atom(Unknown, "env", name))
        if texts and all(isinstance(text, str) and text for text in texts):
            return self.pool.join(*[self.pool.of(self.pool.atom(Unknown, "env", text)) for text in texts])
        return self.pool.join(value, self.pool.of(self.pool.atom(Unknown, "env", name)))

    def is_enum(self, cls: Class) -> bool:
        return bool(_ENUMS & set(self.names.ancestry(cls)[1]))

    def is_model(self, cls: Class) -> bool:
        ancestry, libraries = self.names.ancestry(cls)
        return any(base in _MODELS for base in libraries) or any(last_name(decorator) in ("dataclass", "define", "frozen", "attrs", "s") for item in ancestry for decorator in item.node.decorator_list)

    def create(self, atom: Cls, given, act, node: ast.AST | None) -> Value:
        """Call a class."""
        pool, cls = self.pool, atom.cls
        made = self.names.method(cls, "__init__")
        self.note(act, node, cls.key, self._with_defaults(made, True, given) if made is not None else self.by_name(cls, given))
        ancestry, libraries = self.names.ancestry(cls)
        if self.is_enum(cls):
            return self._enum_member(cls, given)
        if "typing.TypedDict" in libraries or "typing_extensions.TypedDict" in libraries:
            return pool.map([(name, value, True) for name, value in given.keywords.items()], None, given.spread)
        constructor = self.names.method(cls, "__init__")
        if constructor is None and self.is_model(cls):
            return self._model(cls, given, act, node)
        late = {name for ancestor in ancestry for name, methods in ancestor.writers.items() if any(method.name != "__init__" for method in methods)}
        start = pool.of(pool.atom(Obj, cls, (), True))
        result = start
        if constructor is not None:
            summary = self.invoke(pool.atom(Func, constructor, start, atom.frame, None), given, act, node)
            result = summary.receiver or start
        elif libraries and not any(name.endswith(("Error", "Exception", "ABC", "Protocol", "Generic", "Warning")) for name in libraries):
            self.outside(f"{libraries[0]}", given, act, node, constructor=True)
        made = single(result, Obj)
        if made is not None and late:
            attrs = dict(made.attrs)
            for name in sorted(late):
                if name in attrs:
                    marker = pool.atom(Late, cls, name)
                    attrs[name] = pool.value((*(part for part in attrs[name].atoms if part is not marker), marker), attrs[name].taint, attrs[name].weak)
            result = pool.of(pool.atom(Obj, cls, tuple(sorted(attrs.items())), True))
        return result

    def _enum_member(self, cls: Class, given) -> Value:
        """`Color(value)`: only the listed values are accepted."""
        value = given.positional[0] if given.positional else self.pool.nothing
        if not value.taint:
            return value
        return self.pool.checked(self.pool.changed(value), [self.enum_check(cls, value.exact is not None)])

    def enum_values(self, cls: Class) -> list:
        return [item for name in cls.values if not name.startswith("_") for item in constants(self.class_constant(cls, name))]

    def enum_check(self, cls: Class, exact: bool = True) -> Check:
        values = sorted(map(str, self.enum_values(cls)))
        return self.pool.check(f"values:{{{', '.join(map(repr, values))}}}", True, ("values", None, tuple(values), cls.name) if exact and values else None)

    def fields(self, cls: Class) -> dict[str, tuple[ast.expr, Class]]:
        found = {}
        for ancestor in reversed(self.names.ancestry(cls)[0]):
            for name, annotation in ancestor.annotations.items():
                if last_name(annotation if not isinstance(annotation, ast.Subscript) else annotation.value) != "ClassVar" and name != "model_config":
                    found[name] = (annotation, ancestor)
        return found

    def field_default(self, node: ast.expr, act) -> Value:
        """Default of `Field(default=..., default_factory=...)` or of a plain value."""
        if not (isinstance(node, ast.Call) and last_name(node) in _FIELD_CALLS):
            return self.ev(node, act)
        for keyword in node.keywords:
            if keyword.arg == "default":
                return self.ev(keyword.value, act)
            if keyword.arg in ("default_factory", "factory"):
                return self.apply(self.ev(keyword.value, act), self.given([]), act, node)
        return self.ev(node.args[0], act) if node.args and not (isinstance(node.args[0], ast.Constant) and node.args[0].value is ...) else self.pool.nothing

    def _model(self, cls: Class, given, act, node) -> Value:
        """A dataclass or pydantic model: fields from the call or their defaults, then its validators."""
        pool, fields, attrs = self.pool, self.fields(cls), {}
        positional = list(given.positional)
        settings, checked = any(base in _SETTINGS for base in self.names.ancestry(cls)[1]), self.checks_types(cls)
        for name, (annotation, owner) in fields.items():
            if positional:
                value = positional.pop(0)
            elif name in given.keywords:
                value = given.keywords[name]
            elif given.spread is not None:
                value = self.item(given.spread, pool.const(name), act)
            elif name in owner.values:
                value = self.class_constant(owner, name)
                value = self.overridable(value, name) if settings else value
            else:
                value = pool.of(pool.atom(Unknown, "env", name)) if settings else self.typed(annotation, None, owner.module)
            if value.taint:
                value = pool.checked(value, self.annotation_checks(annotation, owner.module, owner.values.get(name, [None])[-1], value.exact is not None))
            if checked and (name in given.keywords or value.taint):
                value = self.validated(value, annotation, None, owner.module, act)
                if value.taint:                                 # an object that exists already is not checked again
                    self.check_models(value, annotation, None, owner.module, act)
            attrs[name] = value
        result = pool.of(pool.atom(Obj, cls, tuple(sorted(attrs.items())), True))
        for ancestor in self.names.ancestry(cls)[0]:
            for methods in ancestor.methods.values():
                for method in methods:
                    result = self._validate(method, cls, attrs, result, act, node)
        return result

    def _validate(self, method: Function, cls: Class, attrs: dict[str, Value], result: Value, act, node) -> Value:
        pool = self.pool
        decorator = next((item for item in method.decorators if last_name(item) in _VALIDATORS), None)
        if decorator is None and method.name not in ("__post_init__", "model_post_init"):
            return result
        if decorator is not None and last_name(decorator) in ("field_validator", "validator") and isinstance(decorator, ast.Call):
            for name in [item for arg in decorator.args for item in constants(self.ev(arg, act))]:
                if name in attrs:
                    receiver = pool.of(pool.atom(Cls, cls, None))
                    summary = self.invoke(pool.atom(Func, method, receiver if len(method.parameters) > 1 else None, None, None), self.given([attrs[name]]), act, node)
                    attrs[name] = self.bake(attrs[name], act) if summary.returns else attrs[name]
            return pool.of(pool.atom(Obj, cls, tuple(sorted(attrs.items())), True))
        summary = self.invoke(pool.atom(Func, method, result, None, None), self.given([]), act, node)
        return summary.receiver or result

    # ------------------------------------------------------------ types

    def validators(self, annotation: ast.expr | None, function: Function | None, module: Module, depth: int = 0) -> list[tuple[ast.expr, Function | None, Module]]:
        """Functions that a type hint such as `Annotated[str, AfterValidator(check)]` runs on every value, also behind an alias."""
        if annotation is None or depth > 6:
            return []
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                return self.validators(ast.parse(annotation.value, mode="eval").body, function, module, depth + 1)
            except (SyntaxError, ValueError):
                return []
        if isinstance(annotation, ast.BinOp):
            return self.validators(annotation.left, function, module, depth + 1) + self.validators(annotation.right, function, module, depth + 1)
        if isinstance(annotation, ast.Subscript):
            if last_name(annotation.value) in _NOT_CHECKED:
                return []
            inner = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
            if last_name(annotation.value) != "Annotated":
                return [found for part in inner for found in self.validators(part, function, module, depth + 1)]
            marks = [part for part in inner[1:] if isinstance(part, ast.Call) and last_name(part) in _HINT_VALIDATORS]
            own = [(call.args[0] if call.args else call.keywords[0].value, function, module) for call in marks if call.args or call.keywords]
            return self.validators(inner[0], function, module, depth + 1) + own
        ref = self.names.dotted(annotation, function, module)
        if ref.kind == "constant":
            values = ref.target.values(ref.name)
            if len(values) == 1 and values[0] is not annotation:
                return self.validators(values[0], None, ref.target, depth + 1)
        return []

    def models_in(self, annotation: ast.expr | None, function: Function | None, module: Module, depth: int = 0) -> list[Class]:
        """Models that a type hint names, also inside unions, lists and aliases."""
        if annotation is None or depth > 6:
            return []
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                return self.models_in(ast.parse(annotation.value, mode="eval").body, function, module, depth + 1)
            except (SyntaxError, ValueError):
                return []
        if isinstance(annotation, ast.BinOp):
            return self.models_in(annotation.left, function, module, depth + 1) + self.models_in(annotation.right, function, module, depth + 1)
        if isinstance(annotation, ast.Subscript):
            inner = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
            return [cls for part in ([] if last_name(annotation.value) in _NOT_CHECKED else inner[:1] if last_name(annotation.value) == "Annotated" else inner) for cls in self.models_in(part, function, module, depth + 1)]
        ref = self.names.dotted(annotation, function, module)
        if ref.kind == "constant" and len(ref.target.values(ref.name)) == 1:
            return self.models_in(ref.target.values(ref.name)[0], None, ref.target, depth + 1)
        return [ref.target] if ref.kind == "class" and self.checks_types(ref.target) else []

    def checks_types(self, cls: Class) -> bool:
        """Does creating an object run the functions in its type hints? Pydantic does, a plain dataclass does not."""
        ancestry, libraries = self.names.ancestry(cls)
        return any(name.rpartition(".")[2] in ("BaseModel", "BaseSettings", "SQLModel") for name in libraries) or any(
            self.names.dotted(decorator.func if isinstance(decorator, ast.Call) else decorator, item.outer, item.module).name.startswith("pydantic.") for item in ancestry for decorator in item.node.decorator_list)

    def check_models(self, value: Value, annotation: ast.expr | None, function: Function | None, module: Module, act, done: set[Class] | None = None) -> None:
        """Follow the validators of the models inside an argument. A check on one field is not one on the whole argument,
        so it is recorded with the tool and not with the argument."""
        done = set() if done is None else done
        part, before = self.pool.changed(value), act.seen
        for cls in self.models_in(annotation, function, module):
            if cls in done:
                continue
            done.add(cls)
            act.seen = dict(before)
            for hint, owner in self.fields(cls).values():
                self.validated(part, hint, None, owner.module, act)
                self.check_models(part, hint, None, owner.module, act, done)
            for ancestor in self.names.ancestry(cls)[0]:
                for method in [method for methods in ancestor.methods.values() for method in methods]:
                    if method.decorated_with(*_VALIDATORS) or method.name in ("__post_init__", "model_post_init"):
                        receiver = self.pool.of(self.pool.atom(Cls, cls, None)) if method.decorated_with("field_validator", "validator") else self.pool.value((self.pool.atom(Obj, cls, (), False),), part.taint)
                        self.invoke(self.pool.atom(Func, method, receiver if method.parameters else None, None, None), self.given([part] * max(0, min(1, len(method.parameters) - 1))), act, None)
                        act.stopped = False
        act.seen = before

    def validated(self, value: Value, annotation: ast.expr | None, function: Function | None, module: Module, act) -> Value:
        """The value after the functions in its type hint ran on it."""
        for node, inside, home in self.validators(annotation, function, module):
            place = self.top_level(home)
            self.stack.append(place)
            try:
                target = self.ev(node, place)
            finally:
                self.stack.pop()
            result = self.apply(target, self.given([value]), act, None)
            act.stopped = False
            labels = {label for label, _, _ in value.deep}
            if labels and labels <= {label for label, _, _ in result.deep}:
                value = result if value.exact is None else self.pool.value(result.atoms, result.taint, result.weak, result.exact, result.tool)
            value = self.bake(value, act)
        return value

    def typed(self, annotation: ast.expr | None, function: Function | None, module: Module | None = None) -> Value:
        """A value of a declared type."""
        pool, module = self.pool, module or (function.module if function else None)
        if annotation is None:
            return pool.nothing
        if isinstance(annotation, ast.Constant):
            if isinstance(annotation.value, str):
                try:
                    return self.typed(ast.parse(annotation.value, mode="eval").body, function, module)
                except (SyntaxError, ValueError):
                    return pool.nothing
            return pool.none if annotation.value is None else pool.nothing
        if isinstance(annotation, ast.BinOp):
            parts = [part for part in (self.typed(annotation.left, function, module), self.typed(annotation.right, function, module)) if part is not pool.none]
            return pool.join(*parts) if parts else pool.none
        if isinstance(annotation, ast.Subscript):
            name = last_name(annotation.value)
            inner = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
            if name in ("Optional", "Annotated", "Required", "NotRequired", "Final", "ClassVar", "Awaitable", "type", "Type"):
                return self.typed(inner[0], function, module)
            if name == "Union":
                return pool.join(*[part for item in inner if (part := self.typed(item, function, module)) is not pool.none])
            if name in ("list", "List", "Sequence", "Iterable", "set", "Set", "tuple", "Tuple", "Iterator", "AsyncIterator", "frozenset", "Collection"):
                return pool.seq("list", (), self.typed(inner[0], function, module))
            if name in ("dict", "Dict", "Mapping", "MutableMapping", "defaultdict"):
                return pool.map((), self.typed(inner[-1], function, module))
            if name in ("Callable", "Literal"):
                return pool.of(pool.atom(Unknown, "param", "callable")) if name == "Callable" else pool.of(pool.atom(Lib, "data", None))
            return self.typed(annotation.value, function, module)
        ref = self.names.dotted(annotation, function, module)
        if ref.kind == "class":
            return pool.of(pool.atom(Lib, "data", None)) if self.is_enum(ref.target) else self.instance(ref.target)
        if ref.kind == "library":
            last = ref.name.rpartition(".")[2]
            if last in ("Any", "Callable", "TypeVar"):
                return pool.of(pool.atom(Unknown, "param", last))
            if last in ("Context", "ServerRequestContext", "RequestContext"):
                return pool.of(pool.atom(Lib, "mcp.Context", None))
            return self.path(pool.nothing) if ref.name == "pathlib.Path" else pool.of(pool.atom(Lib, ref.name, None))
        if ref.kind == "builtin" and ref.name in _DATA_TYPES:
            return pool.of(pool.atom(Lib, "data", None))
        if ref.kind == "constant":                              # an alias such as `RepoPath = Annotated[str, ...]`
            values = ref.target.values(ref.name)
            if len(values) == 1 and isinstance(values[0], (ast.Subscript, ast.BinOp, ast.Name, ast.Attribute)) and values[0] is not annotation:
                return self.typed(values[0], None, ref.target)
        return pool.nothing

    def annotation_checks(self, annotation: ast.expr | None, module: Module, default: ast.expr | None = None, exact: bool = True, depth: int = 0) -> list[Check]:
        """Restrictions that a declared type puts on an argument: numbers, listed values, patterns and sizes."""
        found, pool = [], self.pool
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                annotation = ast.parse(annotation.value, mode="eval").body
            except (SyntaxError, ValueError):
                annotation = None
        for node in (default, *(annotation.slice.elts[1:] if isinstance(annotation, ast.Subscript) and isinstance(annotation.slice, ast.Tuple) and last_name(annotation.value) == "Annotated" else ())):
            if isinstance(node, ast.Call) and last_name(node) in (*_FIELD_CALLS, "StringConstraints"):
                for keyword in node.keywords:
                    if keyword.arg in _CONSTRAINTS:
                        text = self.checks.value_text(keyword.value, module) or "?"
                        found.append(pool.check(f"type:{'pattern' if keyword.arg == 'regex' else keyword.arg}={text}", keyword.arg in ("pattern", "regex")))
        parts, stack = [], [annotation]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.BinOp):
                stack += [node.left, node.right]
            elif isinstance(node, ast.Subscript) and last_name(node.value) in ("Optional", "Union", "Annotated", "list", "List", "Sequence", "set", "Set"):
                inner = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
                stack += inner[:1] if last_name(node.value) == "Annotated" else inner
            elif node is not None and not (isinstance(node, ast.Constant) and node.value is None):
                parts.append(node)
        kinds = [self._type_check(node, module, exact, depth) for node in parts]
        if kinds and all(kinds) and len({check for group in kinds for check in group}) == 1:
            found += kinds[0]
        return found

    def _type_check(self, node: ast.expr, module: Module, exact: bool, depth: int) -> list[Check]:
        pool = self.pool
        if isinstance(node, ast.Subscript) and last_name(node.value) == "Literal":
            values = sorted(str(item.value) for item in (node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]) if isinstance(item, ast.Constant))
            return [pool.check(f"values:{{{', '.join(map(repr, values))}}}", True, ("values", None, tuple(values), "Literal") if exact and values else None)]
        ref = self.names.dotted(node, None, module)
        if ref.kind == "builtin" and ref.name in ("int", "float", "bool"):
            return [pool.check(f"type:{ref.name}")]
        if ref.kind == "class" and self.is_enum(ref.target):
            return [self.enum_check(ref.target, exact)]
        if ref.kind == "library" and ref.name in ("datetime.date", "datetime.datetime", "uuid.UUID", "decimal.Decimal"):
            return [pool.check(f"type:{ref.name}")]
        if ref.kind == "constant" and depth < 4:
            values = ref.target.values(ref.name)
            if len(values) == 1:
                return self.annotation_checks(values[0], ref.target, None, exact, depth + 1)
        return []

    # ------------------------------------------------------------ small helpers

    def hook(self, name: str) -> Atom:
        return self.pool.atom(Hook, name, FrozenGiven((), ()))

    def decorate(self, value: Value, function: Function, act) -> Value:
        """What a name refers to after its decorators ran. Decorators from libraries hand the function on."""
        for decorator in reversed(function.decorators):
            if last_name(decorator) in ("property", "staticmethod", "classmethod", "overload", "abstractmethod", "cached_property", "setter", "getter", *CONTEXT_MANAGERS):
                continue
            result = self.apply(self.ev(decorator, act), self.given([value]), act, decorator)
            if any(isinstance(atom, Func) for atom in result.atoms):
                value = self.pool.join(*[self.pool.of(atom) for atom in result.atoms if isinstance(atom, Func)])
        return value

    def decorated(self, atom: Func) -> Value:
        """A method with its decorators applied."""
        function = atom.function
        if not any(self.names.dotted(item.func if isinstance(item, ast.Call) else item, None, function.module).kind == "function" for item in function.decorators):
            return self.pool.of(atom)
        plain = self.pool.of(self.pool.atom(Func, function, None, atom.frame, None))
        act = self.top_level(function.module)
        self.stack.append(act)
        try:
            value = self.decorate(plain, function, act)
        finally:
            self.stack.pop()
        return self.pool.join(*[self.pool.of(self.pool.atom(Func, item.function, atom.receiver, item.frame, item.wraps)) if isinstance(item, Func) else self.pool.of(item) for item in value.atoms])

    def enter(self, value: Value, act, node) -> Value:
        """What `with value as x` binds."""
        results = []
        for atom in value.atoms:
            if isinstance(atom, Obj):
                name = next((name for name in ("__enter__", "__aenter__") if self.names.method(atom.cls, name)), None)
                results.append(self.call_method(self.pool.of(atom), name, self.given([]), act, node) if name else self.pool.of(atom))
                leave = next((name for name in ("__exit__", "__aexit__") if self.names.method(atom.cls, name)), None)
                if leave:
                    self.call_method(self.pool.of(atom), leave, self.given([self.pool.none] * 3), act, node)
            elif isinstance(atom, Seq) and atom.more is not None and not atom.items:
                results.append(atom.more)                       # a generator used as a context manager
            else:
                results.append(self.pool.value((atom,), value.taint, value.weak))
        return self.pool.join(*results) if results else value

    def environment(self, key: Value, act, node, default: Value | None = None) -> Value:
        """An environment variable. Only names that could hold a secret count as reading one, and a default written
        in the code marks a setting unless the name says otherwise."""
        plain = default is not None and any(item not in (None, "") for item in constants(default))
        names = [str(name) for name in constants(key)]
        if key.deep:
            self.reach("credential_read", "os.environ", key, act, node)
        elif not names:
            self.reach("credential_read", "os.environ", self.pool.nothing, act, node)
        for name in names:
            if sounds_secret(name) or (is_secret_name(name) and not plain):
                self.reach("credential_read", "os.environ", self.pool.nothing, act, node, place=name)
        note = f"os.environ[{names[0]!r}]" if len(names) == 1 else "os.environ"
        return self.pool.of(self.pool.atom(Unknown, "env", note))

    def table_use(self, node: ast.expr, key: Value, act) -> None:
        """Remember that a table was only read at the entry of the called tool."""
        names = constants(key)
        if len(names) == 1 and isinstance(node, (ast.Name, ast.Attribute)):
            act.summary.tables[id(node)] = names[0]
