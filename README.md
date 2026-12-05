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

## Core idea

Everything is built on a **versioned, append-only JSON Lines WAL** (`.wal`).
See [`docs/WAL.md`](docs/WAL.md) — the schema spec is the first artifact.

- **request-first**: the `request` line is appended *before* the call is sent (write-ahead)
- **response-later**: the `response` line is appended afterwards, linked by `parent_seq`
- each line is self-contained JSON, `v: 1`, `flush` + `fsync` per line

## Layout

```
traceforge/
  wal.py      # schema + append-only writer + reader + request/response pairing
  replay.py   # offline replay matching (component 1, replay half)
  proxy.py    # mitmproxy addon skeleton (component 1, record half, live mode)
docs/WAL.md   # WAL schema spec (versioned)
tests/        # unittest; runs with stdlib, no install needed
```

## Component 1 order

1. WAL schema (`docs/WAL.md`, `traceforge/wal.py`) ← **start here**
2. proxy **record** mode (`traceforge/proxy.py`)
3. **replay** mode (`traceforge/replay.py`)
4. time-travel forking (`fork.py`, C2.1–C2.4, **C2.5 `live_fork`**, **C2.6 `native_live_fork_mitm`**; see `docs/C2-FORKING.md`; C1 gate first)
5. loop / token-burn circuit breaker
6. ddmin shrinker + CI export
7. team dashboard

**Scope honesty:** C1 is **not** "done" until `smoke.sh` passes on real `mitmdump` (`SMOKE OK`).
**No "zero duplicate side-effects"** by default: proxy sees HTTP only; local shell/file tools are
invisible; replay duplicates side effects unless workspace is restored + tools idempotent + agent
resumes (or tool events are captured). `http-only` replay is the safe default.

## Use the real proxy (live recording)

Ubuntu/Debian **non-root** recommended (`preflight.sh` requires `not_root`). Python **>=3.11**.

```sh
# core only:
pip install -e .
# live mitmproxy recording (mitmproxy>=10; also needs openssl + Bash for smoke.sh):
pip install -e '.[proxy]'

# use mitm_entry.py (NOT traceforge/proxy.py): it adds repo root to sys.path + no relative-import issue
TRACEFORGE_WAL=run.wal mitmdump -s traceforge/mitm_entry.py
# then point your agent at the proxy and trust the mitmproxy CA (~/.mitmproxy/mitmproxy-ca-cert.pem)
```

Core replay/WAL reads no API keys, but **sensitive request/response headers are redacted; bodies are NOT automatically redacted** (`X-TraceForge-Circuit` etc.; never put secrets in bodies). Never commit `.wal` (`*.wal` ignored); run `bash smoke.sh` (non-root + mitmdump + openssl).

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
