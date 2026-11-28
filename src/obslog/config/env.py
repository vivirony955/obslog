"""Environment-variable configuration (PRODUCT.md §12, CFG-005).

Reads ``OBSLOG_*`` variables into a partial config mapping that overlays the file and
defaults (see :mod:`obslog.config.loaders` for precedence). Only present variables
contribute, so env config is purely additive.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def env_mapping(environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Return a partial config mapping derived from ``OBSLOG_*`` variables."""
    env = os.environ if environ is None else environ
    out: dict[str, object] = {}

    if "OBSLOG_LEVEL" in env:
        out["level"] = env["OBSLOG_LEVEL"]
    if "OBSLOG_FORMAT" in env:
        out["format"] = env["OBSLOG_FORMAT"]
    if "OBSLOG_SINK" in env:
        out["sink"] = env["OBSLOG_SINK"]
    if "OBSLOG_REDACT" in env:
        out["redact"] = tuple(k.strip() for k in env["OBSLOG_REDACT"].split(",") if k.strip())
    if "OBSLOG_SAMPLE_RATE" in env:
        raw = env["OBSLOG_SAMPLE_RATE"]
        try:
            out["sample_rate"] = float(raw)
        except ValueError:
            raise ValueError(f"OBSLOG_SAMPLE_RATE must be a number, got {raw!r}") from None

    # Flight recorder (CFG-009): retain below ``level``, write an incident per failure.
    if "OBSLOG_CAPTURE_LEVEL" in env:
        out["capture_level"] = env["OBSLOG_CAPTURE_LEVEL"]
    if "OBSLOG_INCIDENT_DIR" in env:
        out["incident_dir"] = env["OBSLOG_INCIDENT_DIR"]

    # Plain pass-throughs (CFG-010); values are validated by ``Config.from_mapping``.
    for variable, key in (
        ("OBSLOG_PATH", "path"),
        ("OBSLOG_MAX_BYTES", "max_bytes"),
        ("OBSLOG_BACKUPS", "backups"),
        ("OBSLOG_REDACT_SECRETS", "redact_secrets"),
        ("OBSLOG_CAPTURE_CALLER", "capture_caller"),
        ("OBSLOG_INCIDENT_DELIVERY", "incident_delivery"),
        ("OBSLOG_INCIDENT_KEY", "incident_key"),
        ("OBSLOG_CRASH_RING", "crash_ring"),
        ("OBSLOG_CRASH_RING_BYTES", "crash_ring_bytes"),
    ):
        if variable in env:
            out[key] = env[variable]

    resource: dict[str, object] = {}
    if "OBSLOG_SERVICE_NAME" in env:
        resource["service.name"] = env["OBSLOG_SERVICE_NAME"]
    if "OBSLOG_ENV" in env:
        resource["deployment.environment"] = env["OBSLOG_ENV"]
    if resource:
        out["resource"] = resource

    return out
