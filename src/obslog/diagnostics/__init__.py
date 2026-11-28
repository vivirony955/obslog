"""Diagnostics: evidence built for a consumer (PRODUCT.md §13, DIAG-001..015).

Public, domain-agnostic diagnostic building blocks. The SDK never calls an LLM
(PRIN-008); it produces the deterministic evidence an external agent consumes.

- ``CodeRegistry`` / ``ErrorCode`` — application-owned stable error codes (the SDK
  defines none itself).
- ``CheckCodes`` — a processor that validates/annotates records against a registry.
- ``hint`` — build a diagnostic-hint mapping carried verbatim on ``Record.hint``.
- ``build_bundle`` / ``bundle_to_json`` / ``BundleSink`` — the diagnostic-bundle
  exporter (a correlated, deterministically-ordered execution subtree).
- ``FlightRecorder`` — a sink that retains recent records in bounded memory and, when
  an execution fails, releases its detail downstream and raises an ``Incident``.
- ``Incident`` / ``IncidentDirectory`` — the compact, self-contained evidence document
  for one failure, and a handler that writes each one to a bounded directory.
- ``read_records`` / ``find_incidents`` / ``summarize`` — the same analysis on stored
  JSON lines, after the fact (also available as ``python -m obslog``).
- ``verify_incident`` — check an incident document's integrity seal.
- ``watch_incidents`` — collect the ids of the incidents a unit of work raised.
- ``CrashRing`` / ``read_ring`` — the last records of a process in a memory-mapped file
  that outlives a kill, and their recovery (``python -m obslog recover``).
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
from obslog.diagnostics.incident import INCIDENT_SCHEMA_VERSION, Incident
from obslog.diagnostics.integrity import verify_incident
from obslog.diagnostics.reader import find_incidents, read_records, summarize
from obslog.diagnostics.recorder import FlightRecorder, IncidentDirectory
from obslog.diagnostics.ring import CrashRing, read_ring
from obslog.diagnostics.validate import CheckCodes
from obslog.diagnostics.watch import watch_incidents

__all__ = [
    "BUNDLE_SCHEMA_VERSION",
    "INCIDENT_SCHEMA_VERSION",
    "BundleSink",
    "CheckCodes",
    "CodeRegistry",
    "CrashRing",
    "ErrorCode",
    "FlightRecorder",
    "Incident",
    "IncidentDirectory",
    "UnknownErrorCode",
    "build_bundle",
    "bundle_to_json",
    "find_incidents",
    "hint",
    "read_records",
    "read_ring",
    "summarize",
    "verify_incident",
    "watch_incidents",
]
