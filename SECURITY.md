# Security

## Recorded WAL files are sensitive

Treat every `.wal` file like a password file:

- Request and response **bodies are recorded as plain text** (or base64 for
  binary data). Prompts, model answers and any secret inside a body are stored
  as-is.
- Sensitive **headers** are redacted, but header redaction is not body
  redaction.
- New WAL files are created with mode `0600` on POSIX platforms. Windows does
  not enforce POSIX file modes.
- Never commit `.wal` files; `*.wal` is ignored by Git.

Do not put API keys in request bodies. Prefer the client's normal request
header (`Authorization`, `x-api-key`, ...), which the recorder redacts.

## Reporting a vulnerability

Use the GitHub repository's **Issues** or **Security advisory** feature:

- https://github.com/govindkhairwar84-wq/AgentCassette/issues
- https://github.com/govindkhairwar84-wq/AgentCassette/security/advisories

Include a description, affected version/commit, reproduction steps, and
impact. Do **not** include real API keys, credentials, WAL bodies or header
values in the report. Use synthetic placeholders such as
`FAKE-CREDENTIAL-NOT-REAL`.

## Supported versions

Security fixes are applied to the current `main` branch. Older commits and
forks are not separately supported.

## Known limitations

See `docs/C2-FORKING.md` for the workspace snapshot/restore threat model and
remaining races, and `README.md` for platform and provider limitations.
AgentCassette is not a sandbox and does not guarantee zero duplicate side effects.
