# Provider setup

CassetteAgent is provider-agnostic HTTP recording: it does not ship provider SDKs
and does not need an API key of its own. Keep your provider key in the client's
normal request header; the recorder redacts sensitive headers. Keys inside
request bodies are **not** redacted.

Common setup:

1. Start the proxy (see the README) with the provider host allowlisted:
   `CASSETTEAGENT_ALLOWED_HOSTS=<provider-host>`.
2. Point your client's base URL at `http://127.0.0.1:8080`.
3. Trust the mitmproxy CA (`~/.mitmproxy/mitmproxy-ca-cert.pem`).
4. `unset NO_PROXY no_proxy` so local/provider traffic is not bypassed.

No provider below is claimed supported beyond what was actually tested.

## OpenAI-style API

- Host: `api.openai.com` (or the OpenAI-compatible provider's host).
- Client: set the OpenAI base URL to the proxy; keep `Authorization` in the
  normal header.
- Verification: **OpenAI-style streaming was verified on NVIDIA** real traffic.
  Other OpenAI-style providers (including OpenAI itself) are **unverified** by
  CassetteAgent's real-traffic tests.

## Anthropic

- Host: `api.anthropic.com`.
- Client: set the Anthropic base URL to the proxy; keep `x-api-key` in the
  normal header.
- Status: **unverified** on real Anthropic traffic. Anthropic-format SSE parsing
  and usage extraction exist, but no real-traffic claim is made.

## Gemini

- Host: `generativelanguage.googleapis.com`.
- Client: set the Gemini endpoint/base URL to the proxy; prefer the
  `X-Goog-Api-Key` header over a query parameter.
- Status: **unverified**. Note that a key in the URL query string (e.g.
  `?key=...`) is part of the recorded URL, not a header, so it is **not**
  redacted. Use the header form so the key is redacted like other
  sensitive headers.

## Ollama

- Host: `localhost` / `127.0.0.1` (default Ollama port `11434`).
- Client: set the Ollama base URL to the proxy; no API key is normally needed.
- `unset NO_PROXY no_proxy`, otherwise localhost bypasses the proxy.
- Status: **unverified** by a real-traffic test.

## Testing with your own API key (bring your own key)

CassetteAgent cannot be tested against every provider — that testing is
left to developers using their own keys. To avoid key problems:

1. Put your key **only** in the client's normal request header (below).
   CassetteAgent stores no provider key of its own, and sensitive headers
   (`Authorization`, `x-api-key`, `X-Goog-Api-Key`, `api-key`, tokens,
   cookies, subscription keys, ...) are redacted in the WAL.
2. **Never** put a key in a request body, and prefer headers over URL
   query parameters: bodies are recorded raw and URLs are recorded
   as-is, so neither is redacted.
3. Treat `.wal` files like password files: never commit or share them.
4. Share only sanitized output when reporting results — the smoke and
   preflight reports (`smoke_report.txt`, `preflight_report.txt`),
   `cassetteagent inspect` output, status codes, and chunk counts.
   Never share a `.wal` file, request/response bodies, header values,
   or the key itself; use synthetic placeholders instead.

Typical key header by provider style:

| Provider style | Key header (redacted automatically) |
|---|---|
| OpenAI / OpenAI-compatible / NVIDIA | `Authorization: Bearer <key>` |
| Anthropic | `x-api-key: <key>` (plus `anthropic-version`, kept as-is) |
| Gemini | `X-Goog-Api-Key: <key>` (preferred over `?key=` query) |
| Azure OpenAI / APIM | `api-key: <key>` or `Ocp-Apim-Subscription-Key: <key>` |
| Ollama (local) | usually no key |

When you test a provider, please open an issue with the
"Provider / API-key test report" template: provider, platform and
Python version, key placement (header name only — never the value),
streaming/compressed or not, and the sanitized result. We update the
verified list from developer reports like these.

## What is verified

- Record/replay over real TLS (`example.com`), including a brotli response.
- Streaming SSE on a real NVIDIA API (OpenAI-style format).
- Local dummy-server smoke tests in CI.

Everything else is unverified until a real-traffic test is performed.
