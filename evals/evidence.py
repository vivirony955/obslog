"""The evidence benchmark: is the root cause *in* the evidence, and at what size?

An agent (or an engineer) cannot find a cause that is not in what it is given, and
cannot read what does not fit in its context. So before asking how well an agent
reasons, this measures the two things that bound it, for three kinds of evidence a team
might hand over after a failure:

- **INFO logs**  — what a typical production service ships;
- **DEBUG logs** — everything, as if DEBUG were always on;
- **incident**   — the obslog incident document for the failed execution.

It also checks whether the incident's ``baseline`` section — what differs from the
requests that succeeded — names the field that reveals the cause, so a reader is pointed
at it instead of having to find it.

Eight faults are injected into a simulated checkout service, one per run. Each fault
shows only as an unusual *value* in a DEBUG record emitted well before anything fails;
the exception itself is deliberately generic. That is the common hard case: the error
says what broke, an earlier record says why.

It is deterministic (a frozen clock and sequential ids), needs no network and no model,
and is not part of the SDK: nothing in ``src/obslog`` calls a model (PRIN-008).

Run it::

    python evals/evidence.py              # the table
    python evals/evidence.py --json       # the same, machine-readable
    python evals/evidence.py --agent CMD  # also ask your own agent; see evals/README.md
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shlex
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import obslog
from obslog.core.record import Record
from obslog.diagnostics import FlightRecorder, Incident
from obslog.testing import FrozenClock, MemorySink, SequentialIds

REQUESTS = 40  # per run; one of them fails
FAILING = 23
MAP_VERSION = 42

#: What a healthy request looks like. A scenario changes exactly one of these.
NORMAL: dict[str, object] = {
    "token_expires_in_s": 3600,
    "new_tax_engine": False,
    "map_version": MAP_VERSION,
    "pool_waited_ms": 2,
    "currency": "EUR",
    "inventory_items": 3,
    "cache_age_s": 120,
    "gateway_status": 200,
    "backoff_ms": 200,
}


@dataclass(frozen=True)
class Scenario:
    """One injected fault, and the record that gives it away."""

    name: str
    fault: str
    change: tuple[tuple[str, object], ...]
    cause_event: str
    cause_field: str
    cause_value: object
    #: Crude scoring for ``--agent``: an answer naming all of these found the cause.
    keywords: tuple[str, ...] = field(default=())

    def is_cause(self, record: Record) -> bool:
        metadata = record.metadata or {}
        return (
            record.event == self.cause_event and metadata.get(self.cause_field) == self.cause_value
        )


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "expired-token",
        "the caller's token expired 12 seconds ago (clock skew)",
        (("token_expires_in_s", -12),),
        "auth.token_checked",
        "expires_in_s",
        -12,
        ("token", "expir"),
    ),
    Scenario(
        "feature-flag",
        "an unfinished tax engine was switched on for one tenant",
        (("new_tax_engine", True),),
        "flags.resolved",
        "new_tax_engine",
        True,
        ("new_tax_engine",),
    ),
    Scenario(
        "stale-shard-map",
        "the router used an out-of-date shard map",
        (("map_version", MAP_VERSION - 1),),
        "router.shard_selected",
        "map_version",
        MAP_VERSION - 1,
        ("map", "version"),
    ),
    Scenario(
        "pool-exhausted",
        "the database connection pool had no free connection",
        (("pool_waited_ms", 5000),),
        "db.pool.acquire",
        "waited_ms",
        5000,
        ("pool",),
    ),
    Scenario(
        "unsupported-currency",
        "the order arrived in a currency with no exchange rate",
        (("currency", "XBT"),),
        "payload.parsed",
        "currency",
        "XBT",
        ("currency", "XBT"),
    ),
    Scenario(
        "empty-inventory-reply",
        "the inventory service answered with an empty list",
        (("inventory_items", 0),),
        "inventory.fetched",
        "items",
        0,
        ("inventory",),
    ),
    Scenario(
        "stale-cache",
        "a price was served from a cache entry 26 hours old",
        (("cache_age_s", 93600),),
        "cache.hit",
        "age_s",
        93600,
        ("cache",),
    ),
    Scenario(
        "retry-without-backoff",
        "three immediate retries hit a gateway that needed a moment",
        (("gateway_status", 503), ("backoff_ms", 0)),
        "gateway.attempt",
        "backoff_ms",
        0,
        ("backoff",),
    ),
)


# -- the simulated service -------------------------------------------------


def _handle(log: obslog.Logger, clock: FrozenClock, number: int, world: dict[str, Any]) -> None:
    """One checkout request. Faults surface late and say nothing about their cause."""

    def tick() -> None:
        clock.advance(seconds=0.002, monotonic_ns=2_000_000)

    with log.operation("handle_request", request=number, tenant=f"tenant-{number % 7}"):
        log.info("request.received", path="/checkout", items=3)
        with log.operation("authenticate"):
            tick()
            log.debug("auth.token_checked", expires_in_s=world["token_expires_in_s"], issuer="idp")
            if world["token_expires_in_s"] <= 0:
                raise PermissionError("request rejected")
        with log.operation("load_cart"):
            tick()
            log.debug("flags.resolved", new_tax_engine=world["new_tax_engine"], dark_mode=True)
            log.debug("router.shard_selected", shard=number % 8, map_version=world["map_version"])
            if world["map_version"] != MAP_VERSION:
                raise LookupError("cart not found")
            log.debug("db.pool.acquire", in_use=4, size=20, waited_ms=world["pool_waited_ms"])
            if world["pool_waited_ms"] >= 5000:
                raise TimeoutError("timed out")
            log.debug("payload.parsed", currency=world["currency"], lines=3)
            log.debug("inventory.fetched", items=world["inventory_items"], expected=3)
        with log.operation("price"):
            tick()
            log.debug("cache.hit", key="price:sku-1", age_s=world["cache_age_s"])
            if world["new_tax_engine"]:
                raise KeyError("rate")
            if world["currency"] != "EUR" or world["inventory_items"] == 0:
                raise ValueError("cannot price order")
            total = -1 if world["cache_age_s"] > 86400 else 5997
            log.debug("price.computed", total_cents=total)
            if total < 0:
                raise ValueError("invalid order total")
        with log.operation("charge"):
            for attempt in (1, 2, 3):
                tick()
                log.debug(
                    "gateway.attempt",
                    attempt=attempt,
                    status=world["gateway_status"],
                    backoff_ms=world["backoff_ms"],
                )
                if world["gateway_status"] == 200:
                    break
            else:
                raise TimeoutError("gateway unavailable")
        log.info("request.completed", status=200)


def simulate(log: obslog.Logger, clock: FrozenClock, scenario: Scenario) -> None:
    """Run ``REQUESTS`` requests; request number ``FAILING`` carries the fault."""
    for number in range(REQUESTS):
        world = dict(NORMAL)
        if number == FAILING:
            world.update(scenario.change)
        # A failure becomes a 500 in the framework; the scopes have already recorded it.
        with contextlib.suppress(Exception):
            _handle(log, clock, number, world)
        clock.advance(seconds=0.05, monotonic_ns=50_000_000)


# -- measuring the evidence ------------------------------------------------


def _measure(
    scenario: Scenario, text: str, records: Sequence[Record], tree: str | None
) -> dict[str, Any]:
    size = len(text.encode("utf-8"))
    in_tree = sum((r.root_execution or r.execution_id) == tree for r in records)
    return {
        "cause_present": any(scenario.is_cause(record) for record in records),
        "records": len(records),
        "bytes": size,
        "tokens_estimate": size // 4,  # a rule of thumb, not a tokenizer
        "signal": round(in_tree / len(records), 3) if records else 0.0,
        "text": text,
    }


def collect(scenario: Scenario) -> dict[str, dict[str, Any]]:
    """Run one scenario and return each kind of evidence with its measurements."""
    everything = MemorySink()
    deliveries: list[Incident] = []
    recorder = FlightRecorder(
        on_incident=deliveries.append, id_generator=SequentialIds(prefix="incident-")
    )
    clock = FrozenClock()
    provider = obslog.Telemetry(
        level="DEBUG",
        sinks=[everything, recorder],
        clock=clock,
        id_generator=SequentialIds(),
        resource={"service.name": "checkout", "host.name": "web-1", "process.pid": 4242},
    )
    simulate(provider.get_logger("checkout"), clock, scenario)
    recorder.flush()

    [incident] = [delivery for delivery in deliveries if delivery.final]
    render = obslog.formats.json().format
    stored = list(everything.records)
    info = [record for record in stored if record.severity_number >= obslog.Level.INFO]

    def lines(records: Sequence[Record]) -> str:
        return "\n".join(render(record) for record in records) + "\n"

    document = incident.to_dict()
    measured = _measure(scenario, incident.to_json(), incident.records, incident.root)
    changed = document.get("baseline", {}).get("changed", [])  # type: ignore[attr-defined]
    measured["cause_flagged"] = any(
        (entry["event"], entry["field"]) == (scenario.cause_event, scenario.cause_field)
        for entry in changed
    )
    measured["flagged"] = len(changed)
    return {
        "INFO logs": _measure(scenario, lines(info), info, incident.root),
        "DEBUG logs": _measure(scenario, lines(stored), stored, incident.root),
        "incident": measured,
    }


# -- optionally, ask an agent ----------------------------------------------

PROMPT = """A request to a checkout service failed. The evidence below is everything you \
have. State the root cause - the specific condition that made this request fail - in one \
or two sentences.

