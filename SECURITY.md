# Security Policy

Security is a first-class concern for obslog (`PRODUCT.md` §15.2, `NFR-SEC-001..006`).

## Reporting a vulnerability

Please report suspected vulnerabilities privately via GitHub Security Advisories
("Report a vulnerability") on this repository, or by email to the maintainers. Do
**not** open a public issue for security reports.

We aim to acknowledge reports within 3 business days and to provide a remediation
timeline after triage. Please include a description, affected versions, and a
minimal reproduction where possible.

## Supported versions

Until 1.0, only the latest released version receives security fixes. The support
policy is finalized at 1.0 (`REL-003`).

## Security posture (by design)

- **Redaction is first-class** and runs **before** any formatter/exporter, so
  secrets/PII never reach an external system (`NFR-SEC-001`, `NFR-SEC-002`).
- **No code execution from configuration** — no `eval`/`exec`; config is data, never
  code (`NFR-SEC-003`).
- **Safe-by-default serialization** — controlled handling of non-serializable values
  (`NFR-SEC-004`).
- **Supply chain** — releases use PyPI Trusted Publishing (OIDC), signed artifacts /
  build attestations, and a published SBOM (`NFR-SEC-005`).
