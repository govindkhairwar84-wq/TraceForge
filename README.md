# TraceForge

Record, replay, fork and shrink the HTTP traffic of AI agents.
TraceForge sits between your agent and an LLM/API as a mitmproxy addon,
writes every call to an append-only `.wal` file, and can serve the exact
recorded responses back offline.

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
  captured, so duplicate side effects are not prevented.

## Quickstart: record

Needs Python 3.11+ and `mitmproxy`.

```bash
pip install mitmproxy
export TRACEFORGE_WAL=run.wal
export TRACEFORGE_ALLOWED_HOSTS=api.example.com   # only these hosts are recorded
mitmdump -s traceforge/mitm_entry.py -p 8080 &
```

Point your client at the proxy and trust the mitmproxy CA:

```bash
curl --cacert ~/.mitmproxy/mitmproxy-ca-cert.pem \
     -x http://127.0.0.1:8080 https://api.example.com/
```

Run `unset NO_PROXY no_proxy` first, or local hosts bypass the proxy.
Hosts outside `TRACEFORGE_ALLOWED_HOSTS` are not recorded.

## Quickstart: replay

```python
from traceforge.replay import Replayer

rp = Replayer.from_wal("run.wal")
out = rp.replay("POST", "https://api.example.com/v1/chat", body=b'{"messages":[]}')
print(out.status, out.body_bytes())
```

- Replay is offline. No network call is made.
- A request that was not recorded raises `ReplayMiss`.
- `body=None` and `body=b""` are treated as the same empty body.

## Run the tests

```bash
python3 -m unittest discover -s tests -t .
./smoke.sh    # needs mitmproxy; local dummy server only, no external API
```

## Components

| Component | Responsibility |
|---|---|
| `traceforge/wal.py` | Versioned JSONL WAL schema, writer, reader and request/response pairing |
| `traceforge/mitm_entry.py` | Runtime entry point for loading the mitmproxy addon |
| `traceforge/proxy.py` | Proxy addon and WAL recording support |
| `traceforge/replay.py` | Offline request matching and replay |
| `traceforge/fork.py` | Offline prefix replay and fork boundary handling (C2.2) |
| `traceforge/forked_from.py` | Parent-WAL provenance metadata |
| `traceforge/live_fork.py` | Injected-upstream live fork integration (C2.5) |
| `traceforge/native_live_fork_mitm.py` | Native mitmproxy live-fork forwarding (C2.6) |
| `traceforge/workspace.py` | Workspace snapshot and restore support |
| `traceforge/loop_detect.py`, `breaker.py` | Loop detection and circuit-breaker functionality |
| `traceforge/ddmin.py`, `shrink.py` | Delta-debugging and trace shrinking |
| `traceforge/dashboard.py` | Dashboard functionality |

See [`docs/C2-FORKING.md`](docs/C2-FORKING.md) for the scope and limitations of the fork components.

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
TRACEFORGE_WAL=run.wal mitmdump -s traceforge/mitm_entry.py
```

Point your agent at the proxy and trust the mitmproxy CA
(`~/.mitmproxy/mitmproxy-ca-cert.pem`). `mitm_entry.py` is the runtime
entry point; `traceforge/proxy.py` is an implementation module, not the
script path to pass to `mitmdump`.

Core WAL reads and offline replay do not need API keys. Sensitive request and
response headers are redacted, but bodies are **not** automatically redacted.
Never put secrets in request bodies or commit `.wal` files (`*.wal` is ignored).
Run `bash smoke.sh` in a supported non-root environment with mitmdump and
OpenSSL available.

## Use WAL programmatically

```python
from traceforge import WalWriter, load_calls, Replayer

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
