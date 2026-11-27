"""Part 21 (ISO 10303-21) files, read into and written from a Model.

    >>> from stepcode import p21
    >>> model = p21.load("bracket.stp")          # or .stpZ, a file object
    >>> model.schema
    <schema automotive_design>
    >>> for face in model[model.schema.AdvancedFace]:
    ...     ...
    >>> p21.dump(model, "copy.stp")

The interface follows the ``json`` module: ``load``/``loads`` and
``dump``/``dumps``.

Reading is lenient, because files in the wild break rules: every
instance is loaded, and whatever does not fit the schema is kept as it
was and noted in ``model.problems``.  An unknown entity is kept as an
``Unknown`` instance and written back unchanged.

Writing is exact: a REAL is written as the shortest text that reads
back to the same float (``-0.``, ``1.E16``, ``5.E-324``), so a file
read and written again is bit-identical in its values.
"""

from __future__ import annotations

import bisect
import enum
import gzip
import io
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import schema as _schema
from .population import Model, Problem
from .schema import (UNKNOWN, Aggregate, Binary, Entity, Kind, Named, Select,
                     Simple, _Declared, _Wrapped)

__all__ = ["load", "loads", "dump", "dumps", "Unknown", "ParseError"]


class ParseError(ValueError):
    """The text is not Part 21 at all (as opposed to breaking a rule)."""


# --- raw values, as parsed ---------------------------------------------------

@dataclass(frozen=True, slots=True)
class Ref:
    id: int


@dataclass(frozen=True, slots=True)
class Keyword:
    """An enumeration value as written, e.g. ``.T.`` -> Keyword("T")."""
    name: str


@dataclass(frozen=True, slots=True)
class Typed:
    """A typed parameter, e.g. ``LENGTH_MEASURE(5.)``."""
    name: str
    value: object


class _Star:
    def __repr__(self):
        return "*"


STAR = _Star()        # a value derived by a subtype


class Unknown(Entity):
    """An instance of an entity the schema does not declare: kept as read
    and written back unchanged."""
    __express__ = ""
    __abstract__ = False

    def __init__(self, keyword: str, params: list):
        self.__dict__["_keyword"] = keyword
        self.__dict__["_params"] = params

    def __repr__(self):
        return f"<Unknown {self._keyword}>"


