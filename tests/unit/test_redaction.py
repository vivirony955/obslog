"""Redaction inside text and by pattern, and tree-consistent sampling.

PRODUCT.md NFR-SEC-001, NFR-SEC-002, NFR-SEC-007, FR-007. Masking by key in
``metadata``/``hint`` is covered in ``test_processors.py``; this file covers how a
secret usually escapes — inside a string — and what sampling does to execution trees.
"""

from __future__ import annotations

from collections import Counter

import pytest

import obslog
from obslog.core.record import Record
from obslog.processors import SECRET_PATTERNS, Redact, Sample
from obslog.testing import MemorySink

SECRET = "sk-live-abc123"


def _record(**call: object) -> Record:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m").info("evt", **call)
    return sink.records[0]


def _failure(**call: object) -> Record:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m")
    try:
        raise ValueError(f"auth failed for token={SECRET} (user=alice)")
    except ValueError as exc:
        log.error("auth.failed", error=exc, **call)
    return sink.records[0]


# -- secrets inside text ---------------------------------------------------


def test_redact_masks_secrets_inside_exception_text() -> None:
    record = _failure(message=f"rejected token: {SECRET}", url=f"https://api/x?token={SECRET}&n=1")
    assert obslog.formats.json().format(record).count(SECRET) >= 4  # message, stack x2, url ...

    out = Redact(["token"]).process(record)

    assert SECRET not in obslog.formats.json().format(out)
    assert out.error is not None
    assert out.error["message"] == "auth failed for token=*** (user=alice)"
    assert "token=***" in str(out.error["stack"])
    assert out.error["type"] == "ValueError"  # nothing else about the error changed
    assert out.message == "rejected token: ***"
    assert out.metadata == {"url": "https://api/x?token=***&n=1"}
    assert record.error is not None and SECRET in str(record.error["message"])  # original intact


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("token=abc123", "token=***"),
        ("TOKEN = abc123; next", "TOKEN = ***; next"),
        ('{"password": "hunter2", "user": "a"}', '{"password": "***", "user": "a"}'),
        ("{'password': 'two words'}", "{'password': '***'}"),
        ("password: hunter2", "password: ***"),
        ("https://x/y?token=abc&user=1", "https://x/y?token=***&user=1"),
        ("Authorization: Bearer abc.def.ghi", "Authorization: ***"),
        ("access_token=abc", "access_token=abc"),  # keys match exactly, as they do in a dict
        ("password=", "password="),  # nothing to mask
        ("no secrets here", "no secrets here"),
    ],
)
def test_redact_key_value_forms_in_text(text: str, expected: str) -> None:
    redact = Redact(["password", "token", "authorization"])
    assert redact.process(_record(message=text)).message == expected


def test_redact_patterns_and_the_builtin_secret_shapes() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlX2hlcmU"
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow==\n-----END RSA PRIVATE KEY-----"
    record = _record(
        note=f"sent {jwt} upstream",
        header="Bearer abcdefgh12345678",
        url="postgres://admin:s3cret@db:5432/app",
        key=pem,
        card="paid with 4111 1111 1111 1111 today",
        nested={"deep": [f"jwt {jwt}"]},
    )
    card_number = r"\b\d(?:[ -]?\d){12,18}\b"  # an application's own pattern

    out = Redact(patterns=[*SECRET_PATTERNS, card_number]).process(record)

    assert out.metadata == {
        "note": "sent *** upstream",
        "header": "***",
        "url": "postgres://***@db:5432/app",
        "key": "***",
        "card": "paid with *** today",
        "nested": {"deep": ["jwt ***"]},
    }


def test_redact_returns_the_same_record_when_nothing_matches() -> None:
    record = _record(user="alice", nested={"a": [1, "two", ("three",)]}, message="hello")
    assert Redact(["password"], patterns=SECRET_PATTERNS).process(record) is record
    assert Redact().process(record) is record  # nothing configured, nothing to do


def test_redact_text_scanning_can_be_turned_off() -> None:
    out = Redact(["token"], scan_text=False).process(_failure(token="by-key"))

    assert out.metadata == {"token": "***"}  # masking by key is unaffected
    assert out.error is not None and SECRET in str(out.error["message"])


def test_redact_mask_is_never_read_as_a_template() -> None:
    redact = Redact(["token"], patterns=[r"s3cr3t"], mask=r"\1<x>")
    out = redact.process(_record(note="a s3cr3t b", message="token=abc"))

    assert out.metadata == {"note": r"a \1<x> b"}
    assert out.message == r"token=\1<x>"


def test_redact_masks_tags_and_keeps_case_sensitivity_optional() -> None:
    out = Redact(["token"]).process(_record(tags=["token=abc", "ok"]))
    assert out.tags == ("token=***", "ok")

    sensitive = Redact(["Token"], case_sensitive=True)
    assert sensitive.process(_record(message="token=a Token=b")).message == "token=a Token=***"


# -- sampling keeps execution trees whole ----------------------------------


def _traffic(processors: list[object], trees: int = 200) -> list[Record]:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], processors=processors)  # type: ignore[arg-type]
    log = provider.get_logger("t")
    for n in range(trees):
        with obslog.context(execution_id=f"req-{n}"):
            log.info("start")
            with log.operation("step"):
                log.info("inside")
            log.info("end")
    return sink.records


def test_sample_keeps_or_drops_an_execution_tree_whole() -> None:
    records = _traffic([Sample(0.5)])

    per_tree = Counter(record.root_execution or record.execution_id for record in records)
    assert set(per_tree.values()) == {4}  # start, inside, the step's completion, end
    assert 60 < len(per_tree) < 140  # about half of the 200 trees


def test_sample_verdict_is_the_same_everywhere() -> None:
    # No shared state and no randomness for a scoped record: two samplers (two
    # services, two runs) agree on which executions to keep.
    def kept() -> set[str | None]:
        records = _traffic([Sample(0.3)])
        return {record.root_execution or record.execution_id for record in records}

    assert kept() == kept()


def test_sample_still_keeps_errors_of_a_dropped_tree() -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink], processors=[Sample(0.0)]).get_logger("t")
    with obslog.context(execution_id="req"):
        log.info("dropped")
        log.error("kept")

    assert [record.event for record in sink.records] == ["kept"]


def test_redact_patterns_are_text_scanning_too() -> None:
    redact = Redact(["token"], patterns=[r"s3cr3t"], scan_text=False)
    out = redact.process(_record(note="a s3cr3t b", token="by-key"))
    assert out.metadata == {"note": "a s3cr3t b", "token": "***"}
