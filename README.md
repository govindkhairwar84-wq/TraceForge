# CassetteAgent

[![CI](https://github.com/govindkhairwar84-wq/TraceForge/actions/workflows/ci.yml/badge.svg)](https://github.com/govindkhairwar84-wq/TraceForge/actions/workflows/ci.yml)
[![Android APK](https://github.com/govindkhairwar84-wq/TraceForge/actions/workflows/android.yml/badge.svg)](https://github.com/govindkhairwar84-wq/TraceForge/actions/workflows/android.yml)
[![codecov](https://codecov.io/gh/govindkhairwar84-wq/TraceForge/graph/badge.svg)](https://codecov.io/gh/govindkhairwar84-wq/TraceForge)
[![PyPI](https://img.shields.io/pypi/v/cassetteagent.svg)](https://pypi.org/project/cassetteagent/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Record, replay, fork and shrink the HTTP traffic of AI agents.
CassetteAgent sits between your agent and an LLM/API as a mitmproxy addon,
writes every call to an append-only `.wal` file, and can serve the exact
recorded responses back offline.

- **Use it anywhere:** Linux, macOS, Windows, Android/Termux and the
  Android APK (`android-demo/`) all run the same WAL library.
- **Bring your own key:** no provider key is stored; keys live in
  request headers and are redacted before anything touches disk.

## Contents

- [See it in action](#see-it-in-action-30-second-demo)
- [Read this first (safety)](#read-this-first-safety)
- [What is verified (and what is not)](#what-is-verified-and-what-is-not)
- [Platforms](#platforms)
- [Quickstart: record](#quickstart-record)
- [Quickstart: replay](#quickstart-replay)
- [Command line](#command-line-cassetteagent)
- [Android app](#android-app)
- [Components](#components)
- [Core idea](#core-idea)
- [Run the tests](#run-the-tests)
- [Contributing](#contributing)
- [Security](#security)
- [License](#license)

## See it in action (30-second demo)

Record a call, inspect it safely, then replay it offline — the server
does not even need to exist for the replay:

```bash
pip install cassetteagent

# 1) Record a tiny WAL (no network needed for this demo)
python3 - <<'PY'
from cassetteagent import WalWriter
with WalWriter("demo.wal", run_id="demo") as wal:
    s = wal.write_request(kind="llm", method="POST", url="https://api.example.com/v1/chat",
                          body=b'{"messages":[{"role":"user","content":"hi"}]}',
                          headers={"Authorization": "Bearer YOUR-KEY"})
    wal.write_response(parent_seq=s, kind="llm", status=200,
                       body=b'{"answer":"hello"}', duration_ms=42.0)
PY

# 2) Inspect it — never prints bodies or header values
cassetteagent inspect demo.wal
# entries: 1
# status 200: 1
# incomplete: 0
# streaming: 0

# 3) Human-readable report
cassetteagent report demo.wal --out report.md

# 4) Replay the exact recorded response, offline
cassetteagent replay-check demo.wal --method POST \
  --url https://api.example.com/v1/chat \
  --body-file body.json
# status: 200
```

For live traffic, `cassetteagent record` starts the mitmproxy recorder
(see [Quickstart: record](#quickstart-record) below).

## Bring your own API key, use any platform

CassetteAgent does not need or store a provider API key, and it is not tied
to a single provider or operating system. Use your own key in your client's
normal request header (`Authorization`, `x-api-key`, ...) for any HTTP
provider you allowlist with `--hosts`, and run it on Linux, macOS, Windows,
or Android/Termux within the verified limits in the
[Platforms](#platforms) table below. Keys in request bodies are **not**
redacted — keep keys in headers only (see the safety notes below).

## Read this first (safety)

- **Treat every `.wal` file like a password file.** Request and response
  bodies are recorded as plain text. Prompts, model answers and any secret
  inside a JSON body are stored as-is. Only headers are redacted.
- **Never commit `.wal` files.** `*.wal` is in `.gitignore`. New WAL files are
  created with mode `0600`.
- **Check regression exports before you commit them.** `export_regression`
  strips request bodies by default but keeps response bodies (replay needs
  them). It sets `possible_secret` in its meta output when it spots a likely
  secret. A human must look before committing.
- **Put API keys in headers only.** Headers (`Authorization`, `x-api-key`,
  `Cookie`, ...) are redacted. Keys inside a body are not.

## What is verified (and what is not)

Verified:
- Record and replay of a non-streaming call over real TLS (`example.com`),
  including a brotli-compressed response, byte-identical on replay.
- Record and replay of a streaming (SSE) call on a real API (NVIDIA,
  OpenAI-style format): 4 chunks, TLS, API key not present in the WAL.
- Unit tests and a local smoke test in CI (GitHub Actions).

Not verified yet:
- **Streaming on the Anthropic API.** Only the NVIDIA format was tested on
  real traffic.
- Compressed (gzip/br) streaming responses on real traffic.

Known limits:
- `token_budget` only counts calls that go through the proxy.
- Loop detection catches exact repeats of a failing call, not semantic loops.
- `ignore_fields` is empty by default. `model` and `messages` can never be
  ignored.
- Forking is `http-only`. Local tool side effects (files, shell) are not
  captured, so duplicate side effects are not prevented. Live requests with
  side-effect-capable methods (not GET/HEAD/OPTIONS) do get a deterministic
  `Idempotency-Key` header unless the caller already supplied one, so an
  upstream that honours idempotency keys can deduplicate a repeated live
  call across fork re-runs. That is a mitigation, not a zero-duplicate
  guarantee for local tools, non-idempotent APIs, or external systems.
- Workspace snapshot/restore rejects symlinks and pins source traversal,
  destination writes and restore renames with `dir_fd` + `O_NOFOLLOW` where the
  platform supports it. Restore re-checks the copied payload hash against the
  verified snapshot before renaming, and preserves file and directory modes.
  It is not a sandbox: same-owner mutation races, real-directory source swaps,
  hard links and mount points are not fully eliminated (see
  `docs/C2-FORKING.md`).

## Platforms

| Platform | Status |
|---|---|
| Linux | Verified and covered by CI (Ubuntu; Python 3.11, 3.12 and 3.13 jobs pass). Python >= 3.11. |
| macOS | Verified (CI) on Python 3.11, 3.12 and 3.13. Python >= 3.11. |
| Windows | Unit tests pass in CI (316 pass, 66 skipped in the core matrix on Python 3.11/3.12/3.13; 318 pass, 64 skipped in the Windows proxy job on Python 3.11). The mitmproxy runtime is exercised on Windows by a dedicated CI job (proxy extra + local smoke test, HTTP and HTTPS legs pass). Workspace snapshot/restore is not available (needs `O_NOFOLLOW`/`O_DIRECTORY`), so its tests skip. File mode `0600` is not enforced. |
| Android / Termux | Runs on proot Debian (verified in this environment); not a claim of native Termux support. |
| Android app (Chaquopy) | Prototype APK (`android-demo/`): inspect/search/export/share `.wal` files on-device. Auto-built by GitHub Actions; see `android-demo/README.md`. No live mitmproxy recording in the prototype. |

The cross-platform matrix is an informational workflow (`continue-on-error`); a
green matrix does not by itself claim provider compatibility.

## Quickstart: record

Needs Python 3.11+ and the proxy extra (`mitmproxy`).

```bash
pip install "cassetteagent[proxy]"
# from a locally built wheel:
# pip install "cassetteagent-0.1.3-py3-none-any.whl[proxy]"
cassetteagent record --wal run.wal --hosts api.example.com
```

`cassetteagent record` starts `mitmdump` with the CassetteAgent entry point and
sets `CASSETTEAGENT_WAL` / `CASSETTEAGENT_ALLOWED_HOSTS` for you. Add
`--port 8080` to change the listen port.

Point your client at the proxy and trust the mitmproxy CA:

```bash
curl --cacert ~/.mitmproxy/mitmproxy-ca-cert.pem \
     -x http://127.0.0.1:8080 https://api.example.com/
```

Run `unset NO_PROXY no_proxy` first, or local hosts bypass the proxy.
Hosts outside `--hosts` are not recorded.

### Configuration (live recording)

`cassetteagent/proxy.py` reads these environment variables:

| Variable | Meaning |
|---|---|
| `CASSETTEAGENT_WAL` | output WAL path (default `cassetteagent.wal`) |
| `CASSETTEAGENT_RUN_ID` | run id (default: random) |
| `CASSETTEAGENT_ALLOWED_HOSTS` | comma-separated hosts; nothing else is recorded |
| `CASSETTEAGENT_ALLOW_ALL_HOSTS` | `1/true/yes/on` records every host |
| `CASSETTEAGENT_KIND` | force `llm`, `tool` or `http` classification |
| `CASSETTEAGENT_REDACTED_VALUE` | replacement text for sensitive headers |

Legacy `AGENTCASSETTE_*` and `TRACEFORGE_*` environment names are still read as deprecated fallbacks.

CassetteAgent does not need or store provider API keys. Put your provider key in
the client's normal request header (for example `Authorization` or
`x-api-key`); the recorder redacts sensitive headers. Keys embedded in request
bodies are **not** redacted. Provider compatibility is claimed only where a
real-traffic test exists (see above); adding a provider does not require a
CassetteAgent code change if it speaks ordinary HTTP.

## Quickstart: replay

```python
from cassetteagent.replay import Replayer

rp = Replayer.from_wal("run.wal")
out = rp.replay("POST", "https://api.example.com/v1/chat", body=b'{"messages":[]}')
print(out.status, out.body_bytes())
```

- Replay is offline. No network call is made.
- A request that was not recorded raises `ReplayMiss`.
- `body=None` and `body=b""` are treated as the same empty body.

## Command line (`cassetteagent`)

```bash
cassetteagent --version
cassetteagent record --wal run.wal --hosts api.example.com --port 8080
cassetteagent inspect run.wal
cassetteagent report run.wal --out report.md          # .html/.htm -> HTML, otherwise Markdown
cassetteagent replay-check run.wal --method POST --url https://api.example.com/v1/chat --body-file body.json
cassetteagent shrink run.wal --out small.wal --cmd "pytest -q"   # temp WAL path is appended
cassetteagent export run.wal --out regression.wal
```

- `inspect` and `replay-check` never print request/response bodies or header values.
- `shrink` uses ddmin: the command receives a temporary WAL path and a non-zero exit means the failure still reproduces. Incomplete calls are rejected, not silently completed.
- `export` writes a schema-v1 regression WAL with request bodies stripped by default and prints only whether a possible secret was detected.

## Semantic error loop (opt-in)

`cassetteagent.loop_semantic.detect_error_loop(calls, repeat=5, min_similarity=0.9)`
compares only the **response error text** of failing calls (status >= 400 or a
recorded error), after removing UUIDs, timestamps and digits. It uses token-set
Jaccard similarity. It never reads request bodies.

It is off by default. Enable it per breaker with `CircuitBreaker(semantic=True)`.
This is a heuristic for similar error messages, not a semantic understanding of
the failure, and it does not replace exact loop detection.

## Run the tests

```bash
python3 -m unittest discover -s tests -t .
./smoke.sh    # needs mitmproxy; local dummy server only, no external API
```

## Components

| Component | Responsibility |
|---|---|
| `cassetteagent/wal.py` | Versioned JSONL WAL schema, writer, reader and request/response pairing |
| `cassetteagent/mitm_entry.py` | Runtime entry point for loading the mitmproxy addon |
| `cassetteagent/proxy.py` | Proxy addon and WAL recording support |
| `cassetteagent/replay.py` | Offline request matching and replay |
| `cassetteagent/fork.py` | Offline prefix replay and fork boundary handling (C2.2) |
| `cassetteagent/forked_from.py` | Parent-WAL provenance metadata |
| `cassetteagent/live_fork.py` | Injected-upstream live fork integration (C2.5) |
| `cassetteagent/native_live_fork_mitm.py` | Native mitmproxy live-fork forwarding (C2.6) |
| `cassetteagent/workspace.py` | Workspace snapshot and restore support |
| `cassetteagent/loop_detect.py`, `breaker.py` | Loop detection and circuit-breaker functionality |
| `cassetteagent/ddmin.py`, `shrink.py` | Delta-debugging and trace shrinking |
| `cassetteagent/dashboard.py` | Dashboard functionality |

See [`docs/C2-FORKING.md`](docs/C2-FORKING.md) for the scope and limitations of the fork components.
See [`docs/PROVIDERS.md`](docs/PROVIDERS.md) for provider proxy setup and which providers remain unverified.
See [`docs/LIVE-RECORDING-ANDROID.md`](docs/LIVE-RECORDING-ANDROID.md) for the Android on-device live-recording design (VpnService + embedded recorder; research stage).

## Core idea

Everything is built on a **versioned, append-only JSON Lines WAL** (`.wal`).
See [`docs/WAL.md`](docs/WAL.md) for the schema specification.

- **Request first:** the `request` line is appended before the call is sent.
- **Response later:** the `response` line is appended afterwards and linked by `parent_seq`.
- Each line is self-contained JSON (`v: 1`); writes are flushed and fsynced.

## Validation and implementation scope

- GitHub Actions runs the unit-test suite and `smoke.sh`.
- The CI smoke uses the actual `mitmdump` executable with local dummy servers.
  It does **not** call an external AI provider or validate external API credentials.
- Separately verified real-traffic cases are listed above under
  **What is verified (and what is not)**. Do not interpret the local CI smoke
  as proof of broader provider compatibility.
- C2 includes distinct offline and live-fork components. Their presence does
  not mean every possible fork mode or side-effect guarantee is implemented.

## Use the real proxy (live recording)

Ubuntu/Debian **non-root** is recommended (`preflight.sh` requires `not_root`).
Python **>=3.11** is required.

```sh
# Core package
pip install -e .

# Live mitmproxy recording
pip install -e '.[proxy]'

# Use mitm_entry.py as the mitmdump entry point
CASSETTEAGENT_WAL=run.wal mitmdump -s cassetteagent/mitm_entry.py
```

Point your agent at the proxy and trust the mitmproxy CA
(`~/.mitmproxy/mitmproxy-ca-cert.pem`). `mitm_entry.py` is the runtime
entry point; `cassetteagent/proxy.py` is an implementation module, not the
script path to pass to `mitmdump`.

Core WAL reads and offline replay do not need API keys. Sensitive request and
response headers are redacted, but bodies are **not** automatically redacted.
Never put secrets in request bodies or commit `.wal` files (`*.wal` is ignored).
Run `bash smoke.sh` in a supported non-root environment with mitmdump and
OpenSSL available; install the `openssl` system package (and `openssl` command in PATH).

## Use WAL programmatically

```python
from cassetteagent import WalWriter, load_calls, Replayer

with WalWriter("run.wal", run_id="demo") as wal:
    seq = wal.write_request(kind="llm", method="POST",
                            url="https://api.anthropic.com/v1/messages",
                            body=b'{"messages":[]}')
    wal.write_response(parent_seq=seq, kind="llm", status=200,
                       body=b'{"ok":true}', duration_ms=123.0)

calls = load_calls("run.wal")          # request-first pairing
replayer = Replayer(calls)             # offline replay matching
hit = replayer.match("POST", "https://api.anthropic.com/v1/messages",
                     body=b'{"messages":[]}')
```

## Android app

`android-demo/` contains a Chaquopy demo APK (app v0.49, Python
3.13): inspect/search/export/share `.wal` files on-device with the
same redaction guarantees as the CLI, plus **Phase-1 live capture**
— an experimental `VpnService` TUN forwarder (IPv4 TCP, DNS
forwarding, 80/443 SNI/Host peek) that routes allowlisted hosts
through the embedded `cassetteagent.pyproxy` recorder into
`live.wal` (device-verified: HTTPS pages load with the VPN on and
allowlisted flows reach the MITM proxy). GitHub Actions builds it
on every push and attaches APKs to `v*` tag releases. See
[`android-demo/README.md`](android-demo/README.md) for features,
build steps and limits.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for requirements, test
commands, branch/PR conventions and the provider-key safety rules.

## Security

See [SECURITY.md](SECURITY.md) for how recorded WAL files must be
handled and how to report a vulnerability (never paste real keys or
WAL bodies).

## Versions

| Component | Version | Source |
|---|---|---|
| `cassetteagent` (PyPI) | 0.1.3 | `pyproject.toml` / [CHANGELOG.md](CHANGELOG.md) |
| Android app | 0.49 | `android-demo/app/build.gradle` |
| WAL schema | v1 | `docs/WAL.md` |

## License

MIT License, Copyright (c) 2026 Govind Khairwar. See [LICENSE](LICENSE).

