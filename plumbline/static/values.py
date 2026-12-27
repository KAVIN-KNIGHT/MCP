"""Abstract values: what a variable may hold, which caller arguments decide it, and which checks those passed.

Values and their parts are immutable and shared: equal content means the same object. That makes comparing them
cheap, so the result of analysing a helper can be reused whenever it is called with the same values.
"""
from typing import Callable, Iterable

MAX_CONSTANTS = 24          # different literals one variable may hold before it counts as "some text"
MAX_ITEMS = 1_500           # list or table entries followed one by one
MAX_TEXTS = 4


class Check:
    """One restriction met by an argument. `strict`: it narrows what the caller can choose, not just whether a value is given."""
    __slots__ = ("text", "strict", "limit")

    def __init__(self, text: str, strict: bool, limit: tuple | None):
        self.text, self.strict, self.limit = text, strict, limit

    def __repr__(self):
        return f"Check({self.text!r})"


# A taint is a tuple of (argument, checks it passed, opaque), sorted by argument. Opaque: an unknown call changed it.
Taint = tuple


class Atom:
    """One thing a value may be. `uid` is the order of creation and only used to tell atoms apart."""
    __slots__ = ("uid",)


class Const(Atom):
    __slots__ = ("value",)


class Text(Atom):
    """Text that is partly known: literal pieces and the values between them."""
    __slots__ = ("parts",)


class Seq(Atom):
    """List, tuple or set. `more` stands for any number of further elements."""
    __slots__ = ("kind", "items", "more")


class Map(Atom):
    """Dictionary. Entries are (key, value, always present). `spread` is a dictionary merged in with unknown keys."""
    __slots__ = ("entries", "more", "spread")

    def find(self, key):
        for name, value, always in self.entries:
            if name == key and type(name) is type(key):
                return value, always
        return None


class Literal(Atom):
    """A literal table in the source that is only opened when something looks inside."""
    __slots__ = ("node", "module")


class Func(Atom):
    """A local function. `frame` holds the variables around a nested function, `wraps` what a decorator wrapped."""
    __slots__ = ("function", "receiver", "frame", "wraps")


class Cls(Atom):
    __slots__ = ("cls", "frame")


class Obj(Atom):
    """An object of a local class. `whole`: it was created in followed code, so missing attributes are really missing."""
    __slots__ = ("cls", "attrs", "whole")


class Late(Atom):
    """An attribute that other methods of the class assign later; looked up only when it is read."""
    __slots__ = ("cls", "name")


class Mod(Atom):
    __slots__ = ("module",)


class Ext(Atom):
    """A library module, class or function by its dotted name."""
    __slots__ = ("name",)


class Lib(Atom):
    """An object that came from a library. `text` is what it stands for: the path of a Path, the base URL of a client."""
    __slots__ = ("type", "text")


class Args(Atom):
    """The arguments dictionary of a tools/call request."""
    __slots__ = ()


class Request(Atom):
    """The request object of a tools/call request: `.name`, `.arguments` and `.params`."""
    __slots__ = ("tool",)


class Partial(Atom):
    __slots__ = ("target", "args", "keywords")


class Hook(Atom):
    """What the MCP library returns while tools are being registered, for example the result of `mcp.tool(...)`."""
    __slots__ = ("kind", "data")


class Super(Atom):
    __slots__ = ("receiver", "cls")


class Unknown(Atom):
    """Something that is not followed. `kind`: undefined, missing, data, env, param or cut."""
    __slots__ = ("kind", "note")


class Value:
    """A set of possible atoms plus the arguments that decide the value.

    weak: arguments that decide something about the value without being part of it, such as the result of a comparison.
    exact: the argument this value is, unchanged. tool: the value was selected by the name of the called tool.
    setting: read from a module or object, where other code or a person may set it differently.
    """
    __slots__ = ("atoms", "taint", "weak", "exact", "tool", "setting", "uid", "_deep")

    def __repr__(self):
        shown = ", ".join(f"{type(atom).__name__}({', '.join(str(getattr(atom, slot))[:40] for slot in type(atom).__slots__)})" for atom in self.atoms)
        return f"Value[{shown}]" + (f"<{', '.join(label for label, _, _ in self.taint)}>" if self.taint else "")

    @property
    def labels(self) -> tuple[str, ...]:
        """Every argument that is part of the value or decided it."""
        return tuple(dict.fromkeys([*(label for label, _, _ in self.deep), *self.weak]))

    @property
    def deep(self) -> Taint:
        """Taint of the value and of everything stored inside it."""
        if self._deep is None:
            self._deep = self.taint
            # Text and library objects carry the taint of their parts themselves, with the checks passed since.
            parts = [part.deep for atom in self.atoms if not isinstance(atom, (Text, Lib)) for part in contents(atom)]
            if parts:
                self._deep = merge_taints(self.taint, *parts)
        return self._deep


