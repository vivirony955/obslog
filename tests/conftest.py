"""Shared test fixtures.

Resets the explicit default provider around every test so global state never leaks
between tests (PRIN-007) and each test starts from the zero-config default.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

import obslog.core.provider as _provider


@pytest.fixture(autouse=True)
def _reset_default_provider() -> Iterator[None]:
    _provider._default = None
    yield
    _provider._default = None
