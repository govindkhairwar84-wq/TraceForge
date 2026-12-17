#!/usr/bin/env bash
# Sync the cassetteagent Python package into the Android app sources.
# Run from the repo root before building the APK.
set -e
cd "$(dirname "$0")/.." || exit 1
DEST="android-demo/app/src/main/python/cassetteagent"
mkdir -p "$DEST"
rsync -a --exclude='__pycache__/' cassetteagent/ "$DEST/"
# append the Android demo entry point to the synced copy (not to the library itself)
if ! grep -q "def inspect_demo" "$DEST/__init__.py"; then
  cat >> "$DEST/__init__.py" <<'EOF'

def inspect_demo():
    from cassetteagent_bridge import inspect_demo as _d
    return _d()
EOF
fi
echo "Synced cassetteagent -> $DEST"
