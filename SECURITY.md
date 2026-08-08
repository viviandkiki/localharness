# Security Policy

## Supported versions

LocalHarness is pre-1.0. Security fixes are applied to the current `main`
branch and the latest published release.

## Reporting a vulnerability

Do not open a public issue for a vulnerability. Use GitHub's private security
advisory reporting for `viviandkiki/localharness`. Include affected commands,
platform, reproduction steps, impact, and any proposed mitigation. Maintainers
will acknowledge a report as capacity permits and coordinate disclosure after
a fix is available.

## Trust boundary

Indexing and context compilation read untrusted repository content. Verification
is more privileged: it executes repository-declared test, lint, and typecheck
commands as the current user. Review an untrusted repository before running
`lh verify`; use `lh verify --dry-run` first. LocalHarness does not sandbox those
commands, install dependencies, access credentials intentionally, push, deploy,
or perform destructive deletion.

Configured verification commands must use TOML `argv` arrays. LocalHarness does
not parse shell command strings or enable `shell=True`; each argument is passed
directly to the selected executable. These commands still execute with the
current user's filesystem and environment permissions.
