# TraceForge Android Demo (Chaquopy prototype)

A minimal Android app that embeds the `cassetteagent` Python library via
[Chaquopy](https://chaquo.com/chaquopy/) and proves the library runs on
Android — entirely offline, no network needed for the demo features.

This is a **prototype**, not a product app. Since app v0.43 it also
includes Phase-1 live capture: an experimental `VpnService` TUN
forwarder (IPv4 TCP + DNS) that peeks the first flight of 80/443
flows (TLS SNI / HTTP Host) and routes allowlisted hosts through
the embedded `cassetteagent.pyproxy` recorder into app-private
`live.wal`. Device-verified 2026-12-30: HTTPS pages load with the
VPN on, allowlisted flows reach the MITM proxy, and Stop tears the
tunnel down immediately. All functional changes are Android-only;
the desktop core library/CLI are unchanged.

## Features

- **Inspect demo WAL** — writes a demo `.wal`, loads it back, checks the
  demo API key in the header was redacted.
- **Pick a .wal file** — system file picker; the file is copied to cache
  and inspected on-device (entries, complete/incomplete counts).
- **Tap an entry (#N)** — full detail: seq/run/kind, timestamp, header
  count with redacted values, body size + preview, sha256 prefix,
  duration, response status. Secrets never leave the WAL.
- **Export report (.md)** — saves a Markdown report
  (`<file>-report.md`) to the phone's Download folder using the library's
  own dashboard renderer (redacted headers, counts only).
- **Share report** — shares the exported `.md` via the system share sheet.
- **Open recent WAL** — the last picked file is remembered
  (SharedPreferences) and reopened without the picker.
- **List WALs in Download** — lists `.wal` files, newest first.
- **Search this WAL** — filter entries by a URL substring.
- **WAL stats** — status/host counts and total duration (no bodies,
  no header values).
- **Replay-check (offline)** — match a method+URL against recorded
  responses on-device; prints status/size/sha only, like the CLI.
- **Copy output** — the icon at the top-right of the OUTPUT box
  copies the full (untruncated) output text to the clipboard.
  On-screen output is capped (20k chars) so large inspections
  don't freeze the UI.
- **Live proxy** — Start/Stop the embedded pyproxy on
  127.0.0.1:18081; allowlisted hosts are recorded (decrypted
  HTTP(S)) into `live.wal`, inspectable with the tools above.
- **Live capture (experimental)** — Start VPN (with confirmation)
  routes device traffic through `TraceVpnService`: TCP forwarded
  direct or via the proxy after SNI/Host peek, DNS (UDP/53)
  forwarded with spoofed replies. Stop is reliable (direct
  in-process shutdown, with a watchdog safety net).

## Build

Requirements: JDK 17, Android SDK (platform 34, build-tools 34), Gradle 8.7.

```bash
cd android-demo
bash sync_python.sh          # copy ../cassetteagent into the app
export ANDROID_HOME=$HOME/android-sdk
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64   # or your JDK 17 path
$HOME/gradle-8.7/bin/gradle --no-daemon assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk  (~28 MB)
```

Verified through v0.49 (2026-12-30) on GitHub Actions —
BUILD SUCCESSFUL, APK ~28 MB (arm64-v8a only).

## CI / releases

`.github/workflows/android.yml` builds the debug APK on every push/PR
touching `android-demo/` or `cassetteagent/` and uploads it as the
`traceforge-demo-debug` artifact. Pushing a `v*` tag additionally creates
a GitHub Release with the APK attached.

## Run

Install the APK, open "TraceForge Demo", tap **Inspect demo WAL**.
Expected output:

```
TraceForge on Android OK
entries: 1
- POST https://api.example.com/v1/chat -> 200
secret leaked? NO (redacted)
```

## Tests

`tests/test_android_bridge.py` (stdlib unittest) covers the bridge:
entry listing, redacted detail views, report export without
secrets/bodies, URL search, and Download-folder listing.

## Notes / limits

- Python 3.13 via Chaquopy 17.2.0; appcompat 1.8.0; AGP 8.5.2; compileSdk 34.
  Chaquopy needs a matching 3.13 build interpreter on the build machine:
  CI passes the `setup-python` 3.13 path via
  `-PchaquopyPythonBuildPython`; locally use e.g.
  `-PchaquopyPythonBuildPython=/usr/local/python/3.13.8/bin/python3.13`.
- The Gradle Kotlin DSL `chaquo` block does not work in this setup — the
  build files are Groovy DSL on purpose.
- `android.useAndroidX=true` is required in `gradle.properties`.
- Kotlin stdlib versions are forced to 1.8.22 in `app/build.gradle` to avoid
  duplicate-class errors between appcompat's 1.6.21 and Chaquopy's 1.8.22.
- Live capture is **experimental** (the UI warns it may break
  connectivity): IPv4 TCP + DNS forwarding only — IPv6 is not
  routed, non-DNS UDP (QUIC/HTTP3) is dropped, and system Private
  DNS (DoT) is not handled specially (turn Private DNS **Off**
  while testing).
- HTTPS interception presents pyproxy MITM certificates: browsers
  warn until the pyproxy CA is trusted (Advanced → Proceed);
  cert-pinned apps fail through the proxy by design.
- Only `example.com` is allowlisted in the demo build; all other
  TCP goes direct (forwarded, not recorded).
