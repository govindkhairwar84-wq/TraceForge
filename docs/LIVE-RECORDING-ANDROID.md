# Live recording on Android — design (VpnService + embedded recorder)

Status: **design / research** (2026-12-19). Not yet implemented.
Goal: record HTTP(S) traffic from other apps on the phone into a
`.wal` file, using the existing `cassetteagent` recorder, without
root.

## Why this shape

Android has no system-wide proxy setting an app can flip. The
supported way to see other apps' traffic is a `VpnService`:

- The system creates a TUN interface (`VpnService.Builder.establish()`).
- Packets for the routed prefixes arrive on the TUN file descriptor.
- The app must forward them somewhere: either to a (remote) VPN
  gateway, or — for interception — to a **local proxy** after
  terminating/rewriting them. This is the PCAPdroid/MITM pattern:
  TUN → userspace TCP/IP handling → local HTTP(S) proxy →
  `protect()`ed socket → real network.

`VpnService.protect(socket)` exempts the app's own sockets from the
TUN routing, avoiding loops. That single call is what makes the
whole design legal on stock Android (API 24+, our `minSdk`).

## Components

```
 other apps ──► TUN (VpnService) ──► packet pump (Java/Kotlin)
                                        │
                                        ▼
                              local forwarder (Java)
                              (TCP stream reconstruction,
                               per-connection sockets)
                                        │
                                        ▼  protect()ed
                              real network / upstream
                                        ▲
                                        │ decrypted HTTP(S) flows
                              pyproxy (embedded, Chaquopy)
                              + cassetteagent.proxy recorder
                                        │
                                        ▼
                              .wal file (app storage / Download)
```

### 1. `TraceVpnService` (new, Java)

- Extends `VpnService`; declared in the manifest with
  `BIND_VPN_SERVICE` permission and the `android.net.VpnService`
  intent filter (see the Android VPN docs sample).
- `prepare()` from the UI (system consent dialog on first start).
- `establish()` a TUN with `Builder.addAddress(...)`,
  `addRoute("0.0.0.0", 0)` (scope with `addAllowedApplication` later),
  and a dummy DNS server.
- Foreground service notification while running (required for
  background restrictions on API 26+).
- `onRevoke()` → close TUN fd and all child sockets cleanly.

### 2. Packet pump + forwarder (new, Java)

This is the hard part and the part PCAPdroid already solved. Two
options:

| Option | What | Cost |
|---|---|---|
| **A. Embed a userspace TCP/IP stack** (e.g. a TUN-to-SOCKS forwarder) | proven, handles fragmentation/reassembly | native code or large Java port; APK grows |
| **B. SOCKS5 local proxy + connect-back** | TUN pump replays TCP streams to a local SOCKS5 endpoint that dials out via `protect()` | still needs a stream reassembly layer |

Do **not** write a TCP stack from scratch in this project. Prefer
reusing a maintained forwarder component (or PCAPdroid's approach:
capture at TUN, hand each TCP flow's byte stream to a local proxy).

### 3. Embedded proxy + recorder (Python, Chaquopy) — DECIDED: pyproxy

Verified 2026-12-19:

- **mitmproxy is not available in Chaquopy's package index** (404 for
  both `mitmproxy` and `mitmproxy-rs`), so the mitmdump server path
  cannot ship in the APK. (`pip install mitmproxy` works on desktop
  Python 3.13 and the recorder constructs fine against it — that
  only proves the desktop path, which already worked.)
- **Pure-Python fallback verified**: `cassetteagent.pyproxy`
  (stdlib + `cryptography`, which *is* in the Chaquopy index)
  terminates CONNECT tunnels with per-host certs from its own CA,
  forwards over verified TLS, and feeds duck-typed flows to
  `CassetteAgentRecorder`. End-to-end test
  (`tests/test_pyproxy.py`): a real HTTPS exchange through PyProxy
  lands in a schema-v1 WAL. Recorded WALs are identical to the
  mitmproxy path because the recorder is shared.
- `cryptography` is an **optional** dependency (`embedded` extra):
  core installs stay dependency-free; the Android build installs
  it via Chaquopy's `pip { install "cryptography" }`.

Remaining hexagon: the *server* half inside the APK process is now
just a socket thread (no asyncio server needed). The user-CA caveat
still applies: apps targeting API 24+ ignore user CAs unless they
opt in with `networkSecurityConfig`.

Environment for the embed (already supported by `proxy.load`):
`CASSETTEAGENT_WAL`, `CASSETTEAGENT_ALLOWED_HOSTS`,
`CASSETTEAGENT_RUN_ID`, `CASSETTEAGENT_KIND`.

### 4. WAL sink

Same WAL v1 format as desktop. Suggested locations:
app-private storage (`filesDir`) first, with an explicit
"Export to Download" action (reuse the existing report/share flow).

## Phased plan

| Phase | Deliverable | Risk retired |
|---|---|---|
| 0 | Chaquopy spike: embedded proxy serves one decrypted HTTPS request from inside the APK | **DONE (2026-12-19)** via `cassetteagent.pyproxy` — mitmproxy unavailable in Chaquopy index, pure-Python MITM verified E2E in `tests/test_pyproxy.py`; APK v0.6 ships Start/Stop proxy on 127.0.0.1:18081 |
| 1 | Java `VpnService` + TUN packet pump forwarding TCP streams to the local proxy (allowlist: one test app) | TUN/protect() loop correctness |
| 2 | Wire recorder → `.wal`; inspect the result with the existing app UI | end-to-end recording |
| 3 | Per-app allowlist (`addAllowedApplication`), start/stop UX, foreground notification | usability |
| 4 | Docs: CA install steps, limits (cert pinning, QUIC/HTTP3 bypass, rooted-device notes) | user expectations |

## Hard limits (state them in the UI/docs)

- **Certificate pinning**: apps that pin certs (many banking/social
  apps) will fail TLS through the proxy — expected, not a bug.
- **QUIC/HTTP3 (UDP 443)**: passes around the TCP proxy unless the
  forwarder also handles UDP; document it.
- **User CAs**: since API 24, apps don't trust user-installed CAs by
  default; target apps must opt in — most modded/test builds can,
  production apps usually can't.
- **One VPN at a time**: starting ours stops any other VPN app.
- **Battery**: always-on capture is expensive; default to
  user-started sessions.

## Alternatives considered

- **Manual Wi-Fi proxy setting** (user configures proxy per-network):
  no code needed today, but per-network, easy to forget, and most
  apps ignore global proxy on cellular. Good fallback; document it.
- **Root/adb `iptables` REDIRECT**: works only on rooted devices —
  out of scope.
- **PCAPdroid app + addon**: zero of our code, but splits the UX
  across two apps and the WAL still needs export/import.

## Decision

Proceed with Phase 0 (Chaquopy/mitmproxy server spike) before any
VPN code. If the embedded proxy cannot serve decrypted traffic
reliably inside the APK, fall back to documenting the manual-proxy
flow (desktop recorder + phone Wi-Fi proxy) and stop there.
