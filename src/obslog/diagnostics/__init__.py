"""AI-native diagnostics (PRODUCT.md §13, DIAG-001..008).

Public, domain-agnostic diagnostic building blocks. The SDK never calls an LLM
(PRIN-008); it produces the deterministic evidence an external agent consumes.

- ``CodeRegistry`` / ``ErrorCode`` — application-owned stable error codes (the SDK
  defines none itself).
- ``CheckCodes`` — a processor that validates/annotates records against a registry.
- ``hint`` — build a diagnostic-hint mapping carried verbatim on ``Record.hint``.
- ``build_bundle`` / ``bundle_to_json`` / ``BundleSink`` — the diagnostic-bundle
  exporter (a correlated, deterministically-ordered execution subtree).
"""

from __future__ import annotations

from obslog.diagnostics.bundle import (
    BUNDLE_SCHEMA_VERSION,
    BundleSink,
    build_bundle,
    bundle_to_json,
)
from obslog.diagnostics.codes import CodeRegistry, ErrorCode, UnknownErrorCode
from obslog.diagnostics.hints import hint
from obslog.diagnostics.validate import CheckCodes

__all__ = [
    "BUNDLE_SCHEMA_VERSION",
    "BundleSink",
    "CheckCodes",
    "CodeRegistry",
    "ErrorCode",
    "UnknownErrorCode",
    "build_bundle",
    "bundle_to_json",
    "hint",
]
