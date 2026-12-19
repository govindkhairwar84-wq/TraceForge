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

def inspect_wal(path, selected=-1):
    from cassetteagent_bridge import inspect_wal as _w
    return _w(path, selected)

def export_report(path, out_path):
    from cassetteagent_bridge import export_report as _e
    return _e(path, out_path)

def inspect_wal_search(path, query):
    from cassetteagent_bridge import inspect_wal_search as _s
    return _s(path, query)

def list_download_wals(directory):
    from cassetteagent_bridge import list_download_wals as _l
    return _l(directory)

def wal_stats(path):
    from cassetteagent_bridge import wal_stats as _st
    return _st(path)

def replay_check(path, method, url, body_text=""):
    from cassetteagent_bridge import replay_check as _r
    return _r(path, method, url, body_text)

def export_regression_wal(path, out_path):
    from cassetteagent_bridge import export_regression_wal as _x
    return _x(path, out_path)

def live_proxy_status():
    from cassetteagent_bridge import live_proxy_status as _s
    return _s()

def start_live_proxy(wal_path, confdir, allowed_hosts="example.com", port=18081):
    from cassetteagent_bridge import start_live_proxy as _st
    return _st(wal_path, confdir, allowed_hosts, port)

def stop_live_proxy():
    from cassetteagent_bridge import stop_live_proxy as _sp
    return _sp()

def live_proxy_ca(confdir):
    from cassetteagent_bridge import live_proxy_ca as _ca
    return _ca(confdir)
EOF
fi
echo "Synced cassetteagent -> $DEST"
