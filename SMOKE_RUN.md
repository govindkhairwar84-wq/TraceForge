# SMOKE_RUN — mitmproxy smoke test

This smoke test exercises the real `mitmdump` executable against local
dummy HTTP/HTTPS servers. It does not call an external AI API and does not
verify provider credentials or provider-specific compatibility.

## CI smoke vs manual smoke

- **CI smoke (automated):** GitHub Actions runs `bash smoke.sh` in the proxy
  job on an Ubuntu runner. It proves the local proxy integration path only; it
  does not prove a live external-provider session.
- **Manual smoke (human):** run the same script on your laptop, VPS or device
  and paste the sanitized reports. This is what verifies your own installation
  and platform.

Reports are sanitized: **no request/response bodies, headers or secrets**.

## Order

1. **`./cassetteagent/verify_bundle.sh cassetteagent.tgz <sha256>`** — verify sha256 **first**; on `SHA MISMATCH, mat kholo` do **not** extract; `BUNDLE OK`.
2. **`./cassetteagent/preflight.sh`** — checks only (no install, no changes); writes `preflight_report.txt`; exit non-zero on FAIL.
   `python -m cassetteagent.preflight` is the cross-platform Python counterpart (non-root, Python version, mitmdump, ports, NO_PROXY).
3. **`./smoke.sh`** — HTTP + HTTPS legs, stream + non-stream; writes sanitized `smoke_report.txt`; `SMOKE OK`; exit 0 PASS / non-zero FAIL.
4. **paste `smoke_report.txt` and `preflight_report.txt`.**

(`preflight.sh` + `verify_bundle.sh` live inside `cassetteagent/`; smoke in project root.)

---

## (a) laptop / VPS

```bash
pip install 'cassetteagent[proxy]'      # mitmproxy + cassetteagent (+ openssl system pkg)
cd ~/cassetteagent                       # or extract verified cassetteagent.tgz
unset NO_PROXY no_proxy

./cassetteagent/verify_bundle.sh cassetteagent.tgz <sha256>   # (1) if using bundle
./cassetteagent/preflight.sh                                # (2)
./smoke.sh                                               # (3)
# paste: (4) smoke_report.txt + preflight_report.txt
```

---

## (b) non-root Termux app

(`whoami` must be `u0_a...`, NOT root; `$PREFIX=/data/data/com.termux/files/usr`. `pkg` won't run as root.)

```bash
pkg update -y && pkg upgrade -y
pkg install -y python python-cryptography openssl curl
pip install mitmproxy                 # mitmproxy_rs Android wheel may fail; laptop/VPS fallback
# if Rust needed: pkg install -y rust binutils && pip install mitmproxy   (slow, not guaranteed)

cd ~/cassetteagent                       # extracted verified cassetteagent.tgz
unset NO_PROXY no_proxy

./cassetteagent/verify_bundle.sh cassetteagent.tgz <sha256>   # (1)
./cassetteagent/preflight.sh                                # (2)
./smoke.sh                                               # (3)
# paste: (4) smoke_report.txt + preflight_report.txt
```

---

## Reports (sanitized; safe to share)

- `preflight_report.txt`: `not_root`, `python3_ge_3_11`, `mitmdump_in_path`, `ports_free`,
  `no_proxy_unset`, `mitmproxy_dir_writable` PASS/FAIL; **no hostname, no username**.
- `smoke_report.txt`: `mitmdump --version`, `python3 --version`, `uname -a`, `http_leg`, `https_leg`,
  `smoke_check`, `overall`, `first_fail_line`, streaming `chunks`/`body_complete`/`end_chunk_seen`/
  `truncated`/`content_encoding`/`event_id`; **no bodies, no headers, no secrets**.

## `smoke.sh` env knobs

`WAL`, `REPORT`, `PROXY_PORT` (default 8080; ≠ dummy ports), `SERVER_PORT=18000`, `HTTPS_PORT=18443`,
`MITM_CA` (default `~/.mitmproxy/mitmproxy-ca-cert.pem`). `--set ssl_insecure=true`. CA generated on
first `mitmdump` start; `smoke.sh` waits. `unset NO_PROXY no_proxy`. No `*.wal` in bundle.