<evidence kind="{kind}">
{evidence}
</evidence>
"""


def ask(command: str, kind: str, evidence: str, timeout: float = 300.0) -> str:
    """Send the prompt to ``command`` on standard input and return what it prints."""
    run = subprocess.run(
        shlex.split(command),
        input=PROMPT.format(kind=kind, evidence=evidence),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return run.stdout


def found(scenario: Scenario, answer: str) -> bool:
    lowered = answer.lower()
    return all(keyword.lower() in lowered for keyword in scenario.keywords)


# -- reporting -------------------------------------------------------------

KINDS = ("INFO logs", "DEBUG logs", "incident")


def run(agent: str | None = None) -> dict[str, Any]:
    rows = []
    for scenario in SCENARIOS:
        evidence = collect(scenario)
        row: dict[str, Any] = {"scenario": scenario.name, "fault": scenario.fault}
        for kind in KINDS:
            measured = dict(evidence[kind])
            text = measured.pop("text")
            if agent is not None:
                measured["agent_found_cause"] = found(scenario, ask(agent, kind, text))
            row[kind] = measured
        rows.append(row)

    totals: dict[str, Any] = {}
    for kind in KINDS:
        cells = [row[kind] for row in rows]
        totals[kind] = {
            "cause_present": sum(cell["cause_present"] for cell in cells),
            "bytes_mean": round(sum(cell["bytes"] for cell in cells) / len(cells)),
            "tokens_estimate_mean": round(
                sum(cell["tokens_estimate"] for cell in cells) / len(cells)
            ),
            "signal_mean": round(sum(cell["signal"] for cell in cells) / len(cells), 3),
        }
        if agent is not None:
            totals[kind]["agent_found_cause"] = sum(cell["agent_found_cause"] for cell in cells)
    incidents = [row["incident"] for row in rows]
    totals["incident"]["cause_flagged"] = sum(cell["cause_flagged"] for cell in incidents)
    totals["incident"]["flagged_mean"] = round(
        sum(cell["flagged"] for cell in incidents) / len(incidents), 2
    )
    return {"scenarios": len(rows), "requests_per_run": REQUESTS, "rows": rows, "totals": totals}


def render_table(report: dict[str, Any]) -> str:
    out = [
        f"{report['scenarios']} injected faults; each run is {report['requests_per_run']} "
        "requests, one of which fails.",
        "",
        f"{'scenario':24s}" + "".join(f"{kind:>24s}" for kind in KINDS),
        f"{'':24s}" + "".join(f"{'cause?   ~tokens':>24s}" for _ in KINDS),
    ]
    for row in report["rows"]:
        cells = "".join(
            f"{('yes' if row[kind]['cause_present'] else 'NO'):>12s}"
            f"{row[kind]['tokens_estimate']:>12,d}"
            for kind in KINDS
        )
        out.append(f"{row['scenario']:24s}{cells}")
    totals = report["totals"]
    out.append("")
    count = report["scenarios"]
    out.append(
        f"{'cause in the evidence':24s}"
        + "".join(f"{totals[kind]['cause_present']:>21d}/{count} " for kind in KINDS)
    )
    out.append(
        f"{'mean size (~tokens)':24s}"
        + "".join(f"{totals[kind]['tokens_estimate_mean']:>24,d}" for kind in KINDS)
    )
    out.append(
        f"{'records about the failure':24s}"
        + "".join(f"{totals[kind]['signal_mean']:>24.0%}" for kind in KINDS)
    )
    flagged = totals["incident"]
    out.append(
        f"{'cause flagged by baseline':24s}{'-':>24s}{'-':>24s}"
        f"{flagged['cause_flagged']:>21d}/{count} "
    )
    out.append(f"{'fields flagged (mean)':24s}{'-':>24s}{'-':>24s}{flagged['flagged_mean']:>24.1f}")
    if "agent_found_cause" in totals["incident"]:
        out.append(
            f"{'agent named the cause':24s}"
            + "".join(f"{totals[kind]['agent_found_cause']:>21d}/{count} " for kind in KINDS)
        )
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--agent",
        metavar="CMD",
        help="a command that reads a prompt on stdin and prints its answer",
    )
    args = parser.parse_args(argv)
    report = run(args.agent)
    print(json.dumps(report, indent=2) if args.json else render_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
