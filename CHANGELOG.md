# Changelog

## Unreleased

- Android demo Phase-1 live capture (app v0.49, `android-demo/` only;
  desktop core unchanged): VpnService TUN IPv4 forwarder with
  SNI/Host peek routing to the embedded pyproxy recorder
  (`live.wal`), bind-before-`protect()` socket fix (the root cause
  of all TCP failure), reliable stop (direct in-process shutdown +
  watchdog safety net), Copy output button and capped on-screen
  output. Device-verified 2026-12-30: HTTPS pages load with the VPN
  on, allowlisted flows reach the MITM proxy, stop tears the tunnel
  down immediately.
- Android demo upgraded to Chaquopy 17.2.0 + Python 3.13 (then app v0.5):
  Chaquopy 17 dropped 3.11 targets; CI passes the setup-python 3.13
  interpreter to Gradle. Dependabot enabled (Actions/Gradle/pip) with
  all pending bumps merged; `v*` tags now also build a release APK
  and attach both APKs to the GitHub Release.
- Android demo (`android-demo/`): Chaquopy prototype that embeds the
  `cassetteagent` library on-device — inspect demo WAL, pick a real
  `.wal` via the system picker, tap an entry for redacted details,
  export a Markdown report to Download, share it, reopen the recent
  WAL, list WALs in Download, and search by URL substring.
  GitHub Actions (`android.yml`) auto-builds the APK on push/PR and
  attaches it to a GitHub Release on `v*` tags. Bridge covered by
  `tests/test_android_bridge.py` (393 tests total, all passing).

## v0.1.3

- Trace reports (`cassetteagent report`, Markdown and HTML) now start
  with a summary header: entry count, per-status counts, error and
  incomplete counts, and total duration. The per-row `err` column now
  shows only yes/empty — error type/message text is no longer rendered
  into reports (it can carry upstream text); counts only.
- Repository cleanup: removed merged and superseded local branches and
  stale worktrees; the three unmerged historical branches were archived
  as tags (`archive/packaging-check-2026`, `archive/final-work-2026`,
  `archive/quickstart-2026`) before removal. GitHub repository topics and
  homepage (PyPI project page) were already set.

## v0.1.2

- API-key safety for developers using their own provider keys: header
  redaction now also covers `auth`-style and `-key` header names (e.g.
  `x-auth-key`, Azure `Ocp-Apim-Subscription-Key`), on top of the existing
  provider header styles. (`Idempotency-Key` itself is exempted — it is a
  deduplication token CassetteAgent adds to live requests, not a
  credential, and its recorded value must stay visible.) The provider guide now documents safe key
  placement per provider and sanitized result reporting, and a
  "Provider / API-key test report" issue template collects developer
  test results without ever asking for a real key.
- Token-budget estimation now counts UTF-8 bytes instead of Unicode code
  points (still an estimate; real `usage` values are still preferred).
- Live fork now adds a deterministic `Idempotency-Key` header to live
  requests with side-effect-capable methods (both injected-upstream and
  native mitmproxy paths; caller-supplied keys preserved, safe methods
  untouched). Re-running the same fork reuses the same key so an upstream
  honouring idempotency keys can deduplicate it. This is a mitigation,
  not a zero-duplicate guarantee (see `PROBLEM_LOG.md` TF-15).
- Package metadata: switched `pyproject.toml` license to the SPDX string
  form (`license = "MIT"`, build requires `setuptools>=77`), removing the
  setuptools deprecation warning.
- Windows: added a dedicated CI job (proxy extra + local smoke test) that
  exercises the mitmproxy runtime on Windows — HTTP and HTTPS smoke legs
  pass. The smoke script now falls back to Python `cryptography` for its
  dummy certificate when `openssl` cannot generate one, and uses
  best-effort revocation for Windows Schannel curl.
- Native live fork: the child WAL is now snapshot-published as soon as
  every expected post-boundary live response is recorded, instead of only
  at shutdown, so a completed fork is not lost when mitmproxy is killed
  (notably on Windows, where graceful shutdown signals are unreliable in
  CI). Records after the snapshot are appended at `done()`.

## v0.1.1

- Test cleanup: replaced unclosed `open()` calls in tests with `pathlib`
  helpers, eliminating `ResourceWarning` noise (51 sites, 15 test files);
  replaced a dummy `sk-ant-` style credential in tests with a clearly
  synthetic placeholder so secret scanners do not false-positive.
  Test-only change; no runtime behaviour change.
- CI: updated `actions/checkout` to v7.0.1 and `actions/setup-python` to
  v7.1.0 (both Node 24), removing Node 20 deprecation annotations.
- Fixed `SECURITY.md` issue/advisory links to point at the actual
  `TraceForge` repository.
- README: added a "Bring your own API key, use any platform" section —
  CassetteAgent needs and stores no provider key and is not tied to a
  single provider or operating system (verified limits still apply; see
  the Platforms table).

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
