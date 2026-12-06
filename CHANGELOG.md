# Changelog

## v0.1.0

Formerly TraceForge / agentcassette.

CassetteAgent records, replays, forks and shrinks AI-agent HTTP traffic using
a versioned, append-only WAL. It ships a `cassetteagent` command line, a
mitmproxy recorder addon, offline replay matching, fork/live-fork support,
circuit-breaker and shrinking helpers, and POSIX workspace snapshot/restore.

Verified in this release:

- The full unittest suite and the local dummy-server smoke test on Linux.
- Basic record/replay, WAL reading/pairing, streaming SSE capture, fork and
  replay flows covered by the suite.
- The cross-platform test matrix where the CI jobs pass (see the README
  Platforms table).

Not verified:

- Anthropic streaming on real Anthropic traffic.
- Windows proxy runtime (`mitmproxy` runtime is not tested on Windows;
  workspace snapshot/restore is unavailable there).
- Any provider beyond the real-traffic cases documented in the README.

WAL files contain unredacted request/response bodies and must be treated as
sensitive. Only headers are redacted.
