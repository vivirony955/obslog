"""The documented public surface matches what the package exports (PRODUCT.md API-017).

``docs/reference/stability.md`` is the list users rely on; the top-level ``__all__`` is
what the package actually offers. They must not drift apart.
"""

from __future__ import annotations

import re
from pathlib import Path

import obslog

STABILITY = Path(__file__).resolve().parents[2] / "docs" / "reference" / "stability.md"
SUBMODULES = {
    "diagnostics",
    "formats",
    "integrations",
    "plugins",
    "processors",
    "sinks",
    "testing",
}


def _documented(namespace: str) -> set[str]:
    for line in STABILITY.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"| `{namespace}` |"):
            return set(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", line.split("|")[2]))
    raise AssertionError(f"{namespace} is not in {STABILITY.name}")


def test_top_level_exports_are_exactly_the_documented_ones() -> None:
    exported = set(obslog.__all__) - SUBMODULES - {"__version__"}
    assert exported == _documented("obslog")
    for name in exported:
        assert getattr(obslog, name).__doc__, f"obslog.{name} has no docstring (DOC-006)"


def test_each_documented_submodule_exports_what_it_documents() -> None:
    for name in ("sinks", "processors", "diagnostics", "testing", "integrations"):
        module = getattr(obslog, name)
        documented = _documented(f"obslog.{name}")
        assert documented <= set(module.__all__), name