def contents(atom: Atom) -> Iterable[Value]:
    """Values stored inside an atom."""
    if isinstance(atom, Seq):
        return (*atom.items, atom.more) if atom.more is not None else atom.items
    if isinstance(atom, Map):
        return [value for _, value, _ in atom.entries] + [part for part in (atom.more, atom.spread) if part is not None]
    if isinstance(atom, Text):
        return [part for part in atom.parts if isinstance(part, Value)]
    if isinstance(atom, Lib):
        return (atom.text,) if atom.text is not None else ()
    if isinstance(atom, Obj):
        return [value for _, value in atom.attrs]
    if isinstance(atom, Partial):
        return (*atom.args, *(value for _, value in atom.keywords))
    return ()


def merge_taints(*taints: Taint) -> Taint:
    """A check counts only if the argument passed it on every route."""
    found: dict[str, tuple] = {}
    for taint in taints:
        for entry in taint:
            label, checks, opaque = entry
            known = found.get(label)
            if known is None:
                found[label] = entry
            elif known is not entry:
                found[label] = (label, known[1] & checks, known[2] and opaque)
    if len(found) < 2:
        return tuple(found.values())
    return tuple(found[label] for label in sorted(found))


class Pool:
    """Creates values so that equal content gives one shared object."""

    def __init__(self):
        self._atoms: dict[tuple, Atom] = {}
        self._values: dict[tuple, Value] = {}
        self._joins: dict[tuple[int, int], Value] = {}
        self._checks: dict[tuple, Check] = {}
        self.nothing = self.value()                          # data nobody knows anything about
        self.none = self.const(None)
        self.true, self.false = self.const(True), self.const(False)
        self.anything = self.of(self.atom(Unknown, "data", ""))

    # -------------------------------------------------------- creating

    def check(self, text: str, strict: bool = True, limit: tuple | None = None) -> Check:
        key = (text, strict, limit)
        found = self._checks.get(key)
        if found is None:
            found = self._checks[key] = Check(text, strict, limit)
        return found

    def atom(self, kind: type, *fields) -> Atom:
        key = (kind, *fields) if kind is not Const else (kind, type(fields[0]), fields[0])
        found = self._atoms.get(key)
        if found is None:
            found = kind.__new__(kind)
            for name, field in zip(kind.__slots__, fields):
                setattr(found, name, field)
            found.uid = len(self._atoms)
            self._atoms[key] = found
        return found

    def value(self, atoms: tuple = (), taint: Taint = (), weak: tuple = (), exact: str | None = None, tool: bool = False, setting: bool = False) -> Value:
        key = (tuple([atom.uid for atom in atoms]), taint, weak, exact, tool, setting)
        found = self._values.get(key)
        if found is None:
            found = Value.__new__(Value)
            found.atoms, found.taint, found.weak, found.exact, found.tool, found.setting = atoms, taint, weak, exact, tool, setting
            found.uid, found._deep = len(self._values), None
            self._values[key] = found
        return found

    def of(self, *atoms: Atom) -> Value:
        return self.value(tuple(atoms))

    def const(self, value, tool: bool = False) -> Value:
        return self.value((self.atom(Const, value),), tool=tool)

    def seq(self, kind: str, items: Iterable[Value] = (), more: Value | None = None) -> Value:
        items = tuple(items)
        if len(items) > MAX_ITEMS:
            more = self.join(*items[MAX_ITEMS:], *([more] if more is not None else []))
            items = items[:MAX_ITEMS]
        return self.of(self.atom(Seq, kind, items, more))

    def map(self, entries: Iterable[tuple], more: Value | None = None, spread: Value | None = None) -> Value:
        return self.of(self.atom(Map, tuple(entries), more, spread))

    def text(self, parts: Iterable) -> Value:
        """Joined text. Neighbouring literals are merged, so a fully known text becomes a constant."""
        merged: list = []
        parts = list(parts)
        sources = [part for part in parts if isinstance(part, Value)]
        tool = any(source.tool for source in sources)
        for part in parts:
            for piece in _pieces(part):
                if isinstance(piece, str) and merged and isinstance(merged[-1], str):
                    merged[-1] += piece
                elif piece != "":
                    merged.append(piece)
        if not merged:
            return self.const("", tool)
        if len(merged) == 1:
            return self.const(merged[0], tool) if isinstance(merged[0], str) else self.changed(merged[0])
        return self.carrying((self.atom(Text, tuple(merged[:40])),), *sources)

    def label(self, name: str, checks: frozenset = frozenset(), atoms: tuple = ()) -> Value:
        """The caller's argument `name`, as it arrives."""
        return self.value(atoms, ((name, checks, False),), exact=name)

    # -------------------------------------------------------- changing

    def with_taint(self, value: Value, taint: Taint) -> Value:
        return value if taint is value.taint else self.value(value.atoms, taint, value.weak, value.exact, value.tool, value.setting)

    def changed(self, value: Value) -> Value:
        """The same data, no longer exactly what the caller sent."""
        return value if value.exact is None else self.value(value.atoms, value.taint, value.weak, None, value.tool, value.setting)

    def with_weak(self, value: Value, labels: Iterable[str]) -> Value:
        extra = tuple(sorted({*value.weak, *labels}))
        return value if extra == value.weak else self.value(value.atoms, value.taint, extra, value.exact, value.tool, value.setting)

    def by_tool(self, value: Value, tool: bool = True) -> Value:
        return value if value.tool or not tool else self.value(value.atoms, value.taint, value.weak, value.exact, True, value.setting)

    def as_setting(self, value: Value) -> Value:
        """A plain value that was read from a module or an object. Its present content does not decide any `if`."""
        plain = not value.setting and not value.tool and any(isinstance(atom, Const) for atom in value.atoms)
        return self.value(value.atoms, value.taint, value.weak, value.exact, False, True) if plain else value

    def checked(self, value: Value, checks: Iterable[Check], labels: Iterable[str] | None = None) -> Value:
        """Add checks to the arguments in a value."""
        checks = frozenset(checks)
        wanted = None if labels is None else set(labels)
        taint = tuple((label, had | checks if wanted is None or label in wanted else had, opaque) for label, had, opaque in value.taint)
        return self.with_taint(value, taint) if taint != value.taint else value

    def carrying(self, atoms: tuple, *sources: Value, opaque: bool = False, checks: Iterable[Check] = (), weak: bool = False) -> Value:
        """A value computed from others: it carries their arguments, or with `weak` only depends on them."""
        taint = merge_taints(*[source.deep for source in sources])
        labels = tuple(sorted({label for source in sources for label in source.weak} | ({label for label, _, _ in taint} if weak else set())))
        if weak:
            return self.value(atoms, (), labels, tool=any(source.tool for source in sources))
        extra = frozenset(checks)
        if opaque or extra:
            taint = tuple((label, had | extra, known or opaque) for label, had, known in taint)
        return self.value(atoms, taint, labels, tool=any(source.tool for source in sources))

    # -------------------------------------------------------- joining

    def join(self, *values: Value) -> Value:
        """A value that may be any of the given ones."""
        result = None
        for value in values:
            result = value if result is None or result is value else self._join(result, value)
        return self.nothing if result is None else result

    def _join(self, one: Value, two: Value) -> Value:
        key = (one.uid, two.uid) if one.uid < two.uid else (two.uid, one.uid)
        found = self._joins.get(key)
        if found is None:
            weak = one.weak if one.weak == two.weak else tuple(sorted({*one.weak, *two.weak}))
            found = self._joins[key] = self.value(self._unite(one.atoms, two.atoms), merge_taints(one.taint, two.taint), weak,
                                                  one.exact if one.exact == two.exact else None, one.tool and two.tool, one.setting or two.setting)
        return found

    def _unite(self, one: tuple, two: tuple) -> tuple:
        if one == two:
            return one
        if not one or not two:
            # One route is plain unknown data: keep what is known, but remember that it may be something else.
            known = one or two
            return known if any(isinstance(atom, Unknown) for atom in known) else (*known, self.atom(Unknown, "data", ""))
        slots: dict = {}
        for atom in (*one, *two):
            slot = self._slot(atom)
            known = slots.get(slot)
            slots[slot] = atom if known is None or known is atom else self._combine(known, atom)
        atoms = list(slots.values())
        literals = [atom for atom in atoms if isinstance(atom, Const) and isinstance(atom.value, (str, int, float, bytes)) and not isinstance(atom.value, bool)]
        if len(literals) > MAX_CONSTANTS:
            atoms = [atom for atom in atoms if atom not in literals] + [self.atom(Unknown, "data", "")]
        texts = [atom for atom in atoms if isinstance(atom, Text)]
        if len(texts) > MAX_TEXTS:
            merged = self.value((), merge_taints(*[self.of(atom).deep for atom in texts]))
            atoms = [atom for atom in atoms if atom not in texts] + [self.atom(Text, ("", merged) if merged.taint else ("", self.anything))]
        return tuple(sorted(dict.fromkeys(atoms), key=lambda atom: atom.uid))

    @staticmethod
    def _slot(atom: Atom):
        """Atoms in one slot are merged into one; all others are kept side by side."""
        if isinstance(atom, Seq):
            return "seq", atom.kind
        if isinstance(atom, (Map, Args)):
            return type(atom)
        if isinstance(atom, Obj):
            return "obj", atom.cls.key
        if isinstance(atom, Lib):
            return "lib", atom.type
        return atom.uid

    def _combine(self, one: Atom, two: Atom) -> Atom:
        if isinstance(one, Seq):
            shared = 0
            while shared < min(len(one.items), len(two.items)) and one.items[shared] is two.items[shared]:
                shared += 1
            if len(one.items) == len(two.items) and one.more is two.more:
                return self.atom(Seq, one.kind, tuple(self.join(a, b) for a, b in zip(one.items, two.items)), one.more)
            rest = [*one.items[shared:], *two.items[shared:], *(part for part in (one.more, two.more) if part is not None)]
            return self.atom(Seq, one.kind, one.items[:shared], self.join(*rest))
        if isinstance(one, Map):
            entries, others = {}, {name: (value, always) for name, value, always in two.entries}
            for name, value, always in one.entries:
                if name in others:
                    other, also = others.pop(name)
                    entries[name] = (self.join(value, other), always and also)
                else:
                    entries[name] = (value, False)
            entries.update({name: (value, False) for name, (value, _) in others.items()})
            mores, spreads = ([part for part in pair if part is not None] for pair in ((one.more, two.more), (one.spread, two.spread)))
            return self.atom(Map, tuple((name, value, always) for name, (value, always) in entries.items()),
                             self.join(*mores) if mores else None, self.join(*spreads) if spreads else None)
        if isinstance(one, Obj):
            left, right = dict(one.attrs), dict(two.attrs)
            attrs = tuple((name, self.join(*[side[name] for side in (left, right) if name in side])) for name in sorted({*left, *right}))
            return self.atom(Obj, one.cls, attrs, one.whole and two.whole)
        if isinstance(one, Lib):
            texts = [part for part in (one.text, two.text) if part is not None]
            return self.atom(Lib, one.type, self.join(*texts) if len(texts) == 2 else None)
        return one


