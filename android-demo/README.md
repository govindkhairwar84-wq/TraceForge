# TraceForge Android Demo (Chaquopy prototype)

A minimal Android app that embeds the `cassetteagent` Python library via
[Chaquopy](https://chaquo.com/chaquopy/) and proves the library runs on
Android — entirely offline, no network needed for the demo features.

This is a **prototype**, not a product app. It does not do live mitmproxy
recording on the phone (that needs a VPN service + native extensions).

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

## Build

Requirements: JDK 17, Android SDK (platform 34, build-tools 34), Gradle 8.7.

```bash
cd android-demo
bash sync_python.sh          # copy ../cassetteagent into the app
export ANDROID_HOME=$HOME/android-sdk
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64   # or your JDK 17 path
$HOME/gradle-8.7/bin/gradle --no-daemon assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk  (~23 MB)
```

Verified 2026-12-17/18 on a GitHub Codespace (4 cores) and on GitHub
Actions — BUILD SUCCESSFUL, APK ~23 MB (arm64-v8a only).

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
- Live proxy recording (`cassetteagent record` / mitmproxy) is **not**
  included in this prototype.
