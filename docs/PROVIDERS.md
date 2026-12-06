# Provider setup

AgentCassette is provider-agnostic HTTP recording: it does not ship provider SDKs
and does not need an API key of its own. Keep your provider key in the client's
normal request header; the recorder redacts sensitive headers. Keys inside
request bodies are **not** redacted.

Common setup:

1. Start the proxy (see the README) with the provider host allowlisted:
   `AGENTCASSETTE_ALLOWED_HOSTS=<provider-host>`.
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
  AgentCassette's real-traffic tests.

## Anthropic

- Host: `api.anthropic.com`.
- Client: set the Anthropic base URL to the proxy; keep `x-api-key` in the
  normal header.
- Status: **unverified** on real Anthropic traffic. Anthropic-format SSE parsing
  and usage extraction exist, but no real-traffic claim is made.

## Gemini

- Host: `generativelanguage.googleapis.com`.
- Client: set the Gemini endpoint/base URL to the proxy; keep the API key in
  its normal header or query parameter.
- Status: **unverified**. Note that a key in the URL query string is part of the
  recorded URL, not a header, so it is not redacted.

## Ollama

- Host: `localhost` / `127.0.0.1` (default Ollama port `11434`).
- Client: set the Ollama base URL to the proxy; no API key is normally needed.
- `unset NO_PROXY no_proxy`, otherwise localhost bypasses the proxy.
- Status: **unverified** by a real-traffic test.

## What is verified

- Record/replay over real TLS (`example.com`), including a brotli response.
- Streaming SSE on a real NVIDIA API (OpenAI-style format).
- Local dummy-server smoke tests in CI.

Everything else is unverified until a real-traffic test is performed.
