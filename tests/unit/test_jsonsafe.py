"""Safe JSON encoding tests (PRODUCT.md SCHEMA-005, DIAG-004, NFR-SEC-004).

Evidence must serialize deterministically, must always be strictly valid JSON, and a
record must never be lost because of what it contains.
"""

from __future__ import annotations

import io
import json
import math

import obslog
from obslog.core import jsonsafe
from obslog.diagnostics import bundle_to_json
from obslog.sinks import Stream


def _strict(text: str) -> object:
    """Parse ``text`` the way a strict consumer would: bare NaN/Infinity are errors."""

    def reject(token: str) -> object:
        raise ValueError(f"not JSON: {token}")

    return json.loads(text, parse_constant=reject)


def test_non_finite_floats_become_strings() -> None:
    text = jsonsafe.dumps({"nan": float("nan"), "up": math.inf, "down": -math.inf, "ok": 1.5})
    assert _strict(text) == {"nan": "NaN", "up": "Infinity", "down": "-Infinity", "ok": 1.5}


def test_unencodable_values_fall_back_without_a_memory_address() -> None:
    class Widget:
        pass

    text = jsonsafe.dumps({"w": Widget()})
    assert "Widget object" in text
    assert "0x" not in text
    assert jsonsafe.dumps({"w": Widget()}) == text  # another instance, the same output


def test_a_value_whose_repr_raises_is_still_encoded() -> None:
    class Hostile:
        def __repr__(self) -> str:
            raise RuntimeError("no repr for you")

    assert jsonsafe.dumps([Hostile()]) == '["<unrepresentable Hostile>"]'


def test_sets_serialize_in_a_deterministic_order() -> None:
    assert jsonsafe.dumps({"s": {"b", "a", "c"}}) == '{"s": ["a", "b", "c"]}'
    assert jsonsafe.dumps(frozenset({2, "a", 1})) == '[1, 2, "a"]'


def test_mixed_type_keys_are_encoded_instead_of_raising() -> None:
    table = {2: "a", "b": 2, None: 3, True: 4, 1.5: 5, (1, 2): 6}
    assert _strict(jsonsafe.dumps({"t": table})) == {
        "t": {"2": "a", "b": 2, "null": 3, "true": 4, "1.5": 5, "(1, 2)": 6}
    }


def test_circular_references_are_marked_not_fatal() -> None:
    cycle: dict[str, object] = {}
    cycle["self"] = cycle
    assert _strict(jsonsafe.dumps({"state": cycle})) == {"state": {"self": "<cycle>"}}

    loop: list[object] = []
    loop.append(loop)
    assert _strict(jsonsafe.dumps(loop)) == ["<cycle>"]


def test_shared_references_are_not_mistaken_for_cycles() -> None:
    shared = {"x": 1}
    value = {"a": shared, "b": shared, "forces_the_slow_pass": float("nan")}
    assert _strict(jsonsafe.dumps(value)) == {
        "a": {"x": 1},
        "b": {"x": 1},
        "forces_the_slow_pass": "NaN",
    }


def test_unencodable_values_survive_the_sanitizing_pass_too() -> None:
    class Widget:
        pass

    text = jsonsafe.dumps({"w": Widget(), "forces_the_slow_pass": float("nan")})
    parsed = _strict(text)
    assert "Widget object" in parsed["w"]  # type: ignore[index]
    assert "0x" not in text


def test_nesting_beyond_the_cap_is_marked_in_the_sanitizing_pass() -> None:
    deep: list[object] = [float("nan")]  # the NaN forces the sanitizing pass
    for _ in range(100):
        deep = [deep]
    text = jsonsafe.dumps(deep)
    assert "<max depth exceeded>" in text
    assert _strict(text) is not None


def test_ordinary_content_is_encoded_exactly_as_json_does() -> None:
    value = {"b": [1, 2.5, "x", None, True], "a": {"nested": "é"}}
    assert jsonsafe.dumps(value) == json.dumps(value, sort_keys=True, ensure_ascii=False)
    assert jsonsafe.dumps(value, indent=2) == json.dumps(
        value, sort_keys=True, ensure_ascii=False, indent=2
    )
    assert jsonsafe.dumps(value, ensure_ascii=True, separators=(",", ":")) == json.dumps(
        value, sort_keys=True, separators=(",", ":")
    )


def test_json_formatter_never_loses_a_record_to_its_content() -> None:
    cycle: dict[str, object] = {}
    cycle["self"] = cycle
    buffer = io.StringIO()
    sink = Stream(stream=buffer, format=obslog.formats.json())
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("app")

    log.info("e", ratio=float("nan"), table={1: "a", "b": 2}, state=cycle, members={"b", "a"})

    [line] = buffer.getvalue().splitlines()  # one record in, one valid line out
    metadata = _strict(line)["metadata"]  # type: ignore[index]
    assert metadata == {
        "ratio": "NaN",
        "table": {"1": "a", "b": 2},
        "state": {"self": "<cycle>"},
        "members": ["a", "b"],
    }


def test_bundle_json_keeps_its_format_and_is_strict() -> None:
    assert bundle_to_json({"b": 1, "a": [1, 2]}) == '{"a": [1, 2], "b": 1}'
    assert bundle_to_json({"a": {"b": 1}}, indent=2) == '{\n  "a": {\n    "b": 1\n  }\n}'
    assert _strict(bundle_to_json({"ratio": float("inf")})) == {"ratio": "Infinity"}
