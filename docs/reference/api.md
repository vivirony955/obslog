# Public API

Only the symbols re-exported from `obslog` and the documented submodules
(`obslog.sinks`, `obslog.formats`, `obslog.processors`, `obslog.diagnostics`,
`obslog.testing`, `obslog.integrations`, `obslog.plugins`) are public API (`API-017`).
See [API stability](stability.md) for the full list and the compatibility policy.

## Top level

::: obslog.get_logger

::: obslog.configure

::: obslog.configure_from_file

::: obslog.configure_from_env

::: obslog.configure_from_mapping

::: obslog.context

::: obslog.propagate

::: obslog.new_id

::: obslog.lazy

::: obslog.flush

::: obslog.shutdown

::: obslog.install_hooks

## Logger

::: obslog.Logger
    options:
      members:
        - bind
        - try_unbind
        - trace
        - debug
        - info
        - warning
        - error
        - critical
        - log
        - operation

## Level

::: obslog.Level

## Telemetry provider

::: obslog.Telemetry
    options:
      members:
        - get_logger
        - flush
        - shutdown
        - stats

## Sinks

::: obslog.sinks.File
    options:
      members:
        - path
        - flush
        - close

::: obslog.sinks.Batching
    options:
      members:
        - flush
        - close

## Processors

::: obslog.processors.Redact
    options:
      members: []

::: obslog.processors.Sample
    options:
      members: []

## Flight recorder and incidents

::: obslog.diagnostics.FlightRecorder
    options:
      members:
        - emit
        - flush
        - close
        - snapshot
        - stats

::: obslog.diagnostics.Incident
    options:
      members:
        - trigger
        - root
        - to_dict
        - to_json
        - bundle

::: obslog.diagnostics.IncidentDirectory
    options:
      members:
        - path

::: obslog.diagnostics.verify_incident

::: obslog.diagnostics.watch_incidents

## Crash ring

::: obslog.diagnostics.CrashRing
    options:
      members:
        - path
        - flush
        - close
        - stats

::: obslog.diagnostics.read_ring

## Stored records

::: obslog.diagnostics.read_records

::: obslog.diagnostics.find_incidents

::: obslog.diagnostics.summarize

## Evidence drills

::: obslog.testing.drill

::: obslog.testing.DrillReport

::: obslog.testing.DrillResult

::: obslog.testing.DrillFault

## Integrations

::: obslog.integrations.downstream_incident

::: obslog.integrations.ASGICorrelationMiddleware
    options:
      members: []

::: obslog.integrations.opentelemetry.OTelExporter
    options:
      members: []

::: obslog.integrations.opentelemetry.OTelTraceContext
    options:
      members: []
