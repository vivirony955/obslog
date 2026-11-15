"""Redaction processor (PRODUCT.md NFR-SEC-001, NFR-SEC-002, NFR-SEC-007).

Masks secrets before a record reaches any formatter, exporter, or flight recorder:

- **By key.** A value stored under a denylisted key is masked, recursively, in the
  application-owned namespaces (``metadata`` and ``hint``).
- **In text.** The same keys are masked where they appear *inside a string* as
  ``key=value`` or ``"key": "value"`` — which is how a secret usually escapes: in an
  exception message, a traceback, a logged URL or a dumped payload. This covers
  ``message``, ``error.message``, ``error.stack``, ``tags`` and every string value in
  ``metadata`` and ``hint``.
- **By pattern.** Any regular expression you supply is masked wherever it matches in
  that same text. :data:`SECRET_PATTERNS` is a ready-made set for credential shapes
  that are recognizable on sight.

Redaction is best effort by nature: it removes what it can recognize. Keep secrets out
of log calls in the first place, and treat this as the safety net. Because the
processor runs inside a :class:`~obslog.sinks.pipeline.Pipeline` before any sink,
whatever it masks never reaches an external system.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from obslog.core.record import Record

#: Credential shapes recognizable without knowing the application: an HTTP
#: ``Authorization`` value, a JSON Web Token, a PEM private key, and the user-info part
#: of a URL (``scheme://user:password@host``). Pass to ``Redact(patterns=...)``.
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
)

# ``key = value`` inside text. The value is a quoted string, or a bare token — which
# may carry an HTTP auth scheme in front ("Authorization: Bearer abc").
_KEY_VALUE = (
    r"""(?P<lead>(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])["']?\s*[:=]\s*)"""
    r"""(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'"""
    r"""|(?P<bare>(?:(?:Bearer|Basic|Digest|Token|Negotiate)\s+)?[^\s,;&"'()\[\]{}<>]+))"""
)


class Redact:
    """Mask secrets by key, inside text, and by pattern.

    Args:
        keys: Denylisted key names. Matched exactly (``token`` does not match
            ``access_token``), case-insensitively unless ``case_sensitive``.
        patterns: Regular expressions (strings or compiled) masked wherever they match
            in text, e.g. :data:`SECRET_PATTERNS`.
        mask: The replacement.
        case_sensitive: Match ``keys`` case-sensitively.
        scan_text: Also mask inside strings (see the module description). Turn off to
            mask by key only, as releases before 0.2 did.
    """

    def __init__(
        self,
        keys: Iterable[str] = (),
        *,
        patterns: Iterable[str | re.Pattern[str]] = (),
        mask: str = "***",
        case_sensitive: bool = False,
        scan_text: bool = True,
    ) -> None:
        self._case_sensitive = case_sensitive
        self._keys = {k if case_sensitive else k.lower() for k in keys}
        self._mask = mask
        self._patterns: tuple[re.Pattern[str], ...] = tuple(
            re.compile(pattern) if isinstance(pattern, str) else pattern for pattern in patterns
        )
        self._key_value: re.Pattern[str] | None = None
        if scan_text and self._keys:
            # Longest first, so a key that is a prefix of another does not shadow it.
            names = "|".join(re.escape(key) for key in sorted(self._keys, key=len, reverse=True))
            self._key_value = re.compile(_KEY_VALUE % names, 0 if case_sensitive else re.IGNORECASE)
        self._scan_text = scan_text and (self._key_value is not None or bool(self._patterns))

    def process(self, record: Record) -> Record:
        changes: dict[str, object] = {}
        if record.metadata is not None:
            metadata = self._scrub_mapping(record.metadata)
            if metadata is not record.metadata:
                changes["metadata"] = metadata
        if record.hint is not None:
            hint = self._scrub_mapping(record.hint)
            if hint is not record.hint:
                changes["hint"] = hint
        if self._scan_text:
            if record.message is not None:
                message = self._scrub_text(record.message)
                if message is not record.message:
                    changes["message"] = message
            if record.error is not None:
                error = self._scrub_error(record.error)
                if error is not record.error:
                    changes["error"] = error
            if record.tags is not None:
                tags = tuple(self._scrub_text(tag) for tag in record.tags)
                if tags != record.tags:
                    changes["tags"] = tags
        # Unchanged records are passed on as they are: most carry nothing to mask.
        return record._evolve(**changes) if changes else record

    def _matches(self, key: object) -> bool:
        norm = str(key) if self._case_sensitive else str(key).lower()
        return norm in self._keys

    def _scrub_mapping(self, mapping: Mapping[str, object]) -> Mapping[str, object]:
        """Return ``mapping`` itself when nothing in it needed masking."""
        out: dict[str, object] | None = None
        for key, value in mapping.items():
            scrubbed = self._mask if self._matches(key) else self._scrub(value)
            if scrubbed is not value:
                if out is None:
                    out = dict(mapping)
                out[key] = scrubbed
        return mapping if out is None else out

    def _scrub(self, value: object) -> object:
        if isinstance(value, str):
            return self._scrub_text(value) if self._scan_text else value
        if isinstance(value, Mapping):
            return self._scrub_mapping(value)
        if isinstance(value, (list, tuple)):
            scrubbed = [self._scrub(item) for item in value]
            if all(new is old for new, old in zip(scrubbed, value)):
                return value
            return tuple(scrubbed) if isinstance(value, tuple) else scrubbed
        return value

    def _scrub_error(self, error: Mapping[str, object]) -> Mapping[str, object]:
        out: dict[str, object] | None = None
        for key in ("message", "stack"):
            value = error.get(key)
            if isinstance(value, str):
                scrubbed = self._scrub_text(value)
                if scrubbed is not value:
                    if out is None:
                        out = dict(error)
                    out[key] = scrubbed
        return error if out is None else out

    def _scrub_text(self, text: str) -> str:
        """Return ``text`` itself when nothing in it needed masking."""
        original = text
        if self._key_value is not None:
            text, replaced = self._key_value.subn(self._mask_value, text)
        else:
            replaced = 0
        for pattern in self._patterns:
            text, count = pattern.subn(self._mask_all, text)
            replaced += count
        return text if replaced else original

    def _mask_all(self, match: re.Match[str]) -> str:
        return self._mask  # a function, so the mask is never read as a template

    def _mask_value(self, match: re.Match[str]) -> str:
        lead = match.group("lead")
        if match.group("dq") is not None:
            return f'{lead}"{self._mask}"'
        if match.group("sq") is not None:
            return f"{lead}'{self._mask}'"
        return f"{lead}{self._mask}"
