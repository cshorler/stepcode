"""Shared test setup: run exp2json once per test run.

Set ``EXP2JSON`` to the generator (CTest does).  Without it the tests
that need generated descriptions are skipped, not failed.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from functools import cache
from pathlib import Path

HERE = Path(__file__).parent
REPO = HERE.parents[3]
DATA = REPO / "data"

SCHEMAS = {
    "slice_schema": HERE / "schemas" / "slice.exp",
    "config_control_design": DATA / "ap203" / "ap203.exp",
    "automotive_design": DATA / "ap214e3" / "AP214E3_2010.exp",
    "ap209_multidisciplinary_analysis_and_design_mim_lf":
        DATA / "ap209" / "ap209_N8334_mim_lf.exp",
}


def exp2json() -> str | None:
    tool = os.environ.get("EXP2JSON") or shutil.which("exp2json")
    return tool if tool and Path(tool).exists() else None


@cache
def generated() -> Path:
    """A directory of descriptions for SCHEMAS, on STEPCODE_SCHEMA_PATH."""
    tool = exp2json()
    if tool is None:
        raise unittest.SkipTest("exp2json not found: set EXP2JSON")
    out = Path(tempfile.mkdtemp(prefix="stepcode-schemas-"))
    for source in dict.fromkeys(SCHEMAS.values()):
        run(tool, source, out)
    os.environ["STEPCODE_SCHEMA_PATH"] = str(out)
    return out


def run(tool, source, out) -> list[str]:
    r = subprocess.run([tool, "-o", str(out), str(source)],
                       capture_output=True, text=True, check=True)
    return [line for line in r.stdout.splitlines() if line.endswith(".json")]


def schema(name):
    generated()
    from stepcode.schema import find
    return find(name)