# --- tokens ------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<skip>\s+|/\*.*?\*/)
  | (?P<string>'(?:[^']|'')*')
  | (?P<ref>\#\d+)
  | (?P<enum>\.[A-Za-z_][A-Za-z0-9_]*\.)
  | (?P<real>[+-]?\d+\.\d*(?:[Ee][+-]?\d+)?)
  | (?P<int>[+-]?\d+)
  | (?P<binary>"[0-9A-Fa-f]*")
  | (?P<word>!?[A-Za-z_][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*)
  | (?P<punct>[(),;=$*])
""", re.S | re.X)


def _tokens(text: str):
    pos, end = 0, len(text)
    match = _TOKEN.match
    while pos < end:
        m = match(text, pos)
        if m is None:
            raise ParseError(f"unexpected {text[pos:pos + 20]!r}", pos)
        kind = m.lastgroup
        if kind != "skip":
            yield kind, m.group(), pos
        pos = m.end()


# --- strings -----------------------------------------------------------------

_ESCAPE = re.compile(r"\\X2\\((?:[0-9A-F]{4})+)\\X0\\|\\X4\\((?:[0-9A-F]{8})+)"
                     r"\\X0\\|\\X\\([0-9A-F]{2})|\\S\\(.)|\\P[A-I]\\|\\\\")


def _decode(literal: str) -> str:
    body = literal[1:-1].replace("''", "'")

    def unescape(m):
        if m.group(1):
            return bytes.fromhex(m.group(1)).decode("utf-16-be")
        if m.group(2):
            return bytes.fromhex(m.group(2)).decode("utf-32-be")
        if m.group(3):
            return chr(int(m.group(3), 16))
        if m.group(4):
            return chr(ord(m.group(4)) + 128)
        if m.group() == "\\\\":
            return "\\"
        return ""                                   # \PA\ .. \PI\ code page
    return _ESCAPE.sub(unescape, body)


def _encode(text: str) -> str:
    out, wide = ["'"], []

    def flush():
        if wide:
            big = any(ord(c) > 0xFFFF for c in wide)
            enc = "".join(wide).encode("utf-32-be" if big else "utf-16-be")
            out.append(("\\X4\\" if big else "\\X2\\") + enc.hex().upper()
                       + "\\X0\\")
            wide.clear()
    for c in text:
        if " " <= c <= "~":
            flush()
            out.append("''" if c == "'" else "\\\\" if c == "\\" else c)
        else:
            wide.append(c)
    flush()
    out.append("'")
    return "".join(out)


def real(x: float) -> str:
    """A REAL as the shortest Part 21 text that reads back as ``x``."""
    if not math.isfinite(x):
        raise ValueError(f"Part 21 cannot hold {x!r}")
    mantissa, _, exponent = repr(float(x)).partition("e")
    if "." not in mantissa:
        mantissa += "."
    elif mantissa.endswith(".0"):
        mantissa = mantissa[:-1]
    return mantissa + (f"E{int(exponent)}" if exponent else "")


# --- parsing -----------------------------------------------------------------

class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = list(_tokens(text))
        self.i = 0
        self._lines = None

    def line(self, pos: int) -> int:
        if self._lines is None:
            self._lines = [m.start() for m in re.finditer("\n", self.text)]
        return bisect.bisect_left(self._lines, pos) + 1

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else ("eof", "", -1)

    def take(self, text=None, kind=None):
        tok = self.peek()
        if (text is not None and tok[1].upper() != text) or \
                (kind is not None and tok[0] != kind):
            want = text or kind
            raise ParseError(f"expected {want}, found {tok[1]!r} "
                             f"at line {self.line(tok[2])}")
        self.i += 1
        return tok

    def params(self) -> list:
        self.take("(")
        values = []
        if self.peek()[1] == ")":
            self.i += 1
            return values
        while True:
            values.append(self.value())
            if self.take(kind="punct")[1] == ")":
                return values

    def value(self):
        kind, text, pos = self.peek()
        self.i += 1
        if kind == "ref":
            return Ref(int(text[1:]))
        if kind == "real":
            return float(text)
        if kind == "int":
            return int(text)
        if kind == "string":
            return _decode(text)
        if kind == "enum":
            return Keyword(text[1:-1].upper())
        if kind == "binary":
            return Binary(text[1:-1])
        if kind == "word":
            (inner,) = self.params()
            return Typed(text.upper(), inner)
        if text == "$":
            return None
        if text == "*":
            return STAR
        if text == "(":
            self.i -= 1
            return self.params()
        raise ParseError(f"unexpected {text!r} at line {self.line(pos)}")

    def record(self):
        """``KEYWORD(params)`` or a complex ``(A(..) B(..))``."""
        if self.peek()[1] == "(":
            self.i += 1
            parts = []
            while self.peek()[1] != ")":
                word = self.take(kind="word")[1].upper()
                parts.append((word, self.params()))
            self.i += 1
            return parts
        word = self.take(kind="word")[1].upper()
        return word, self.params()

    def file(self):
        self.take("ISO-10303-21")
        self.take(";")
        self.take("HEADER")
        self.take(";")
        header = []
        while self.peek()[1].upper() != "ENDSEC":
            header.append(self.record())
            self.take(";")
        self.take("ENDSEC")
        self.take(";")
        data = []
        while self.peek()[1].upper() == "DATA":
            self.i += 1
            if self.peek()[1] == "(":
                self.params()                     # Part 21 ed.3 section name
            self.take(";")
            while self.peek()[0] == "ref":
                _, ref, pos = self.take(kind="ref")
                self.take("=")
                data.append((int(ref[1:]), self.record(), pos))
                self.take(";")
            self.take("ENDSEC")
            self.take(";")
        self.take("END-ISO-10303-21")
        return header, data


# --- binding raw values to the schema ---------------------------------------

class _Binder:
    """Turns parsed records into typed instances, noting what doesn't fit."""

    def __init__(self, model: Model, parser: _Parser):
        self.model, self.parser = model, parser
        self.schema = model.schema
        self.here = None

    def problem(self, message, rule):
        id, pos = self.here
        self.model.problems.append(
            Problem(message, id, self.parser.line(pos), rule))

    def instances(self, data):
        made = []
        for id, record, pos in data:
            self.here = (id, pos)
            inst = self.create(record)
            self.model.add(inst, id)
            made.append((inst, record, id, pos))
        for inst, record, id, pos in made:
            self.here = (id, pos)
            if not isinstance(inst, Unknown):
                params = record[1] if isinstance(record, tuple) else \
                    [p for _, ps in record for p in ps]
                self.fill(inst, params)

    def create(self, record):
        try:
            if isinstance(record, tuple):
                cls = self.schema[record[0]]
                if not (isinstance(cls, type) and issubclass(cls, Entity)):
                    raise KeyError(record[0])
            else:
                cls = self.schema.complex([w for w, _ in record])
        except (KeyError, LookupError, TypeError) as e:
            name = record[0] if isinstance(record, tuple) else \
                "(" + " ".join(w for w, _ in record) + ")"
            self.problem(f"{name} is not an entity of {self.schema.name}",
                         "p21.unknown-entity")
            if isinstance(record, tuple):
                return Unknown(record[0], record[1])
            return Unknown("", record)
        if cls.__abstract__:
            self.problem(f"{cls.__name__} is ABSTRACT", "p21.abstract")
        return cls.__new__(cls)

    def fill(self, inst, params):
        cls = type(inst)
        layout = cls.__p21__
        if len(params) != len(layout):
            self.problem(f"{cls.__name__} has {len(layout)} attributes, "
                         f"{len(params)} given", "p21.attribute-count")
        for (name, owner, derived), raw in zip(layout, params):
            if derived:
                if raw is not STAR:
                    self.problem(f"{name} is derived and must be '*'",
                                 "p21.derived")
                    inst.__dict__.setdefault("_kept", {})[name] = raw
                continue
            attr = getattr(cls, name)
            if raw is None:
                if not attr.optional:
                    self.problem(f"{cls.__name__}.{name} is missing",
                                 "p21.missing")
                inst.__dict__[name] = None
                continue
            inst.__dict__[name] = self.value(attr.kind, raw,
                                             f"{cls.__name__}.{name}")

    def value(self, kind: Kind, raw, where):
        try:
            return self._value(kind, raw)
        except _Mismatch as m:
            self.problem(f"{where}: {m}", "p21.type")
            return m.kept

    def _value(self, kind, raw):
        if isinstance(raw, Ref):
            try:
                target = self.model[raw.id]
            except KeyError:
                raise _Mismatch(f"#{raw.id} does not exist", raw) from None
            if isinstance(kind, Named) and not isinstance(target, kind.target) \
                    and not isinstance(target, Unknown):
                raise _Mismatch(f"{target!r} is not a {kind.describe()}",
                                target)
            return target
        if isinstance(kind, Aggregate):
            if not isinstance(raw, list):
                raise _Mismatch(f"expected {kind.describe()}", raw)
            items = tuple(None if v is None else self._item(kind.of, v)
                          for v in raw)
            n = len(items)
            if kind.lo is not None and n < kind.lo or \
                    kind.hi is not None and n > kind.hi:
                raise _Mismatch(f"{kind.describe()} cannot hold {n} items",
                                items)
            return items
        if isinstance(kind, Simple):
            return self._simple(kind.base, raw)
        return self._named(kind.target, raw)

    def _item(self, kind, raw):
        try:
            return self._value(kind, raw)
        except _Mismatch as m:
            self.problem(str(m), "p21.type")
            return m.kept

    def _simple(self, base, raw):
        if isinstance(raw, Keyword) and base in ("boolean", "logical"):
            v = {"T": True, "F": False, "U": UNKNOWN}.get(raw.name)
            if v is not None and (base == "logical" or v is not UNKNOWN):
                return v
        elif base in ("real", "number") and isinstance(raw, (int, float)):
            return float(raw) if base == "real" else raw
        elif base == "integer" and isinstance(raw, int):
            return raw
        elif base == "string" and isinstance(raw, str) \
                and not isinstance(raw, Binary):
            return raw
        elif base == "binary" and isinstance(raw, Binary):
            return raw
        elif base == "generic":
            return self._generic(raw)
        raise _Mismatch(f"expected {base.upper()}, found {_show(raw)}", raw)

    def _named(self, t: type, raw):
        if issubclass(t, enum.Enum):
            if isinstance(raw, Keyword):
                try:
                    return t(raw.name.lower())
                except ValueError:
                    pass
            raise _Mismatch(f"{_show(raw)} is not a {t.__name__}", raw)
        if issubclass(t, Select):
            return self._select(t, raw)
        if issubclass(t, _Wrapped):
            w = t.__new__(t)
            w.value = self._value(t.__underlying__, raw)
            return w
        if getattr(t, "__underlying__", None) is not None:
            inner = self._value(t.__underlying__, raw)
            return _rewrap(t, inner)
        raise _Mismatch(f"expected {t.__name__}, found {_show(raw)}", raw)

    def _select(self, t, raw):
        if isinstance(raw, Typed):
            try:
                member = self.schema[raw.name]
            except KeyError:
                raise _Mismatch(f"{raw.name} is not declared", raw) from None
            value = self._named(member, raw.value)
            if not isinstance(value, t):
                raise _Mismatch(f"{raw.name} is not in SELECT {t.__name__}",
                                value)
            return value
        if isinstance(raw, Keyword):
            for m in _flatten(t):
                if issubclass(m, enum.Enum) and raw.name.lower() in \
                        m._value2member_map_:
                    return m(raw.name.lower())
        raise _Mismatch(f"{_show(raw)} needs a type name for SELECT "
                        f"{t.__name__}", raw)

    def _generic(self, raw):
        if isinstance(raw, Typed):
            try:
                return self._named(self.schema[raw.name], raw.value)
            except KeyError:
                return raw
        if isinstance(raw, list):
            return tuple(self._generic(v) for v in raw)
        return raw


class _Mismatch(Exception):
    def __init__(self, message, kept):
        super().__init__(message)
        self.kept = kept


def _rewrap(t, inner):
    builtin = next(b for b in t.__mro__ if b in _schema._BUILTINS)
    return builtin.__new__(t, inner)


def _flatten(select):
    for m in select.members:
        if isinstance(m, type) and issubclass(m, Select):
            yield from _flatten(m)
        else:
            yield m


def _show(raw):
    if isinstance(raw, Keyword):
        return f".{raw.name}."
    if isinstance(raw, Typed):
        return f"{raw.name}(...)"
    return repr(raw)


# --- reading -----------------------------------------------------------------

def loads(text: str, schema=None) -> Model:
    """Read Part 21 text.  ``schema`` (a Schema or a name) overrides the
    file's FILE_SCHEMA."""
    parser = _Parser(text)
    header, data = parser.file()
    head = {name.lower(): params for name, params in header}
    if schema is None:
        names = head.get("file_schema", [[]])[0]
        if not names:
            raise ParseError("no FILE_SCHEMA, and no schema given")
        schema = names[0]
    if isinstance(schema, str):
        schema = _schema.find(schema)
    model = Model(schema, header=head)
    _Binder(model, parser).instances(data)
    return model


def load(source, schema=None) -> Model:
    """Read a Part 21 file: a path, or a binary or text file object.
    Compressed files (``.stpZ``, gzip) are recognised by content."""
    if isinstance(source, (str, os.PathLike)):
        data = Path(source).read_bytes()
    else:
        data = source.read()
    if isinstance(data, bytes):
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError:
            data = data.decode("latin-1")
    return loads(data, schema)


# --- writing -----------------------------------------------------------------

class _Writer:
    def __init__(self, model: Model):
        self.model = model

    def ref(self, inst):
        try:
            return f"#{self.model.id_of(inst)}"
        except KeyError:
            raise ValueError(f"{inst!r} is not in the model") from None

    def value(self, v, kind: Kind | None) -> str:
        if v is None:
            return "$"
        if isinstance(v, Entity):
            return self.ref(v)
        if v is STAR:
            return "*"
        if isinstance(v, Ref):
            return f"#{v.id}"
        if isinstance(v, (Keyword, Typed, list)):
            return self.raw(v)
        target = kind.target if isinstance(kind, Named) else None
        in_select = (target is not None and issubclass(target, Select)) or \
            (isinstance(kind, Simple) and kind.base == "generic")
        name = getattr(type(v), "__express__", "")
        if in_select and name and not isinstance(v, Entity):
            return f"{name.upper()}({self.bare(v)})"
        return self.bare(v, kind)

    def bare(self, v, kind=None) -> str:
        """A value without its type name."""
        if v is UNKNOWN:
            return ".U."
        if isinstance(v, bool):
            return ".T." if v else ".F."
        if isinstance(v, enum.Enum):
            return f".{v.value.upper()}."
        if isinstance(v, _Wrapped):
            return self.bare(v.value)
        if isinstance(v, Binary):
            return f'"{v}"'
        if isinstance(v, str):
            return _encode(v)
        if isinstance(v, float):
            return real(v)
        if isinstance(v, int):
            return int.__repr__(v)
        if isinstance(v, tuple):
            of = kind.of if isinstance(kind, Aggregate) else \
                _element_kind(type(v), kind)
            return "(" + ",".join(self.value(x, of) for x in v) + ")"
        if isinstance(v, Entity):
            return self.ref(v)
        raise TypeError(f"cannot write {v!r} in Part 21")

    def raw(self, v) -> str:
        """A value kept as parsed."""
        if isinstance(v, Keyword):
            return f".{v.name}."
        if isinstance(v, Typed):
            return f"{v.name}({self.raw(v.value)})"
        if isinstance(v, list):
            return "(" + ",".join(self.raw(x) for x in v) + ")"
        return self.value(v, None)

    def instance(self, inst) -> str:
        if isinstance(inst, Unknown):
            if inst._keyword:
                return f"{inst._keyword}({self.params(inst._params)})"
            return "(" + "".join(f"{w}({self.params(ps)})"
                                 for w, ps in inst._params) + ")"
        cls = type(inst)
        if len(cls.__partials__) == 1:
            return f"{cls.__partials__[0].upper()}(" + \
                ",".join(self.slot(inst, s) for s in cls.__p21__) + ")"
        groups = {p: [] for p in cls.__partials__}
        for s in cls.__p21__:
            groups[s[1]].append(self.slot(inst, s))
        return "(" + "".join(f"{p.upper()}({','.join(vs)})"
                             for p, vs in groups.items()) + ")"

    def slot(self, inst, slot) -> str:
        name, _, derived = slot
        if derived:
            kept = inst.__dict__.get("_kept", {})
            return self.raw(kept[name]) if name in kept else "*"
        return self.value(inst.__dict__.get(name),
                          getattr(type(inst), name).kind)

    def params(self, params) -> str:
        return ",".join(self.raw(p) for p in params)

    def header(self) -> list[str]:
        head = dict(self.model.header)
        head.setdefault("file_description", [[""], "2;1"])
        head.setdefault("file_name", ["", "", [""], [""], "", "", ""])
        head["file_schema"] = [[self._schema_id(head)]]
        order = ["file_description", "file_name", "file_schema"]
        names = order + [n for n in head if n not in order]
        return [f"{n.upper()}({self.params(head[n])});" for n in names]

    def _schema_id(self, head) -> str:
        given = head.get("file_schema", [[]])[0]
        if given and _schema._SCHEMA_ID.sub("", given[0]).strip().lower() \
                == self.model.schema.name:
            return given[0]                        # keep the object id
        return self.model.schema.name.upper()


def _element_kind(cls, kind):
    under = getattr(cls, "__underlying__", None)
    return under.of if isinstance(under, Aggregate) else None


def dumps(model: Model) -> str:
    """Part 21 text for a model."""
    w = _Writer(model)
    lines = ["ISO-10303-21;", "HEADER;", *w.header(), "ENDSEC;", "DATA;"]
    lines += [f"#{id}={w.instance(inst)};" for id, inst in model.items()]
    lines += ["ENDSEC;", "END-ISO-10303-21;", ""]
    return "\n".join(lines)


def dump(model: Model, target, *, compress: bool | None = None) -> None:
    """Write a model to a path or file object.  ``compress`` defaults to
    true for paths ending ``.stpZ`` or ``.gz``."""
    data = dumps(model).encode("utf-8")
    if isinstance(target, (str, os.PathLike)):
        path = Path(target)
        if compress is None:
            compress = path.suffix in (".stpZ", ".gz")
        path.write_bytes(gzip.compress(data, mtime=0) if compress else data)
    else:
        target.write(gzip.compress(data, mtime=0) if compress else
                     data if isinstance(target, (io.RawIOBase,
                                                 io.BufferedIOBase))
                     else data.decode("utf-8"))