def _pieces(part) -> tuple:
    """Literal and unknown pieces of a text, a path or any other value."""
    if isinstance(part, str):
        return (part,)
    if len(part.atoms) == 1:
        atom = part.atoms[0]
        if isinstance(atom, Const) and not isinstance(atom.value, bytes) and not part.taint:
            return (str(atom.value),)
        if isinstance(atom, Text):
            return atom.parts
        if isinstance(atom, Lib) and atom.type == "pathlib.Path" and atom.text is not None:
            return _pieces(atom.text)
    return (part,)


def pieces(value: Value) -> tuple:
    return _pieces(value)


def literal_text(value: Value) -> str | None:
    """The text a value stands for when all of it is known."""
    parts = _pieces(value)
    return "".join(parts) if all(isinstance(part, str) for part in parts) else None


def constants(value: Value) -> list:
    """All literals a value may be, or an empty list when it may be anything else."""
    return [atom.value for atom in value.atoms] if value.atoms and not value.taint and all(isinstance(atom, Const) for atom in value.atoms) else []


def single(value: Value, kind: type | tuple) -> Atom | None:
    """The only atom of a value, if it is of this kind."""
    return value.atoms[0] if len(value.atoms) == 1 and isinstance(value.atoms[0], kind) else None


def rename(pool: Pool, value: Value, change: Callable[[Value], Value]) -> Value:
    """Apply a change to a value and everything stored in it."""
    atoms = []
    for atom in value.atoms:
        if isinstance(atom, Seq):
            atom = pool.atom(Seq, atom.kind, tuple(rename(pool, item, change) for item in atom.items), rename(pool, atom.more, change) if atom.more is not None else None)
        elif isinstance(atom, Map):
            atom = pool.atom(Map, tuple((key, rename(pool, item, change), always) for key, item, always in atom.entries),
                             rename(pool, atom.more, change) if atom.more is not None else None, rename(pool, atom.spread, change) if atom.spread is not None else None)
        atoms.append(atom)
    return change(pool.value(tuple(atoms), value.taint, value.weak, value.exact, value.tool))
