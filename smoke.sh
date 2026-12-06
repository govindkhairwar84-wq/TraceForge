#!/usr/bin/env bash
# Live smoke test for CassetteAgent component 1. Runs on laptop/VPS or NON-ROOT Termux.
# (needs mitmproxy + openssl). Local dummy server; NO external API calls.
# On finish writes smoke_report.txt. Exit 0 iff all legs + checks PASS; non-zero otherwise.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WAL="${CASSETTEAGENT_WAL:-${AGENTCASSETTE_WAL:-${TRACEFORGE_WAL:-${WAL:-${TMPDIR:-/tmp}/cassetteagent-smoke.wal}}}}"  # old names deprecated
REPORT="${REPORT:-smoke_report.txt}"
PROXY_PORT="${PROXY_PORT:-8080}"
SERVER_PORT="${SERVER_PORT:-18000}"        # plain HTTP dummy
HTTPS_PORT="${HTTPS_PORT:-18443}"          # self-signed HTTPS dummy
SERVER="127.0.0.1"
PROXY="http://127.0.0.1:${PROXY_PORT}"
HTTP_BASE="http://${SERVER}:${SERVER_PORT}"
HTTPS_BASE="https://${SERVER}:${HTTPS_PORT}"
MITM_CA="${MITM_CA:-${HOME}/.mitmproxy/mitmproxy-ca-cert.pem}"
MITM_LOG="${MITM_LOG:-${TMPDIR:-/tmp}/cassetteagent-mitmdump.log}"
CERTDIR="$(mktemp -d)"

HTTP_LEG="FAIL"
HTTPS_LEG="FAIL"
SMOKE_CHECK="not executed"
FIRST_FAIL=""
OVERALL="FAIL"

set_first_fail() { [ -z "$FIRST_FAIL" ] && FIRST_FAIL="$1"; }

# mitmdump + openssl required; still write a report on early failure
if ! command -v mitmdump >/dev/null 2>&1; then
  set_first_fail "mitmdump not found; pip install 'cassetteagent[proxy]' (non-root env)"
fi
# openssl is tried first for the dummy HTTPS cert below; when it is missing
# or fails (e.g. Windows Git Bash without a usable openssl config), the cert
# step falls back to Python cryptography (shipped with mitmproxy).

# don't let proxy-bypass env route 127.0.0.1 around mitmproxy
unset NO_PROXY no_proxy 2>/dev/null || true
export NO_PROXY="" no_proxy=""

# proxy port must differ from dummy server ports
if [ "$PROXY_PORT" = "$SERVER_PORT" ] || [ "$PROXY_PORT" = "$HTTPS_PORT" ]; then
  set_first_fail "PROXY_PORT ($PROXY_PORT) must differ from SERVER_PORT/HTTPS_PORT"
fi

mkdir -p "${HOME}/.mitmproxy"
SRV_HTTP=""; SRV_HTTPS=""; MITM=""
cleanup() {
  [ -n "$SRV_HTTP" ]  && kill "$SRV_HTTP"  2>/dev/null || true
  [ -n "$SRV_HTTPS" ] && kill "$SRV_HTTPS" 2>/dev/null || true
  [ -n "$MITM" ]      && kill "$MITM"      2>/dev/null || true
  rm -rf "$CERTDIR"
}

write_report() {
  # sanitized report: NO bodies, NO headers, NO secrets
  {
    echo "# smoke_report.txt (no bodies, no headers, no secrets)"
    echo "mitmdump: $(command -v mitmdump >/dev/null 2>&1 && mitmdump --version 2>&1 | head -n1 || echo 'not found')"
    echo "python3: $(python3 --version 2>&1)"
    echo "uname: $(uname -a 2>&1)"
    echo "http_leg: $HTTP_LEG"
    echo "https_leg: $HTTPS_LEG"
    echo "smoke_check: $SMOKE_CHECK"
    echo "overall: $OVERALL"
    echo "first_fail_line: ${FIRST_FAIL:-none}"
    echo "wal: $WAL"
    echo "streaming_wal_fields:"
    if [ -f "$WAL" ]; then
      WAL_PATH="$WAL" python3 - <<'PY' 2>/dev/null || echo "  (no streaming entry parsed)"
import json, os
wal = os.environ["WAL_PATH"]
FIELDS = ("chunks", "body_complete", "end_chunk_seen", "truncated", "content_encoding", "event_id")
req_stream = set()
rows = []
try:
    with open(wal, encoding="utf-8") as fh:
        lines = [json.loads(s) for s in fh.read().splitlines() if s.strip()]
except Exception:
    lines = []
for d in lines:
    if d.get("phase") == "request" and d.get("request", {}).get("url", "").endswith("/stream"):
        req_stream.add(d.get("seq"))
for d in lines:
    if d.get("phase") == "response" and d.get("parent_seq") in req_stream:
        rows.append({k: d.get(k) for k in FIELDS})
if not rows:
    print("  (no streaming entry)")
for r in rows[:3]:  # no bodies/headers
    print("  " + json.dumps(r, sort_keys=True))
PY
    else
      echo "  (WAL not found)"
    fi
  } > "$REPORT"
}

if [ -n "$FIRST_FAIL" ]; then
  write_report
  trap - EXIT
  echo "SMOKE FAIL: $FIRST_FAIL"; echo "report: $REPORT"
  exit 1
fi

trap 'cleanup; write_report' EXIT

rm -f "$WAL"; : > "$WAL"

# self-signed cert for local HTTPS dummy (upstream); mitmproxy re-signs for client with its own CA
if command -v openssl >/dev/null 2>&1 && openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=127.0.0.1" \
  -keyout "$CERTDIR/key.pem" -out "$CERTDIR/cert.pem" >/dev/null 2>"$CERTDIR/openssl.log"; then
  :
