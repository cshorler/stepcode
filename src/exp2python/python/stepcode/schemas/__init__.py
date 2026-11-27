"""Schemas by name.

    >>> from stepcode.schemas import config_control_design as ap203
    >>> ap203.CartesianPoint
    <class 'stepcode.schemas.config_control_design.CartesianPoint'>

Each name is found as ``<name>.json`` (written by ``exp2json``) in the
directories of ``STEPCODE_SCHEMA_PATH``, then in this package.
"""

from ..schema import find, search_path


def __getattr__(name: str):
    if name.startswith("__"):
        raise AttributeError(name)
    try:
        return find(name)
    except LookupError as e:
        raise AttributeError(str(e)) from None


def __dir__():
    return sorted({p.stem for d in search_path() if d.is_dir()
                   for p in d.glob("*.json")})
