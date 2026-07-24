# Public API

Only the symbols re-exported from `obslog` and the documented submodules
(`obslog.sinks`, `obslog.formats`, `obslog.processors`, `obslog.diagnostics`,
`obslog.testing`, `obslog.integrations`, `obslog.plugins`) are public API (`API-017`).
See [API stability](stability.md) for the compatibility policy.

## Top level

::: obslog.get_logger

::: obslog.configure

::: obslog.configure_from_file

::: obslog.configure_from_env

::: obslog.configure_from_mapping

::: obslog.context

::: obslog.new_id

::: obslog.lazy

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
