"""EXPRESS schemas as Python classes, built from exp2json descriptions.

    >>> from stepcode import schemas
    >>> ccd = schemas.config_control_design
    >>> p = ccd.CartesianPoint(name="origin", coordinates=(0.0, 0.0, 0.0))
    >>> isinstance(p, ccd.Point)
    True

Nothing here is generated code.  ``exp2json`` writes a description of
each schema (data), and this module turns it into ordinary classes when
the schema is first used:

- an ENTITY becomes a class; SUBTYPE OF becomes inheritance;
- a defined type over a simple type subclasses ``float``, ``int`` or
  ``str``, so ``LengthMeasure(5.0) + 1`` is just arithmetic;
- an ENUMERATION becomes a ``StrEnum``: ``KnotType.UNIFORM_KNOTS``, equal
  to ``"uniform_knots"``;
- a SELECT becomes a class that ``isinstance`` understands, but that has
  no instances of its own;
- LOGICAL is ``True``, ``False`` or ``UNKNOWN``.

Constructors check what they are given and raise ``TypeError`` or
``ValueError`` at the point of error.  Readers of files in the wild do
not go through the constructors: they load what is there and report
problems instead (see ``stepcode.p21``).
"""

from __future__ import annotations

import enum
import json
import os
import re
from collections.abc import Iterator, Mapping
from functools import cached_property
from pathlib import Path

__all__ = [
    "UNKNOWN", "Logical", "Binary", "Entity", "Select", "Schema", "NotEvaluated",
    "load", "find", "class_name",
]

FORMAT = "stepcode-schema/1"


# --- LOGICAL ---------------------------------------------------------------

