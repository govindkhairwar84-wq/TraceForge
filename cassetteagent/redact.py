"""Sensitive-header redaction (moved from proxy.py; same logic). No body redaction."""
from __future__ import annotations

from typing import Any, Iterable

DEFAULT_REDACTED_VALUE = "[REDACTED]"

DEFAULT_SENSITIVE_HEADERS: frozenset[str] = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "api-key",
    "apikey",
    "x-api-key",
    "x-goog-api-key",
    "x-goog-iam-authorization-token",
    "openai-api-key",
    "anthropic-api-key",
    "x-auth-token",
    "x-access-token",
    "x-session-token",
    "x-session-id",
    "x-csrf-token",
    "x-xsrf-token",
    "csrf-token",
    "xsrf-token",
    "x-secret",
    "secret",
    "x-amz-security-token",
    "x-amz-signature",
    "ocp-apim-subscription-key",
    "x-subscription-key",
    "x-auth-key",
    "session",
    "sessionid",
    "token",
})

# substrings that mark a header sensitive even if not in the explicit set
# ("auth" catches x-auth-key and friends; "-key" catches subscription-key etc.)
_SENSITIVE_SUBSTRINGS: tuple[str, ...] = (
    "api-key", "apikey", "secret", "token", "authorization", "cookie",
    "session", "password", "credential", "csrf", "xsrf", "api_key",
    "auth", "-key",
)

# --------------------------------------------------------------------------- #
# LLM detection (kind)
# --------------------------------------------------------------------------- #

LLM_URL_MARKERS: tuple[str, ...] = (
    "api.openai.com",
    "api.anthropic.com",
    "openai.azure.com",
    "generativelanguage.googleapis.com",
    "api.mistral.ai",
    "api.cohere.ai",
    "/v1/messages",
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/responses",
    "/v1/embeddings",
)


def classify_kind(url: str) -> str:
    u = (url or "").lower()
    return "llm" if any(m in u for m in LLM_URL_MARKERS) else "http"


# --------------------------------------------------------------------------- #
# header helpers
# --------------------------------------------------------------------------- #

def _to_str(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("latin-1")
    return str(v)


def _header_items(headers: Any) -> list[tuple[str, str]]:
    if headers is None:
        return []
    if isinstance(headers, dict):
        items: Any = headers.items()
    else:
        try:
            items = headers.items(multi=True)  # mitmproxy Headers
        except (TypeError, AttributeError):
            try:
                items = headers.items()
            except (TypeError, AttributeError):
                items = list(headers)
    out: list[tuple[str, str]] = []
    for k, v in items:
        out.append((_to_str(k), _to_str(v)))
    return out


def _is_sensitive(name: str, sensitive_headers: Iterable[str]) -> bool:
    n = name.lower().strip()
    n_norm = n.replace("_", "-")
    sensitive = {s.lower() for s in sensitive_headers}
    if n in sensitive or n_norm in sensitive:
        return True
    if n_norm == "idempotency-key":
        # Deduplication token, not a credential: CassetteAgent adds it to
        # live-fork requests itself, and the recorded value must stay
        # visible for audit/replay even though it ends in "-key".
        return False
    return any(sub in n_norm for sub in _SENSITIVE_SUBSTRINGS)


def redact_headers(
    headers: Any,
    *,
    sensitive_headers: Iterable[str] = DEFAULT_SENSITIVE_HEADERS,
    redacted_value: str = DEFAULT_REDACTED_VALUE,
) -> list[tuple[str, str]]:
    """Return header list with sensitive values replaced by `redacted_value`. Names/order preserved."""
    out: list[tuple[str, str]] = []
    for name, value in _header_items(headers):
        if _is_sensitive(name, sensitive_headers):
            # idempotent: already-redacted values (incl. proxy custom marker) are not re-changed
            if value in (redacted_value, DEFAULT_REDACTED_VALUE, "[redacted]"):
                out.append((name, value))
            else:
                out.append((name, redacted_value))
        else:
            out.append((name, value))
    return out
