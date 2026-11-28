# ADR-0006 — Production hardening: bytes, delivery threads, forks and signals

- **Status:** Accepted
- **Date:** 2026-11-28
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` `API-021`, `CFG-011`, `DIAG-016`, `DIAG-017`,
  `NFR-MAINT-007`, `NFR-MAINT-008`, `DIAG-011`, `DIAG-012`, `NFR-COMPAT-005`
- **Depends on:** ADR-0003 (flight recorder), ADR-0005 (record construction)
- **Revises:** ADR-0003, "Handlers run on the emitting thread"

## Context

M7 and M8 made the evidence good. A review against industrial use found that the
evidence did not yet survive the places production puts a process:

- **Memory was bounded by count only.** `max_records=10_000` was documented as "about
  10 MB", which holds for small records. One large field per record — a request body,
  a row — multiplies it, and a bound that depends on the payload is not a bound.
- **Handlers always ran on the emitting thread.** `IncidentDirectory` writes a file and
  then lists and stats the directory, inside the request that just failed; a slow or
  hung handler holds up the application. And a `linger` window was only checked when
  the next record arrived, so a process that went quiet after a failure delivered the
  final incident late, or only at exit.
- **Forks were handled by the recorder alone.** Pre-fork servers (gunicorn, uWSGI)
  fork with the SDK configured. `Batching` duplicated the parent's buffer in every
  child and lost its flusher thread; locks held by another thread at the fork stayed
  locked; every worker reported the master's `process.pid`, which makes `find_incidents`
  replay all of them as one process.
- **A stop signal lost everything buffered.** `SIGTERM`'s default action ends the
  interpreter without running `atexit`, so batches and open incidents vanished on every
  `docker stop`. Nothing recorded an exception nobody caught.
- **`Batching` leaked.** Its `atexit` registration and its thread held the instance for
  the life of the process, and records in a batch the downstream refused were not
  counted.

## Decision

**Bound memory in bytes too (`DIAG-016`).** Each record is weighed once, before the
recorder's lock is taken: a fixed allowance plus the text and containers it carries,
walked iteratively with a budget of 2,048 values, so a huge, deep or cyclic value costs
bounded work. `max_bytes` (32 MB by default; `None` to turn off) is enforced exactly as
`max_records` is. The estimate is within about 30% of `tracemalloc` on the shapes we
measured, which is enough for a bound. Measured cost, interleaved A/B on one machine:
about 0.4 µs per retained record with flat fields (≈10%), about 1.5 µs when a field
holds a small nested container.

Rejected: `sys.getsizeof` recursion (unbounded work, and still wrong for shared
objects); weighing only top-level strings (misses the large list or dict, which is the
case that matters).

**Optional delivery thread (`DIAG-017`).** `delivery="background"` hands incidents to
one daemon thread per recorder. One thread, so the two deliveries of an incident cannot
be reordered; a bounded queue (256) whose overflow is counted as `undelivered`; the
thread waits on a condition with a timeout set to the earliest open window, so windows
settle without a record arriving. The thread holds the recorder weakly and a finalizer
stops it. `flush()` settles open incidents, queues them, and waits for the queue for at
most five seconds — a hung handler cannot hang shutdown — and delivers inline when
called from a handler on that thread, so it cannot wait for itself.

Inline delivery stays the default. Its first delivery is on disk before the log call
returns, which is what makes evidence survive a hard kill a moment later (`DIAG-011`);
a background thread trades that for latency. The failure-mode tests state both.

**One fork hook for the package (`NFR-MAINT-007`).** `obslog.core.forksafe` registers a
single `os.register_at_fork` hook and holds every lock-, thread-, buffer- or
file-owning object weakly; each implements `_after_fork()`. The provider renews its
default `process.pid`, `Batching` empties its buffer and starts its own flusher, the
recorder starts empty, `Stream`/`File`/`IncidentDirectory` renew their locks. `File`
accepts `{pid}` in its path, so each worker writes — and rotates — its own file.

**Opt-in process hooks (`API-021`).** `obslog.install_hooks()` records an uncaught
exception (program or thread) and, on `SIGTERM`, records the signal and shuts the
provider down, then does what would have happened without it: the previous hook runs;
a default signal action is restored and the signal re-raised, so the exit status is
unchanged. A signal handler runs between two bytecodes of the main thread, possibly
while that thread holds a sink's lock; the work therefore runs on a helper thread that
the handler waits for with a timeout. Never installed implicitly (`NFR-COMPAT-005`).

**`IncidentDirectory` lists the directory every 32 writes,** not on every write, and
prunes from an index in between. Several processes sharing a directory therefore keep
it within `max_files` plus what was written since the last listing. `fsync=True` makes
a document survive a power loss, not just the process.

**Notices are shared.** One rate-limited stderr reporter (`obslog.core.notices`) serves
the provider, the recorder and `Batching`; a trigger predicate that fails on every
record prints one line every five seconds, not one per record.

## Consequences

**Positive**
- Retained memory has a hard, payload-independent bound by default.
- A quiet process still delivers its final incident on time (background delivery).
- Pre-fork servers work: per-worker buffers, threads, pids and files.
- `docker stop` no longer loses buffered records (with the hooks); an uncaught exception
  is evidence. Both are asserted by tests that run and kill a child interpreter.
- A storm of 32 threads keeps every bound; a lost race that let a zero `dedup_interval`
  suppress incidents (records are timestamped before the lock) was found by that test
  and fixed.

**Negative / costs**
- Weighing costs 0.4–1.5 µs per retained record; `max_bytes=None` removes it.
- Background delivery adds a thread per recorder that uses it, and its first delivery
  is no longer made before the log call returns.
- The background thread times windows with `time.monotonic_ns()`, the clock records
  carry by default. With an injected clock, windows are still settled by the next
  record, as with inline delivery.
- `install_hooks` changes process-global state when called; it returns a function that
  restores it.

**Measured, not assumed:** 16,000 retained emits take the same time from one thread or
split across eight (264 ms and 259 ms on one machine): under the GIL the recorder's lock
is not a convoy point. `tests/benchmarks` keeps that measurement.
