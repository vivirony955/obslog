# Surviving a kill: the crash ring

The flight recorder keeps its evidence in memory. When a process is *killed* — by
`SIGKILL`, the out-of-memory killer, a crash in a native extension — that memory goes
with it, and nothing triggered first, because nothing logged an error. Those failures
leave the least evidence of all.

A `CrashRing` keeps the most recent records in a file that outlives the process.

## Switch it on

```python
import obslog
from obslog.diagnostics import CrashRing, FlightRecorder, IncidentDirectory
from obslog.sinks import Stream

obslog.configure(
    level="DEBUG",
    sinks=[
        FlightRecorder(Stream(), on_incident=IncidentDirectory("incidents")),
        CrashRing("/var/lib/checkout/black-box-{pid}.ring"),
    ],
)
```

Or without code:

```yaml
capture_level: DEBUG
crash_ring: /var/lib/checkout/black-box-{pid}.ring
crash_ring_bytes: 4194304   # 4 MiB of records, the default
```

(`OBSLOG_CRASH_RING`, `OBSLOG_CRASH_RING_BYTES`.) Processors run in front of it, so
what it holds is already redacted. Put the file on a volume that outlives the container
if the container is what gets killed.

## After a kill

```bash
python -m obslog recover /var/lib/checkout/black-box-*.ring -o incidents/
```

You get an incident for each failure the ring holds, and one more,
fingerprinted `last-moments`: the newest records, with every scope that was still
running marked `open`. After a kill, that is usually the answer — what the process was
doing when it died.

When the process restarts, it moves the ring it finds to `<path>.prev` before starting
a new one, so the evidence of the crash is not overwritten by the restart:

```bash
python -m obslog recover black-box.ring.prev
```

## How it works, and what it does not cover

The ring is a memory-mapped file: writing a record is a copy into memory the operating
system owns, so it is in the file however the process ends. Each entry carries a
sequence number and a checksum; the reader keeps every intact entry, in order, and
skips one the process died in the middle of writing.

- **A power loss** can still lose what the system had not yet written to disk. A record
  at `ERROR` or above asks for a sync (at most once a second); the rest is up to the
  operating system.
- **Size:** 4 MiB holds roughly 5,000 to 10,000 typical records. The oldest are
  overwritten first; a record larger than the ring is counted (`stats()["oversize"]`)
  and not written.
- **Cost:** about 8 µs per record, almost all of it serializing the record. Use it
  where kills are the failures you need to explain.
- **Forks:** each process writes its own ring — `{pid}` in the path, or `<path>.<pid>`
  for a forked child when there is none.

In Python, `obslog.diagnostics.read_ring(path)` returns the records, oldest first.
