"""Integrity of incident documents (PRODUCT.md DIAG-020).

An incident is evidence that leaves the process: it is copied to a ticket, attached to a
postmortem, read by an agent, kept for an audit. Whoever relies on it later needs to know
it is the document the process wrote — not one truncated by a full disk, damaged in
transit, or edited by hand.

Every incident document therefore carries an ``integrity`` section with a digest of the
rest of the document:

- ``sha256`` — always. It detects damage and editing by anyone who does not bother to
  recompute it; it is not proof of origin.
- ``hmac-sha256`` — when the writer holds a key (``IncidentDirectory(key=...)``,
  ``OBSLOG_INCIDENT_KEY``). Without the key a digest cannot be forged, so a document
  that verifies came from a holder of the key, unchanged.

The digest covers the document's canonical form: the document without ``integrity``,
serialized as JSON with sorted keys, ``,`` and ``:`` as separators, non-ASCII characters
unescaped, UTF-8 — what :func:`obslog.core.jsonsafe.dumps` writes. Verify with
:func:`verify_incident` or ``python -m obslog verify``.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping

from obslog.core import jsonsafe

#: Outcomes of :func:`verify_incident`.
VERIFIED = "verified"  # an HMAC that matches the key given
INTACT = "intact"  # an unkeyed digest that matches
MISMATCH = "mismatch"  # the document is not the one that was sealed
NEEDS_KEY = "needs-key"  # sealed with a key, and none was given
UNSEALED = "unsealed"  # no integrity section (incident_version 1.0)


def _canonical(document: Mapping[str, object]) -> bytes:
    body = {name: value for name, value in document.items() if name != "integrity"}
    return jsonsafe.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def seal(
    document: dict[str, object], *, key: bytes | None = None, key_id: str | None = None
) -> dict[str, object]:
    """Add the ``integrity`` section to ``document`` and return it."""
    body = _canonical(document)
    integrity: dict[str, object]
    if key is None:
        integrity = {"algorithm": "sha256", "digest": hashlib.sha256(body).hexdigest()}
    else:
        integrity = {
            "algorithm": "hmac-sha256",
            "digest": hmac.new(key, body, hashlib.sha256).hexdigest(),
        }
        if key_id is not None:
            integrity["key_id"] = key_id
    document["integrity"] = integrity
    return document


def verify_incident(document: Mapping[str, object], *, key: bytes | None = None) -> str:
    """Check an incident document's ``integrity`` section (DIAG-020).

    Returns ``"verified"`` (an HMAC matching ``key``), ``"intact"`` (an unkeyed digest
    that matches), ``"mismatch"`` (the document was changed, or the key is wrong),
    ``"needs-key"`` (sealed with a key, and none was given) or ``"unsealed"`` (a
    document without the section). Only ``"verified"`` shows who wrote it.
    """
    integrity = document.get("integrity")
    if not isinstance(integrity, Mapping):
        return UNSEALED
    algorithm = integrity.get("algorithm")
    digest = integrity.get("digest")
    if not isinstance(digest, str):
        return MISMATCH
    body = _canonical(document)
    if algorithm == "sha256":
        expected = hashlib.sha256(body).hexdigest()
        return INTACT if hmac.compare_digest(expected, digest) else MISMATCH
    if algorithm == "hmac-sha256":
        if key is None:
            return NEEDS_KEY
        expected = hmac.new(key, body, hashlib.sha256).hexdigest()
        return VERIFIED if hmac.compare_digest(expected, digest) else MISMATCH
    return MISMATCH
