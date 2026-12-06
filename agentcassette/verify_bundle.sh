#!/usr/bin/env bash
# verify_bundle.sh <tgz-path> <expected-sha256>
# sha256 match required. On mismatch: prints "SHA MISMATCH, mat kholo", exits non-zero, does NOT extract.
# On match: extracts (tar xzf) and prints "BUNDLE OK".
set -uo pipefail

TGZ="${1:-}"
EXPECTED="${2:-}"

if [ -z "$TGZ" ] || [ -z "$EXPECTED" ]; then
  echo "usage: verify_bundle.sh <tgz-path> <expected-sha256>"; exit 2
fi
if [ ! -f "$TGZ" ]; then
  echo "tgz not found: $TGZ"; exit 2
fi

if command -v sha256sum >/dev/null 2>&1; then
  ACTUAL="$(sha256sum "$TGZ" | awk '{print $1}')"
elif command -v shasum >/dev/null 2>&1; then
  ACTUAL="$(shasum -a 256 "$TGZ" | awk '{print $1}')"
else
  echo "no sha256sum/shasum available"; exit 2
fi

# normalize
EXPECTED="$(printf '%s' "$EXPECTED" | tr 'A-F' 'a-f' | awk '{print $1}')"
ACTUAL="$(printf '%s' "$ACTUAL" | tr 'A-F' 'a-f' | awk '{print $1}')"

if [ "$ACTUAL" != "$EXPECTED" ]; then
  echo "SHA MISMATCH, mat kholo"
  echo "expected: $EXPECTED"
  echo "actual:   $ACTUAL"
  exit 1   # do NOT extract
fi

tar xzf "$TGZ" || { echo "extract failed"; exit 1; }
echo "BUNDLE OK"
