# traceforge

AI agent debugging/observability tool: **record → replay → fork → shrink → team**.

Python + mitmproxy. No roadmap doc; code skeleton + tests.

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

## Run tests (no deps)

```sh
python3 -m unittest discover -s tests -v
```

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
