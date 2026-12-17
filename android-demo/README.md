# TraceForge Android Demo (Chaquopy prototype)

A minimal Android app that embeds the `cassetteagent` Python library via
[Chaquopy](https://chaquo.com/chaquopy/) and proves the library runs on
Android: it writes a demo `.wal` file, loads it back, and checks that the
demo API key in the header was redacted.

This is a **prototype**, not a product app. It does not do live mitmproxy
recording on the phone (that needs a VPN service + native extensions).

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

Verified 2026-12-17 on a GitHub Codespace (4 cores) — BUILD SUCCESSFUL,
APK ~23 MB (arm64-v8a only).

## Run

Install the APK, open "TraceForge Demo", tap **Inspect demo WAL**.
Expected output:

```
TraceForge on Android OK
entries: 1
- POST https://api.example.com/v1/chat -> 200
secret leaked? NO (redacted)
```

## Notes / limits

- Python 3.11 via Chaquopy 16.1.0; appcompat 1.7.0; AGP 8.5.2; compileSdk 34.
- The Gradle Kotlin DSL `chaquo` block does not work in this setup — the
  build files are Groovy DSL on purpose.
- `android.useAndroidX=true` is required in `gradle.properties`.
- Kotlin stdlib versions are forced to 1.8.22 in `app/build.gradle` to avoid
  duplicate-class errors between appcompat's 1.6.21 and Chaquopy's 1.8.22.
- Live proxy recording (`cassetteagent record` / mitmproxy) is **not**
  included in this prototype.
