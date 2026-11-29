"""Reports: YAML definitions turned into SQL, then post-processed in Python.

    definitions/*.yml ──load──> Definition ──engine.run──> Result ──render──> text

``run(conn, "fleet_utilisation", {"start": "2026-02-01"})`` is the whole interface.
See ``definitions`` for the file format.
"""

from .definitions import Definition, ReportError, UnknownReport, load, load_all, names
from .engine import Result, build_sql, run
from .render import FORMATS, render

__all__ = [
    "Definition",
    "FORMATS",
    "ReportError",
    "Result",
    "UnknownReport",
    "build_sql",
    "load",
    "load_all",
    "names",
    "render",
    "run",
]