elif ! CERTDIR="$CERTDIR" python3 - <<'PYEOF'
import datetime, ipaddress, os
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

certdir = os.environ["CERTDIR"]
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (
    x509.CertificateBuilder()
    .subject_name(name)
    .issuer_name(name)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(minutes=5))
    .not_valid_after(now + datetime.timedelta(days=1))
    .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]), critical=False)
    .sign(key, hashes.SHA256())
)
with open(os.path.join(certdir, "key.pem"), "wb") as fh:
    fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
with open(os.path.join(certdir, "cert.pem"), "wb") as fh:
    fh.write(cert.public_bytes(serialization.Encoding.PEM))
PYEOF
then
  set_first_fail "cert generation failed (openssl: $(head -n1 "$CERTDIR/openssl.log" 2>/dev/null || echo unavailable); python cryptography fallback also failed)"
fi

# --- local dummy servers (no external API) ---
python3 "$ROOT/examples/smoke_server.py" --port "$SERVER_PORT" & SRV_HTTP=$!
python3 "$ROOT/examples/smoke_server.py" --port "$HTTPS_PORT" --tls "$CERTDIR/cert.pem" "$CERTDIR/key.pem" & SRV_HTTPS=$!

# --- mitmproxy with TLS interception; upstream self-signed allowed ---
sleep 2
: > "$MITM_LOG"
CASSETTEAGENT_WAL="$WAL" CASSETTEAGENT_ALLOWED_HOSTS="127.0.0.1,localhost" \
  mitmdump -s "$ROOT/cassetteagent/mitm_entry.py" -p "$PROXY_PORT" --set ssl_insecure=true >"$MITM_LOG" 2>&1 & MITM=$!

# --- asli ready-wait: mitmproxy port khulne ka intezaar (no ss; bash /dev/tcp). Purana CA wait waise hi. ---
for i in $(seq 1 60); do
  (exec 3<>/dev/tcp/127.0.0.1/"$PROXY_PORT") 2>/dev/null && { exec 3<&-; break; }
  if ! kill -0 "$MITM" 2>/dev/null; then
    echo "mitmdump died"
    set_first_fail "mitmdump died; stderr: $(head -n 20 "$MITM_LOG" 2>/dev/null | tr '\n' ' ')"
    break
  fi
  sleep 0.5
  if [ "$i" = 60 ]; then
    echo "PROXY NOT READY"
    set_first_fail "PROXY NOT READY"
  fi
done

# mitmproxy generates its CA on first start; wait for cert before HTTPS leg
for _ in $(seq 1 50); do [ -f "$MITM_CA" ] && break; sleep 0.2; done
if [ ! -f "$MITM_CA" ]; then set_first_fail "mitmproxy CA not found at $MITM_CA"; fi

# --- plain HTTP leg (non-stream + streaming multi-chunk + b"") ---
http_ok=1
curl -sS -x "$PROXY" "$HTTP_BASE/nonstream" -o /dev/null || { http_ok=0; set_first_fail "HTTP leg curl nonstream failed"; }
curl -sS -N -x "$PROXY" "$HTTP_BASE/stream"  -o /dev/null || { http_ok=0; set_first_fail "HTTP leg curl stream failed"; }
[ "$http_ok" = 1 ] && HTTP_LEG="PASS"

# --- HTTPS leg: TLS interception; client trusts mitmproxy CA; upstream self-signed ---
# Windows curl uses Schannel, which fails when the mitmproxy CA cert's
# revocation status is unknown; best-effort revocation keeps chain
# verification against --cacert without rejecting unknown-revocation certs.
CURL_REVOKE_BEST_EFFORT=""
case "$(uname -s 2>/dev/null)" in
  MINGW*|MSYS*) CURL_REVOKE_BEST_EFFORT="--ssl-revoke-best-effort" ;;
esac
https_ok=1
curl -sS -x "$PROXY" "$HTTPS_BASE/nonstream" --cacert "$MITM_CA" $CURL_REVOKE_BEST_EFFORT -o /dev/null || { https_ok=0; set_first_fail "HTTPS leg curl nonstream failed"; }
curl -sS -N -x "$PROXY" "$HTTPS_BASE/stream"  --cacert "$MITM_CA" $CURL_REVOKE_BEST_EFFORT -o /dev/null || { https_ok=0; set_first_fail "HTTPS leg curl stream failed"; }
[ "$https_ok" = 1 ] && HTTPS_LEG="PASS"

sleep 1

# --- smoke checks on recorded WAL (no external calls) ---
check_out="$(PYTHONPATH="$ROOT" python3 "$ROOT/examples/smoke_check.py" "$WAL" 2>&1)"
if [ $? -eq 0 ]; then
  SMOKE_CHECK="PASS"
else
  SMOKE_CHECK="FAIL"
  first="$(printf '%s\n' "$check_out" | grep -m1 . || true)"
  set_first_fail "${first:-smoke_check failed}"
fi

# --- overall + exit code ---
if [ "$HTTP_LEG" = "PASS" ] && [ "$HTTPS_LEG" = "PASS" ] && [ "$SMOKE_CHECK" = "PASS" ] && [ -z "$FIRST_FAIL" ]; then
  OVERALL="PASS"
  echo "SMOKE OK: $WAL"
  echo "report: $REPORT"
  exit 0
else
  OVERALL="FAIL"
  echo "SMOKE FAIL: ${FIRST_FAIL:-unknown}"
  echo "report: $REPORT"
  exit 1
fi