class _Unknown:
    """The third LOGICAL value.  It is neither true nor false, so using
    it as a condition is an error rather than a silent guess."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __bool__(self):
        raise TypeError("UNKNOWN is neither true nor false")

    def __repr__(self):
        return "UNKNOWN"

    def __reduce__(self):
        return (_Unknown, ())


UNKNOWN = _Unknown()
Logical = bool | _Unknown          # for annotations: True, False or UNKNOWN


class NotEvaluated(AttributeError):
    """A derived attribute, which needs the rule compiler to evaluate."""


# --- names -----------------------------------------------------------------

def class_name(express_name: str) -> str:
    """``b_spline_surface_with_knots`` -> ``BSplineSurfaceWithKnots``."""
    return "".join(part[:1].upper() + part[1:]
                   for part in express_name.split("_"))


# --- type specifications ---------------------------------------------------
#
# A spec in the description is one of:
#   "integer" | "real" | "number" | "string" | "binary" | "boolean" |
#   "logical" | "generic"                      a simple type
#   "name" or "schema.name"                    a declared type or entity
#   {"base": "real", "precision": n}           parameterised simple type
#   {"base": "string", "width": n, "fixed": b}
#   {"aggregate": "list", "lo": 0, "hi": null, "unique": b, "optional": b,
#    "of": spec}
#
# Each spec compiles to a Kind, which checks Python values.

SIMPLE = {"integer", "real", "number", "string", "binary", "boolean",
          "logical", "generic"}


class Kind:
    """What a value of one attribute or type may be."""

    def check(self, value):
        """Return ``value`` (normalised) or raise TypeError/ValueError."""
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError


class Simple(Kind):
    def __init__(self, base: str):
        self.base = base

    def check(self, value):
        b = self.base
        if b == "real" or b == "number":
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return value if isinstance(value, float) or b == "number" \
                    else float(value)
        elif b == "integer":
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        elif b == "string":
            if isinstance(value, str):
                return value
        elif b == "binary":
            if isinstance(value, Binary):
                return value
        elif b == "boolean":
            if isinstance(value, bool):
                return value
        elif b == "logical":
            if isinstance(value, bool) or value is UNKNOWN:
                return value
        elif b == "generic":
            return value
        raise TypeError(f"expected {self.describe()}, got {value!r}")

    def describe(self):
        return self.base.upper()


class Named(Kind):
    """A reference to a declared type or entity, resolved on first use."""

    def __init__(self, schema: Schema, ref: str):
        self.schema, self.ref = schema, ref

    @cached_property
    def target(self) -> type:
        return self.schema._resolve(self.ref)

    def check(self, value):
        t = self.target
        if isinstance(value, t):
            return value
        if issubclass(t, enum.Enum) and isinstance(value, str):
            try:
                return t(value.lower())
            except ValueError:
                pass
        elif _is_defined(t) and not isinstance(value, Entity):
            return t(value)               # LengthMeasure(5.0) from 5.0
        if issubclass(t, Select) and not isinstance(value, Entity):
            raise TypeError(f"{value!r} is ambiguous for SELECT "
                            f"{t.__name__}: wrap it in one of "
                            f"{', '.join(m.__name__ for m in t.members)}")
        raise TypeError(f"expected {self.describe()}, got {value!r}")

    def describe(self):
        return self.target.__name__


class Aggregate(Kind):
    def __init__(self, kind: str, lo, hi, of: Kind, unique=False,
                 optional=False):
        self.kind, self.lo, self.hi, self.of = kind, lo, hi, of
        self.unique, self.optional = unique, optional

    def check(self, value):
        if isinstance(value, (str, bytes, Mapping)) or \
                not hasattr(value, "__iter__"):
            raise TypeError(f"expected {self.describe()}, got {value!r}")
        items = tuple(None if (v is None and self.optional) else
                      self.of.check(v) for v in value)
        n = len(items)
        if self.lo is not None and n < self.lo or \
                self.hi is not None and n > self.hi:
            raise ValueError(f"{self.describe()} cannot hold {n} items")
        if self.unique and len(set(map(id, items))) != n:
            raise ValueError(f"{self.describe()} items must be unique")
        return items

    def describe(self):
        hi = "?" if self.hi is None else self.hi
        return f"{self.kind.upper()} [{self.lo}:{hi}] OF {self.of.describe()}"


class Binary(str):
    """A BINARY value in its Part 21 form: a digit giving the unused bits
    in the first hex digit, then the hex digits."""


# --- declared types ----------------------------------------------------------

class _Declared:
    """Mixed into every class built from a description."""
    __express__: str = ""         # the EXPRESS name, lower case
    __schema__: Schema


def _is_defined(t: type) -> bool:
    return isinstance(t, type) and issubclass(t, _Declared) \
        and getattr(t, "__underlying__", None) is not None


class _Wrapped(_Declared):
    """A defined type over BOOLEAN or LOGICAL, which Python cannot
    subclass: the value is kept in ``.value``."""
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = type(self).__underlying__.check(value)

    def __eq__(self, other):
        return self.value == (other.value if isinstance(other, _Wrapped)
                              else other)

    def __hash__(self):
        return hash(self.value)

    def __repr__(self):
        return f"{type(self).__name__}({self.value!r})"


_BUILTINS = (float, int, str, tuple)


def _defined_repr(self):
    builtin = next(b for b in type(self).__mro__ if b in _BUILTINS)
    return f"{type(self).__name__}({builtin.__repr__(self)})"


def _defined_new(cls, value=()):
    """``__new__`` of defined types over REAL, INTEGER, STRING, BINARY or
    an aggregate: check, then build the builtin value."""
    value = cls.__underlying__.check(value)
    builtin = next(b for b in cls.__mro__ if b in _BUILTINS)
    return builtin.__new__(cls, value)


class _SelectMeta(type):
    @property
    def members(cls) -> tuple:
        """The member types, resolved on first use."""
        if "_members" not in cls.__dict__:
            cls._members = tuple(Named(cls.__schema__, n).target
                                 for n in cls.__member_names__)
        return cls._members

    def __instancecheck__(cls, value):
        return any(isinstance(value, m) for m in cls.members)

    def __subclasscheck__(cls, other):
        return type.__subclasscheck__(cls, other) or \
            any(issubclass(other, m) for m in cls.members)


class Select(_Declared, metaclass=_SelectMeta):
    """Base of SELECT types.  ``isinstance(v, SomeSelect)`` is true when
    ``v`` is a value of any member type."""
    __member_names__: tuple = ()

    def __new__(cls, *args, **kw):
        raise TypeError(f"{cls.__name__} is a SELECT: construct one of "
                        f"{', '.join(m.__name__ for m in cls.members)}")


# --- entities --------------------------------------------------------------

class Attribute:
    """An explicit attribute: checks values on assignment.

    ``key`` is where the value is kept: the attribute's name, or
    ``owner.name`` when two supertypes declare attributes of that name."""

    def __init__(self, name: str, kind: Kind, optional: bool, owner: str,
                 key: str | None = None):
        self.name, self.kind, self.optional, self.owner = \
            name, kind, optional, owner
        self.key = key or name

    def __get__(self, inst, cls=None):
        if inst is None:
            return self
        return inst.__dict__.get(self.key)

    def __set__(self, inst, value):
        if value is None:
            if not self.optional:
                raise ValueError(f"{self.name} is not OPTIONAL")
        else:
            try:
                value = self.kind.check(value)
            except (TypeError, ValueError) as e:
                e.add_note(f"in attribute {self.owner}.{self.name}")
                raise
        inst.__dict__[self.key] = value

    def __repr__(self):
        opt = "OPTIONAL " if self.optional else ""
        return f"<attribute {self.name} : {opt}{self.kind.describe()}>"


class _Ambiguous:
    """A name that two supertypes both declare: use the qualified name."""

    def __init__(self, name, keys):
        self.name, self.keys = name, keys

    def __get__(self, inst, cls=None):
        if inst is None:
            return self
        raise AttributeError(f"{self.name!r} is ambiguous: use one of "
                             f"{', '.join(map(repr, self.keys))} "
                             f"with getattr()")

    __set__ = __get__


class Derived:
    """A derived attribute.  Its expression is not evaluated yet."""

    def __init__(self, name: str, owner: str):
        self.name, self.owner = name, owner

    def __get__(self, inst, cls=None):
        if inst is None:
            return self
        raise NotEvaluated(f"{self.owner}.{self.name} is DERIVEd; "
                           "derived attributes are not evaluated yet")


class Inverse:
    """An INVERSE attribute, answered by the model holding the instance."""

    def __init__(self, name: str, entity: Named, attribute: str):
        self.name, self.entity, self.attribute = name, entity, attribute

    def __get__(self, inst, cls=None):
        if inst is None:
            return self
        model = inst.__dict__.get("_model")
        if model is None:
            return ()
        return model.users(inst, self.entity.target, self.attribute)


class Entity(_Declared):
    """Base of all entity classes.

    Construct with keyword arguments, or positionally in Part 21 order::

        CartesianPoint(name="", coordinates=(0.0, 0.0, 0.0))
        CartesianPoint("", (0.0, 0.0, 0.0))

    Every mandatory explicit attribute must be given.
    """

    __abstract__ = False
    __p21__: tuple = ()           # ((name, owner, derived), ...) Part 21 order
    __partials__: tuple = ()      # EXPRESS names, for complex instances

    def __init__(self, *args, **kwargs):
        cls = type(self)
        if cls.__abstract__:
            raise TypeError(f"{cls.__name__} is ABSTRACT")
        slots = [name for name, _, derived in cls.__p21__ if not derived]
        if len(args) > len(slots):
            raise TypeError(f"{cls.__name__} takes {len(slots)} attributes, "
                            f"{len(args)} given")
        given = dict(zip(slots, args))
        for name, value in kwargs.items():
            if name not in slots:
                raise TypeError(f"{cls.__name__} has no explicit attribute "
                                f"{name!r}")
            if name in given:
                raise TypeError(f"{name!r} given twice")
            given[name] = value
        for name in slots:
            attr = getattr(cls, name)
            if name not in given and not attr.optional:
                raise TypeError(f"{cls.__name__} needs {name!r}")
            setattr(self, name, given.get(name))

    def __repr__(self):
        model = self.__dict__.get("_model")
        ref = f" #{model.id_of(self)}" if model is not None else ""
        return f"<{type(self).__name__}{ref}>"

    @classmethod
    def _attributes(cls):
        """The explicit attributes, in Part 21 order (excluding derived)."""
        return tuple(getattr(cls, n) for n, _, d in cls.__p21__ if not d)


# --- schema ----------------------------------------------------------------

class Schema:
    """One EXPRESS schema: its classes by Python name (``schema.Circle``),
    or by EXPRESS name (``schema["circle"]``)."""

    def __init__(self, description: dict, *, path=None, resolver=None):
        if description.get("format") != FORMAT:
            raise ValueError(f"not a {FORMAT} description")
        self.name: str = description["schema"]
        self.path = path
        self._d = description
        self._find = resolver or find
        self._classes: dict[str, type] = {}
        self._building: set[str] = set()
        self._imports: dict[str, tuple[Schema, str]] = {}
        for item in description.get("interface", ()):
            other = item.get("use") or item.get("reference")
            if item["items"] is None:
                self._imports.setdefault("*" + other, (None, other))
            else:
                for it in item["items"]:
                    self._imports[it.get("as", it["name"])] = (
                        None, f"{other}.{it['name']}")

    def __repr__(self):
        return f"<schema {self.name}>"

    # -- lookup --

    def __getitem__(self, express_name: str) -> type:
        return self._resolve(express_name.lower())

    def __getattr__(self, python_name: str) -> type:
        if python_name.startswith("_"):
            raise AttributeError(python_name)
        try:
            return self._resolve(self._python_names[python_name])
        except KeyError:
            raise AttributeError(
                f"schema {self.name} has no {python_name!r}") from None

    def __contains__(self, express_name: str) -> bool:
        n = express_name.lower()
        return n in self._d["entities"] or n in self._d["types"]

    def __iter__(self) -> Iterator[type]:
        """All entity classes, in name order."""
        return (self._resolve(n) for n in self._d["entities"])

    def __dir__(self):
        return [*super().__dir__(), *self._python_names]

    @cached_property
    def _python_names(self) -> dict[str, str]:
        return {class_name(n): n for n in (*self._d["types"],
                                           *self._d["entities"])}

    def entity_names(self) -> list[str]:
        return list(self._d["entities"])

    # -- building --

    def _resolve(self, ref: str) -> type:
        if "." in ref:
            other, ref = ref.split(".", 1)
            if other != self.name:
                return self._find(other)[ref]
        if ref in self._classes:
            return self._classes[ref]
        if ref in self._d["entities"]:
            return self._entity(ref)
        if ref in self._d["types"]:
            return self._type(ref)
        if ref in self._imports:
            return self._resolve(self._imports[ref][1])
        for key, (_, other) in self._imports.items():
            if key.startswith("*") and ref in self._find(other):
                return self._find(other)[ref]
        raise KeyError(f"{ref!r} is not declared in schema {self.name}")

    def kind(self, spec) -> Kind:
        """Compile a type specification from the description."""
        if isinstance(spec, str):
            return Simple(spec) if spec in SIMPLE else Named(self, spec)
        if "aggregate" in spec:
            return Aggregate(spec["aggregate"], spec["lo"], spec["hi"],
                             self.kind(spec["of"]), spec.get("unique", False),
                             spec.get("optional", False))
        if "base" in spec:
            return Simple(spec["base"])
        raise ValueError(f"unsupported type specification {spec!r}")

    def _type(self, name: str) -> type:
        d = self._d["types"][name]
        attrs = {"__express__": name, "__schema__": self,
                 "__module__": f"stepcode.schemas.{self.name}",
                 "__qualname__": class_name(name)}
        if d["kind"] == "enumeration":
            cls = enum.StrEnum(class_name(name),
                               [(i.upper(), i) for i in d["items"]],
                               module=attrs["__module__"])
            cls.__express__, cls.__schema__ = name, self
        elif d["kind"] == "select":
            cls = _SelectMeta(class_name(name), (Select,), {
                **attrs, "__member_names__": tuple(d["items"])})
        else:
            kind = self.kind(d["of"])
            base = self._python_base(kind)
            attrs["__underlying__"] = kind
            if base is _Wrapped:
                cls = type(class_name(name), (_Wrapped,), attrs)
            elif issubclass(base, (enum.Enum, Select)):
                cls = base               # TYPE a = an enumeration or SELECT
            else:
                attrs["__new__"] = _defined_new
                attrs["__repr__"] = _defined_repr
                bases = (base,) if issubclass(base, _Declared) \
                    else (base, _Declared)
                cls = type(class_name(name), bases, attrs)
        self._classes[name] = cls
        return cls

    def _python_base(self, kind: Kind) -> type:
        if isinstance(kind, Aggregate):
            return tuple
        if isinstance(kind, Named):
            return kind.target
        return {"real": float, "number": float, "integer": int,
                "string": str, "binary": Binary, "boolean": _Wrapped,
                "logical": _Wrapped, "generic": object}[kind.base]

    def _entity(self, name: str) -> type:
        if name in self._building:
            raise RecursionError(f"cyclic SUBTYPE OF at {name}")
        self._building.add(name)
        d = self._d["entities"][name]
        bases = tuple(self._resolve(s) for s in d["supertypes"]) or (Entity,)
        ns = {"__express__": name, "__schema__": self,
              "__module__": f"stepcode.schemas.{self.name}",
              "__abstract__": d["abstract"], "__doc__": _entity_doc(name, d)}
        for a in d["attributes"]:
            ns[a["name"]] = Attribute(a["name"], self.kind(a["type"]),
                                      a.get("optional", False), name)
        for a in d["derived"]:
            ns[a["name"]] = Derived(a["name"], name)
        for a in d["inverse"]:
            target = a["type"]
            while isinstance(target, dict):
                target = target["of"]
            ns[a["name"]] = Inverse(a["name"], Named(self, target), a["for"])
        ns["__p21__"] = _settle_clashes(
            self, ns, _p21_layout(self, name, d, bases))
        ns["__partials__"] = (name,)
        cls = _repair(self, type(class_name(name), bases, ns))
        self._classes[name] = cls
        self._building.discard(name)
        return cls

    def complex(self, names) -> type:
        """The class of a complex instance combining several entities,
        e.g. ``schema.complex(["length_unit", "si_unit"])``."""
        names = sorted({n.lower() for n in names})
        key = "+".join(names)
        if key in self._classes:
            return self._classes[key]
        classes = [self._resolve(n) for n in names]
        leaves = [c for c in classes
                  if not any(o is not c and issubclass(o, c) for o in classes)]
        if len(leaves) == 1:
            return leaves[0]
        partials = sorted({b.__express__ for c in leaves for b in c.__mro__
                           if issubclass(b, Entity) and b.__express__})
        layout = tuple(e for p in partials for e in self._complex_slots(p,
                       leaves))
        ns = {"__express__": "", "__schema__": self, "__abstract__": False,
              "__module__": f"stepcode.schemas.{self.name}",
              "__partials__": tuple(partials)}
        ns["__p21__"] = _settle_clashes(self, ns, layout)
        cls = _repair(self, type("_".join(c.__name__ for c in leaves),
                                 tuple(leaves), ns))
        self._classes[key] = cls
        return cls

    def _complex_slots(self, partial, leaves):
        """A partial entity's own explicit attributes, marked derived when
        any entity in the complex instance derives them."""
        derived = {(_bare(k), o) for c in leaves for k, o, dv in c.__p21__
                   if dv}
        for key, owner, _ in self._resolve(partial).__p21__:
            if owner == partial:
                name = _bare(key)
                yield (name, owner, (name, owner) in derived)


def _settle_clashes(schema: Schema, ns: dict, layout: tuple) -> tuple:
    """Give attributes declared by several supertypes under one name a
    qualified key each (``owner.name``), and make the plain name refer to
    the only explicit one, or report it ambiguous."""
    counts: dict[str, int] = {}
    for key, _, _ in layout:
        counts[key] = counts.get(key, 0) + 1
    if all(c == 1 for c in counts.values()):
        return layout
    settled = []
    for key, owner, derived in layout:
        if counts[key] > 1:
            name, key = key, f"{owner}.{key}"
            if not derived:
                a = getattr(schema._resolve(owner), name)
                ns[key] = Attribute(name, a.kind, a.optional, owner, key)
        settled.append((key, owner, derived))
    for name, c in counts.items():
        if c > 1:
            keys = [k for k, _, d in settled
                    if not d and k.endswith("." + name)]
            ns[name] = (ns[keys[0]] if len(keys) == 1
                        else _Ambiguous(name, keys))
    return tuple(settled)


def _repair(schema: Schema, cls: type) -> type:
    """With several supertypes, a plain name may resolve (by Python's MRO)
    to another branch's derived attribute while Part 21 holds it as
    explicit: make the explicit one win."""
    for key, owner, derived in cls.__p21__:
        if not derived and not isinstance(getattr(cls, key), Attribute):
            a = schema._resolve(owner).__dict__[_bare(key)]
            setattr(cls, key, a)
    return cls


def _bare(key: str) -> str:
    return key.rpartition(".")[2]


def _p21_layout(schema: Schema, name: str, d: dict, bases) -> tuple:
    """Explicit attributes in Part 21 order: supertypes first, in the
    order of SUBTYPE OF, each inherited attribute once; then this
    entity's own.  Redeclared attributes keep their place; attributes a
    subtype DERIVEs become ``*`` (derived=True)."""
    layout: list[list] = []
    seen = set()
    for b in bases:
        for key, owner, derived in getattr(b, "__p21__", ()):
            n = _bare(key)
            if (n, owner) not in seen:
                seen.add((n, owner))
                layout.append([n, owner, derived])
            elif derived:                  # derived along another branch
                for slot in layout:
                    if slot[0] == n and slot[1] == owner:
                        slot[2] = True
    for a in d["attributes"]:
        if not a.get("redeclares"):
            layout.append([a["name"], name, False])
    for a in d["derived"]:
        if a.get("redeclares"):
            line = {c.__express__ for c in
                    schema._resolve(a["redeclares"]).__mro__
                    if issubclass(c, Entity)}
            for slot in layout:
                if slot[0] == a["name"] and slot[1] in line:
                    slot[2] = True
    return tuple(tuple(s) for s in layout)


def _entity_doc(name, d) -> str:
    lines = [f"ENTITY {name}"]
    if d["supertypes"]:
        lines.append(f"  SUBTYPE OF ({', '.join(d['supertypes'])})")
    for a in d["attributes"]:
        opt = "OPTIONAL " if a.get("optional") else ""
        lines.append(f"  {a['name']} : {opt}{_spec_text(a['type'])}")
    return "\n".join(lines)


def _spec_text(spec) -> str:
    if isinstance(spec, str):
        return spec.upper() if spec in SIMPLE else spec
    if "aggregate" in spec:
        hi = "?" if spec["hi"] is None else spec["hi"]
        return f"{spec['aggregate'].upper()} [{spec['lo']}:{hi}] OF " \
               f"{_spec_text(spec['of'])}"
    return spec.get("base", "?").upper()


# --- finding descriptions ---------------------------------------------------

_cache: dict[str, Schema] = {}
_SCHEMA_ID = re.compile(r"\s*\{.*\}\s*$")


def search_path() -> list[Path]:
    """Where descriptions are found: ``STEPCODE_SCHEMA_PATH`` entries,
    then the ``stepcode/schemas`` package directory."""
    env = os.environ.get("STEPCODE_SCHEMA_PATH", "")
    return [*(Path(p) for p in env.split(os.pathsep) if p),
            Path(__file__).parent / "schemas"]


def load(path) -> Schema:
    """Load one description file."""
    path = Path(path)
    with path.open(encoding="utf-8") as f:
        schema = Schema(json.load(f), path=path)
    _cache.setdefault(schema.name, schema)
    return schema


def find(name: str) -> Schema:
    """The schema called ``name``.  Accepts a FILE_SCHEMA entry such as
    ``'AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'``."""
    key = _SCHEMA_ID.sub("", name).strip().lower()
    if key not in _cache:
        for directory in search_path():
            candidate = directory / f"{key}.json"
            if candidate.is_file():
                _cache[key] = load(candidate)
                break
        else:
            raise LookupError(f"no description of schema {key!r} on "
                              f"{[str(p) for p in search_path()]}")
    return _cache[key]
