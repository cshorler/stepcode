"""A population of entity instances governed by one schema (SDAI model).

    >>> model = Model(ccd)
    >>> p = model.add(ccd.CartesianPoint(name="", coordinates=(0., 0., 0.)))
    >>> model[ccd.Point]                  # an extent: includes subtypes
    (<CartesianPoint #1>,)
    >>> model[1] is p
    True
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from .schema import Entity, Schema

__all__ = ["Model", "Problem"]


@dataclass(frozen=True)
class Problem:
    """Something a reader noticed and kept going past."""
    message: str
    instance: int | None = None   # Part 21 instance id, when there is one
    line: int | None = None
    rule: str = ""                # stable check name, e.g. "p21.unknown-entity"

    def __str__(self):
        where = f"#{self.instance}" if self.instance is not None else ""
        line = f" (line {self.line})" if self.line else ""
        return f"{where:>8}  {self.message}{line}".lstrip()


@dataclass
class Model:
    """Instances of one schema, in the order they were added.

    - ``model[EntityClass]``: all instances of that type and its subtypes;
    - ``model[42]``: the instance whose id is 42;
    - ``model.users(x)``: the instances that refer to ``x``;
    - ``model.problems``: what loading noticed (empty when all is well).
    """
    schema: Schema
    header: dict = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    def __post_init__(self):
        self._by_id: dict[int, Entity] = {}
        self._ids: dict[int, int] = {}            # id(instance) -> id
        self._users = None
        self._next = 1

    # -- building --

    def add(self, instance: Entity, id: int | None = None) -> Entity:
        """Add an instance (and return it).  Ids are kept when given, so a
        file read and written again keeps its numbering."""
        if not isinstance(instance, Entity):
            raise TypeError(f"not an entity instance: {instance!r}")
        if instance.__dict__.get("_model") not in (None, self):
            raise ValueError(f"{instance!r} belongs to another model")
        if id is None:
            id = self._next
        elif id in self._by_id and self._by_id[id] is not instance:
            raise ValueError(f"#{id} is already used")
        self._next = max(self._next, id + 1)
        self._by_id[id] = instance
        self._ids[_pyid(instance)] = id
        instance.__dict__["_model"] = self
        self._users = None
        return instance

    def id_of(self, instance: Entity) -> int:
        return self._ids[_pyid(instance)]

    # -- reading --

    def __len__(self):
        return len(self._by_id)

    def __iter__(self) -> Iterator[Entity]:
        return iter(self._by_id.values())

    def __contains__(self, instance):
        return _pyid(instance) in self._ids

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._by_id[key]
        if isinstance(key, type):
            return tuple(i for i in self._by_id.values() if isinstance(i, key))
        if isinstance(key, str):
            return self[self.schema[key]]
        raise TypeError(f"model[...] takes an id, a class or a name, "
                        f"not {key!r}")

    def items(self):
        """(id, instance) pairs."""
        return self._by_id.items()

    def users(self, instance: Entity, of: type = Entity,
              attribute: str | None = None) -> tuple[Entity, ...]:
        """Instances of ``of`` that refer to ``instance``, optionally only
        through ``attribute``.  This answers INVERSE attributes."""
        if self._users is None:
            self._users = defaultdict(list)
            for user in self._by_id.values():
                for name, value in user.__dict__.items():
                    if name.startswith("_"):
                        continue
                    for ref in _references(value):
                        self._users[_pyid(ref)].append((user, name))
        return tuple(dict.fromkeys(
            u for u, name in self._users.get(_pyid(instance), ())
            if isinstance(u, of) and attribute in (None, name)))

    def __repr__(self):
        return f"<Model {self.schema.name}: {len(self)} instances" + \
               (f", {len(self.problems)} problems>" if self.problems else ">")


_pyid = id


def _references(value):
    if isinstance(value, Entity):
        yield value
    elif isinstance(value, tuple):
        for v in value:
            yield from _references(v)
