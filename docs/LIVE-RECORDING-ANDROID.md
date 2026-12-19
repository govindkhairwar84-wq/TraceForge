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
                              mitmproxy (embedded, Chaquopy)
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

### 3. Embedded mitmproxy + recorder (Python, Chaquopy)

Verified 2026-12-19 on the Codespace:

- `pip install "mitmproxy>=10"` succeeds on Python 3.13.
- `cassetteagent.proxy.CassetteAgentRecorder` imports and constructs
  fine against the installed mitmproxy.
- The recorder is duck-typed (flows are only accessed via attributes),
  so it does not hard-depend on mitmproxy internals beyond the addon
  hooks `request/responseheaders/response/error/load/done`.

What Chaquopy still has to prove (Phase 0, see below): the
*server* half — running mitmdump's asyncio proxy loop inside the
app process, with TLS interception (mitmproxy CA generation +
user-installed CA caveat: apps targeting API 24+ ignore user CAs for
their own traffic unless they opt in with `networkSecurityConfig`).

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
| 0 | Chaquopy spike: embedded mitmproxy serves one decrypted HTTPS request from inside the APK | "mitmproxy cannot run on Android at all" |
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
