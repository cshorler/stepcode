"""Type stubs (``.pyi``) for a schema, so editors and type checkers know
the classes that are otherwise built at run time.

    python -m stepcode.stubs config_control_design -o stepcode/schemas

writes ``stepcode/schemas/config_control_design.pyi``.
"""

from __future__ import annotations

import argparse
import keyword
import sys
from pathlib import Path

from .schema import SIMPLE, Schema, class_name, find

_SIMPLE = {"real": "float", "number": "float", "integer": "int",
           "string": "str", "binary": "Binary", "boolean": "bool",
           "logical": "Logical", "generic": "object"}


def _ann(spec) -> str:
    if isinstance(spec, str):
        if spec in SIMPLE:
            return _SIMPLE[spec]
        return class_name(spec.rpartition(".")[2])
    if "aggregate" in spec:
        return f"tuple[{_ann(spec['of'])}, ...]"
    return _SIMPLE[spec["base"]]


def _param(spec, types) -> str:
    """What a constructor accepts: any iterable for aggregates, and the
    plain value for a defined type (5.0 for a LengthMeasure)."""
    if isinstance(spec, dict) and "aggregate" in spec:
        return f"Iterable[{_param(spec['of'], types)}]"
    if isinstance(spec, str) and spec in types:
        t = types[spec]
        if t["kind"] == "defined" and not (isinstance(t["of"], dict) and
                                           "aggregate" in t["of"]):
            under = _param(t["of"], types)
            return f"{_ann(spec)} | {under}" if under != _ann(spec) else under
        if t["kind"] == "enumeration":
            return f"{_ann(spec)} | str"
    return _ann(spec)


def _ident(name: str) -> str:
    return name + "_" if keyword.iskeyword(name) else name


def stub(schema: Schema) -> str:
    d = schema._d
    out = [f'"""Stubs for EXPRESS schema {schema.name} (stepcode.stubs)."""',
           "import enum", "from collections.abc import Iterable",
           "from stepcode.schema import Binary, Entity, Logical, Select",
           ""]
    for name, t in d["types"].items():
        cls = class_name(name)
        if t["kind"] == "enumeration":
            out.append(f"class {cls}(enum.StrEnum):")
            out += [f"    {i.upper()} = {i!r}" for i in t["items"]]
        elif t["kind"] == "select":
            out.append(f"class {cls}(Select): ...")
        else:
            base = _ann(t["of"])
            if base in ("bool", "Logical"):
                out.append(f"class {cls}:\n    value: {base}\n"
                           f"    def __init__(self, value: {base}) -> None: ...")
            else:
                out.append(f"class {cls}({base}): ...")
        out.append("")
    for name in _build_order(schema):
        e = d["entities"][name]
        cls = schema[name]
        bases = ", ".join(class_name(s.rpartition(".")[2])
                          for s in e["supertypes"]) or "Entity"
        out.append(f"class {class_name(name)}({bases}):")
        body = []
        for a in e["attributes"]:
            opt = " | None" if a.get("optional") else ""
            body.append(f"    {_ident(a['name'])}: {_ann(a['type'])}{opt}")
        for a in e["derived"] + e["inverse"]:
            body.append(f"    {_ident(a['name'])}: {_ann(a['type'])}")
        params = []
        for attr in cls._attributes():
            if "." in attr.key or not attr.key.isidentifier():
                continue
            spec = _spec_of(schema, attr.owner, attr.name)
            default = " = None" if attr.optional else ""
            opt = " | None" if attr.optional else ""
            params.append(f"{_ident(attr.key)}: {_param(spec, d['types'])}"
                          f"{opt}{default}")
        params.sort(key=lambda p: "=" in p)          # required ones first
        body.append(f"    def __init__(self, {', '.join(['*', *params])}"
                    ") -> None: ..." if params else
                    "    def __init__(self) -> None: ...")
        out += body
        out.append("")
    return "\n".join(out)


def _spec_of(schema, owner, attr):
    for a in schema._d["entities"][owner]["attributes"]:
        if a["name"] == attr:
            return a["type"]
    return "generic"


def _build_order(schema):
    """Entities with their supertypes first, so stubs read top-down."""
    done, order = set(), []

    def visit(n):
        if n in done or n not in schema._d["entities"]:
            return
        done.add(n)
        for s in schema._d["entities"][n]["supertypes"]:
            visit(s)
        order.append(n)
    for n in schema._d["entities"]:
        visit(n)
    return order


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m stepcode.stubs",
                                 description=__doc__.splitlines()[0])
    ap.add_argument("schema", help="schema name (found on the search path)")
    ap.add_argument("-o", "--output", type=Path,
                    help="directory for <schema>.pyi (default: stdout)")
    args = ap.parse_args(argv)
    s = find(args.schema)
    text = stub(s)
    if args.output:
        (args.output / f"{s.name}.pyi").write_text(text + "\n")
    else:
        sys.stdout.write(text + "\n")


if __name__ == "__main__":
    main()
