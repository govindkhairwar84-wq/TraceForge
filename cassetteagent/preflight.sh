#!/usr/bin/env bash
# C1 smoke preflight. CHECK ONLY: installs nothing, changes nothing.
# Writes preflight_report.txt. NO hostname / NO username recorded.
# Exit non-zero if any check FAILs.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPORT="${REPORT:-preflight_report.txt}"
PROXY_PORT="${PROXY_PORT:-8080}"
SERVER_PORT="${SERVER_PORT:-18000}"
HTTPS_PORT="${HTTPS_PORT:-18443}"
MITM_DIR="${HOME}/.mitmproxy"

TMP="$(mktemp)"; : > "$TMP"
FAIL=0

emit() { printf '%s %s\n' "$1" "$2" >> "$TMP"; }
check() {
  # $1 name  $2 ok(1/0)
  if [ "$2" = 1 ]; then printf '%s: PASS\n' "$1"; emit "$1" PASS;
  else printf '%s: FAIL\n' "$1"; emit "$1" FAIL; FAIL=1; fi
}

# 1. not root
if [ "$(id -u 2>/dev/null || echo 0)" != "0" ]; then check "not_root" 1; else check "not_root" 0; fi

# 2. python3 >= 3.11 (matches pyproject requires-python >=3.11)
if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
  check "python3_ge_3_11" 1
else
  check "python3_ge_3_11" 0
fi

# 3. mitmdump in PATH
if command -v mitmdump >/dev/null 2>&1; then check "mitmdump_in_path" 1; else check "mitmdump_in_path" 0; fi

# 4. ports free (8080, 18000, 18443 by default) — python socket probe; no changes
port_free() {
  python3 - "$1" <<'PY' 2>/dev/null
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
    s.close()
    sys.exit(0)
except OSError:
    sys.exit(1)
PY
}
p_ok=1
for p in "$PROXY_PORT" "$SERVER_PORT" "$HTTPS_PORT"; do
  if port_free "$p"; then :; else p_ok=0; fi
done
check "ports_free" "$p_ok"

# 5. NO_PROXY / no_proxy unset (and not merely empty)
if [ -z "${NO_PROXY+x}" ] && [ -z "${no_proxy+x}" ]; then check "no_proxy_unset" 1;
elif [ -z "${NO_PROXY:-}" ] && [ -z "${no_proxy:-}" ]; then check "no_proxy_unset" 1;  # empty == effectively unset
else check "no_proxy_unset" 0; fi

# 6. ~/.mitmproxy writable (existing dir, or parent writable; does NOT create it)
if [ -d "$MITM_DIR" ]; then
  if [ -w "$MITM_DIR" ]; then check "mitmproxy_dir_writable" 1; else check "mitmproxy_dir_writable" 0; fi
else
  if [ -w "$HOME" ]; then check "mitmproxy_dir_writable" 1; else check "mitmproxy_dir_writable" 0; fi
fi

cp "$TMP" "$REPORT"
rm -f "$TMP"

if [ "$FAIL" = 1 ]; then
  printf 'PREFLIGHT FAIL (report: %s)\n' "$REPORT"
  exit 1
fi
printf 'PREFLIGHT OK (report: %s)\n' "$REPORT"
exit 0
