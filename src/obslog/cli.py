"""Command line for stored records (PRODUCT.md FR-033).

``python -m obslog`` (or the ``obslog`` script) works on JSON lines an application has
already written — a file, a container's log, the rows of a log-store export::

    obslog summary app.jsonl                 # what is in this log, and what failed
    obslog incidents app.jsonl -o incidents  # one evidence document per failure
    obslog incident app.jsonl -e <id>        # the document for one execution
    obslog validate app.jsonl                # is every line a valid record
    obslog recover app.ring -o incidents     # evidence from a crash ring after a kill
    obslog verify incidents/*.json           # were these documents changed

With no file, or ``-``, records are read from standard input, so it composes with
``kubectl logs``, ``docker logs`` and friends. Standard library only; nothing here
interprets application data or calls a model.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from collections.abc import Iterator, Sequence
from typing import Callable, TextIO

import obslog
from obslog.api.levels import Level
from obslog.core import jsonsafe
from obslog.core.record import Record
from obslog.diagnostics.incident import Incident
from obslog.diagnostics.integrity import (
    MISMATCH,
    NEEDS_KEY,
    UNSEALED,
    VERIFIED,
    verify_incident,
)
from obslog.diagnostics.reader import find_incidents, parse_line, read_records, summarize
from obslog.diagnostics.recorder import FlightRecorder, IncidentDirectory
from obslog.diagnostics.ring import read_ring

#: Invalid lines listed by ``validate`` before it only counts them.
_MAX_REPORTED = 50


def _lines(files: Sequence[str]) -> Iterator[tuple[str, int, str]]:
    """Yield ``(source name, line number, line)`` for each file; ``-`` is stdin."""
    for name in files or ["-"]:
        if name == "-":
            for number, line in enumerate(sys.stdin, 1):
                yield "<stdin>", number, line
        else:
            with open(name, encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    yield name, number, line


def _records(files: Sequence[str], strict: bool) -> Iterator[Record]:
    return itertools.chain.from_iterable(
        read_records(sys.stdin if name == "-" else name, strict=strict) for name in files or ["-"]
    )


def _trigger(level: str, slower_than: float | None) -> Level | Callable[[Record], bool]:
    threshold = Level.parse(level)
    if slower_than is None:
        return threshold
    limit = int(slower_than * 1_000_000_000)

    def failed_or_slow(record: Record) -> bool:
        return record.severity_number >= threshold or (record.duration_ns or 0) > limit

    return failed_or_slow


def _describe(incident: Incident) -> str:
    trigger = incident.trigger
    codes = list(dict.fromkeys(r.error_code for r in incident.records if r.error_code))
    parts = [
        incident.incident_id,
        trigger.timestamp if trigger is not None else "-",
        incident.fingerprint,
        f"records={len(incident.records)}",
        f"root={incident.root}",
    ]
    if codes:
        parts.append(f"error_codes={','.join(codes)}")
    if incident.truncated:
        parts.append(f"truncated={incident.truncated}")
    return "  ".join(parts)


# -- commands --------------------------------------------------------------


def _report(incidents: list[Incident], args: argparse.Namespace, out: TextIO) -> int:
    if args.json:
        for incident in incidents:
            out.write(incident.to_json() + "\n")
        return 0
    if args.out is not None:
        # Never prune here: the directory may hold documents from earlier runs.
        write = IncidentDirectory(args.out, max_files=10**9, indent=args.indent)
        for incident in incidents:
            write(incident)
    for incident in incidents:
        out.write(_describe(incident) + "\n")
    where = f", written to {args.out}" if args.out is not None else ""
    out.write(f"{len(incidents)} incident(s){where}\n")
    return 0


def _cmd_incidents(args: argparse.Namespace, out: TextIO) -> int:
    incidents = find_incidents(
        _records(args.files, args.strict),
        trigger=_trigger(args.trigger, args.slower_than),
        linger=args.linger,
        max_incident_records=args.max_records,
    )
    return _report(incidents, args, out)


def _cmd_recover(args: argparse.Namespace, out: TextIO) -> int:
    counter = itertools.count(1)

    def ids() -> str:
        return f"recovered-{next(counter):06d}"

    incidents: list[Incident] = []
    for ring in args.rings:
        records = read_ring(ring)
        incidents.extend(
            find_incidents(
                records,
                trigger=_trigger(args.trigger, None),
                linger=args.linger,
                max_incident_records=args.max_records,
                id_generator=ids,
            )
        )
        # A process that was killed often logged no error first: what it was doing at
        # the end is the evidence (DIAG-018).
        recorder = FlightRecorder(
            max_records=10**9,
            max_records_per_tree=10**9,
            max_bytes=None,
            max_incident_records=args.max_records,
            id_generator=ids,
        )
        for record in records:
            recorder.emit(record)
        last = recorder.snapshot(reason="last-moments")
        if last is not None:
            incidents.append(last)
    return _report(incidents, args, out)


def _cmd_incident(args: argparse.Namespace, out: TextIO) -> int:
    recorder = FlightRecorder(
        max_records=10**9, max_records_per_tree=10**9, max_incident_records=args.max_records
    )
    for record in _records(args.files, args.strict):
        recorder.emit(record)
    incident = recorder.snapshot(args.execution, reason="requested")
    if incident is None:
        print(f"obslog: no records for execution {args.execution!r}", file=sys.stderr)
        return 1
    out.write(incident.to_json(indent=args.indent) + "\n")
    return 0


def _cmd_summary(args: argparse.Namespace, out: TextIO) -> int:
    summary = summarize(_records(args.files, args.strict), top=args.top)
    if args.json:
        out.write(jsonsafe.dumps(summary, indent=2) + "\n")
        return 0
    out.write(f"records   {summary['records']}\n")
    out.write(f"trees     {summary['trees']}\n")
    levels = "  ".join(f"{name}={count}" for name, count in summary["levels"].items())
    out.write(f"levels    {levels or '-'}\n")
    if summary["error_codes"]:
        codes = "  ".join(f"{code}={count}" for code, count in summary["error_codes"].items())
        out.write(f"codes     {codes}\n")
    out.write("top events\n")
    for event, count in summary["events"]:
        out.write(f"  {count:>8}  {event}\n")
    failed = summary["failed"]
    out.write(f"failed executions: {len(failed)}\n")
    for entry in failed:
        code = f"  error_code={entry['error_code']}" if entry["error_code"] else ""
        out.write(
            f"  {entry['timestamp']}  {entry['root']}  {entry['event']}{code}"
            f"  records={entry['records']}  errors={entry['errors']}\n"
        )
    return 0


def _cmd_validate(args: argparse.Namespace, out: TextIO) -> int:
    valid = invalid = 0
    for name, number, line in _lines(args.files):
        try:
            record = parse_line(line)
        except ValueError as exc:
            invalid += 1
            if invalid <= _MAX_REPORTED:
                out.write(f"{name}:{number}: {exc}\n")
            continue
        if record is not None:
            valid += 1
    if invalid > _MAX_REPORTED:
        out.write(f"... and {invalid - _MAX_REPORTED} more invalid line(s)\n")
    out.write(f"{valid} valid record(s), {invalid} invalid line(s)\n")
    return 1 if invalid else 0


def _cmd_verify(args: argparse.Namespace, out: TextIO) -> int:
    key: bytes | None = None
    if args.key_env is not None:
        secret = os.environ.get(args.key_env)
        if not secret:
            raise ValueError(f"environment variable {args.key_env} is not set")
        key = secret.encode("utf-8")
    failed = 0
    for name in args.documents:
        with open(name, encoding="utf-8") as handle:
            try:
                document = json.load(handle)
            except ValueError:
                document = None
        intact = isinstance(document, dict)
        outcome = verify_incident(document, key=key) if intact else MISMATCH
        bad = outcome == MISMATCH or (args.require_key and outcome != VERIFIED)
        bad = bad or (outcome in (UNSEALED, NEEDS_KEY) and args.strict)
        failed += bad
        out.write(f"{outcome:<10} {name}\n")
    return 1 if failed else 0


# -- argument parsing ------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="obslog",
        description="Work with stored obslog records (JSON lines).",
        epilog="With no FILE, or '-', records are read from standard input.",
    )
    parser.add_argument("--version", action="version", version=f"obslog {obslog.__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(
        name: str, summary: str, run: Callable[[argparse.Namespace, TextIO], int]
    ) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=summary, description=summary)
        command.add_argument("files", nargs="*", metavar="FILE", help="JSON-lines file(s)")
        command.add_argument(
            "--strict",
            action="store_true",
            help="fail on a line that is not a valid record instead of skipping it",
        )
        command.set_defaults(run=run)
        return command

    incidents = add(
        "incidents",
        "Find the executions that failed and build an incident document for each.",
        _cmd_incidents,
    )
    incidents.add_argument("-o", "--out", metavar="DIR", help="write one JSON file per incident")
    incidents.add_argument("--json", action="store_true", help="print the documents, one per line")
    incidents.add_argument(
        "--trigger", default="ERROR", metavar="LEVEL", help="level that marks a failure (ERROR)"
    )
    incidents.add_argument(
        "--slower-than",
        type=float,
        metavar="SECONDS",
        help="also treat an operation slower than this as a failure",
    )
    incidents.add_argument(
        "--linger",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="how long after a failure records still belong to its incident (10)",
    )

    incident = add("incident", "Build the incident document for one execution.", _cmd_incident)
    incident.add_argument(
        "-e", "--execution", required=True, metavar="ID", help="an execution id in the tree"
    )

    for command in (incidents, incident):
        command.add_argument(
            "--max-records",
            type=int,
            default=500,
            metavar="N",
            help="most records in one document (500)",
        )
        command.add_argument("--indent", type=int, metavar="N", help="pretty-print with N spaces")

    summary = add("summary", "Count what a log contains and list what failed.", _cmd_summary)
    summary.add_argument("--json", action="store_true", help="print the summary as JSON")
    summary.add_argument("--top", type=int, default=10, metavar="N", help="events to list (10)")

    add("validate", "Check that every line is a valid record; exit 1 if not.", _cmd_validate)

    recover = commands.add_parser(
        "recover",
        help="Build incidents from crash rings, including the last moments of each.",
        description="Recover the records in crash rings (CrashRing) and build an incident "
        "for each failure they hold, plus one for the most recent records of each ring.",
    )
    recover.add_argument("rings", nargs="+", metavar="RING", help="crash ring file(s)")
    recover.add_argument("-o", "--out", metavar="DIR", help="write one JSON file per incident")
    recover.add_argument("--json", action="store_true", help="print the documents, one per line")
    recover.add_argument(
        "--trigger", default="ERROR", metavar="LEVEL", help="level that marks a failure (ERROR)"
    )
    recover.add_argument(
        "--linger", type=float, default=10.0, metavar="SECONDS", help=argparse.SUPPRESS
    )
    recover.add_argument(
        "--max-records", type=int, default=500, metavar="N", help="most records in one document"
    )
    recover.add_argument("--indent", type=int, metavar="N", help="pretty-print with N spaces")
    recover.set_defaults(run=_cmd_recover)

    verify = commands.add_parser(
        "verify",
        help="Check the integrity seal of incident documents; exit 1 if one fails.",
        description="Check each incident document's integrity section: verified (HMAC, "
        "with --key-env), intact (digest), mismatch, needs-key or unsealed.",
    )
    verify.add_argument("documents", nargs="+", metavar="DOCUMENT", help="incident file(s)")
    verify.add_argument(
        "--key-env",
        metavar="VAR",
        help="environment variable holding the key the documents were sealed with",
    )
    verify.add_argument(
        "--require-key",
        action="store_true",
        help="fail unless every document verifies with the key (proof of origin)",
    )
    verify.add_argument(
        "--strict", action="store_true", help="also fail on unsealed and needs-key documents"
    )
    verify.set_defaults(run=_cmd_verify)
    return parser


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    """Run the command line; returns the process exit status."""
    args = _parser().parse_args(argv)
    stream = out if out is not None else sys.stdout
    try:
        status: int = args.run(args, stream)
    except BrokenPipeError:  # `obslog ... | head`
        return 0
    except (OSError, ValueError) as exc:
        print(f"obslog: {exc}", file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
