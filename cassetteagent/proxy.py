"""mitmproxy addon: record HTTP exchanges into a versioned append-only WAL.

Component 1, record half. Uses **mitmproxy's addon API** (`request`, `response`,
`error`, `load`, `done`, module-level `addons`); no custom networking.

Behaviour
---------
- **request-first**: on `request`, a request line is appended to the WAL
  *immediately* (flushed + fsync'd by :class:`cassetteagent.wal.WalWriter`).
- **response-later**: on `response`, the matching response line is appended
  sharing the **same `event_id`** (and WAL `parent_seq` == request `seq`).
- records **method, URL, headers, body, status code, duration**.
- **binary bodies** preserved via existing :func:`cassetteagent.wal.encode_body`
  (utf-8 text as-is, binary base64 + sha256); no custom encoding.
- **sensitive headers redacted** before recording (Authorization, Cookie,
  Set-Cookie, API keys, tokens/secrets, ...); configurable.
- **configurable host allowlisting**; **nothing is recorded unless the host is
  allowed** by default. `*`, `*.example.com`, exact host; `allow_all_hosts`.
- **interrupted requests & proxy errors handled safely**: a request with no
  response simply has no response line; `error` appends a recorded error
  response (`response=null`, `error`, `duration`); unknown flows are no-ops;
  recording never crashes the proxy (failures are collected in `errors`).

No offline replay integration here; output is ordinary schema-valid WAL v1
(extra `event_id` field is ignored by `cassetteagent.wal` readers).
"""
from __future__ import annotations

import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urlparse

from .redact import DEFAULT_REDACTED_VALUE, DEFAULT_SENSITIVE_HEADERS, _header_items, _to_str, redact_headers  # noqa: F401
from .wal import WalError, WalWriter

# mitmproxy is optional at import time; the addon hooks below only need duck-typed flows.
try:  # pragma: no cover - depends on environment
    from mitmproxy import http as _mitm_http  # noqa: F401
except Exception:  # pragma: no cover
    _mitm_http = None  # type: ignore[assignment]

# --------------------------------------------------------------------------- #
# sensitive header redaction
# --------------------------------------------------------------------------- #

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
# WAL writer that also emits a shared `event_id` (schema-valid; extra field ignored)
# --------------------------------------------------------------------------- #

class _EventWalWriter(WalWriter):
    """WalWriter + same `event_id` on request/response lines + optional extra fields. Does not modify wal.py."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._event_id: str | None = None
        self._extra: dict[str, Any] = {}

    def _append(self, record: dict[str, Any]) -> int:  # type: ignore[override]
        out = dict(record)
        if self._event_id is not None:
            out["event_id"] = self._event_id
        # extra fields (e.g. body_complete/streamed/truncated) are additive; wal readers ignore unknown fields
        for k, v in self._extra.items():
            out[k] = v
        return super()._append(out)

    def write_request(self, *, event_id: str | None = None, **kw: Any) -> int:  # type: ignore[override]
        prev = self._event_id
        self._event_id = event_id
        try:
            return super().write_request(**kw)
        finally:
            self._event_id = prev

    def write_response(  # type: ignore[override]
        self, *, event_id: str | None = None, extra: dict[str, Any] | None = None, **kw: Any
    ) -> int:
        prev_id = self._event_id
        prev_extra = self._extra
        self._event_id = event_id
        self._extra = dict(extra or {})
        try:
            return super().write_response(**kw)
        finally:
            self._event_id = prev_id
            self._extra = prev_extra


# --------------------------------------------------------------------------- #
# pending requests
# --------------------------------------------------------------------------- #

@dataclass
class _Pending:
    seq: int
    event_id: str
    kind: str
    started_monotonic: float
    # ---- streaming state ----
    streaming_active: bool = False
    streamed: bool = False
    finalized: bool = False
    truncated: bool = False
    chunks: list[bytes] = field(default_factory=list)
    buffered_len: int = 0
    resp_ref: Any = None
    saw_end_chunk: bool = False

    def append_chunk(self, data: bytes, cap: int) -> None:
        if not data:
            return
        self.streamed = True
        if self.buffered_len >= cap:
            self.truncated = True
            return
        room = cap - self.buffered_len
        if len(data) > room:
            self.chunks.append(data[:room])
            self.buffered_len += room
            self.truncated = True
        else:
            self.chunks.append(data)
            self.buffered_len += len(data)

    def buffered_bytes(self) -> bytes:
        return b"".join(self.chunks)


# --------------------------------------------------------------------------- #
# safe accessors
# --------------------------------------------------------------------------- #

def _event_id(flow: Any) -> str:
    """Stable per-flow id across request/response/error hooks.

    mitmproxy flows have ``id``. For duck-typed flows without one, store the
    generated id on the flow so the response hook cannot lose the pairing.
    """
    fid = getattr(flow, "id", None)
    if fid:
        return str(fid)
    eid = getattr(flow, "_cassetteagent_event_id", None)
    if eid:
        return str(eid)
    eid = uuid.uuid4().hex
    try:
        setattr(flow, "_cassetteagent_event_id", eid)
    except Exception:
        pass
    return eid


def _method(req: Any) -> str:
    m = getattr(req, "method", None)
    return str(m) if m else "GET"


def _url(req: Any) -> str:
    return (getattr(req, "pretty_url", None) or getattr(req, "url", None) or "").strip()


def _host(req: Any, url: str) -> str:
    h = getattr(req, "host", None) or getattr(req, "pretty_host", None)
    if h:
        return _to_str(h)
    try:
        return urlparse(url).hostname or ""
    except Exception:
        return ""


def _content(msg: Any) -> bytes | None:
    if msg is None:
        return None
    for attr in ("raw_content", "content"):
        try:
            val = getattr(msg, attr, None)
        except Exception:
            val = None
        if val is not None:
            try:
                return bytes(val)
            except Exception:
                try:
                    return _to_str(val).encode("latin-1")
                except Exception:
                    return None
    return None


def _as_bytes(chunk: Any) -> bytes:
    if chunk is None:
        return b""
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, (bytearray, memoryview)):
        return bytes(chunk)
    try:
        return _to_str(chunk).encode("latin-1")
    except Exception:
        return b""


def _header_get(headers: Any, name: str) -> str:
    target = name.lower()
    for k, v in _header_items(headers):
        if k.lower() == target:
            return v
    return ""


def _is_streaming_response(resp: Any) -> bool:
    """Detect a streaming response. NOT flow.response.stream=True; we attach our own callable.

    Activate ONLY on `text/event-stream` (SSE). **`transfer-encoding: chunked` does NOT trigger**:
    ordinary chunked JSON is not a streaming response; it stays on the unchanged non-streaming path.
    """
    ct = _header_get(getattr(resp, "headers", None), "content-type").lower()
    return "event-stream" in ct or "text/event-stream" in ct


def _content_encoding(resp: Any) -> str:
    """`content-encoding` (e.g. gzip/br/deflate/identity); '' if absent. Stored; raw bytes preserved."""
    return _header_get(getattr(resp, "headers", None), "content-encoding").strip().lower()


def _is_encoded(resp: Any) -> bool:
    enc = _content_encoding(resp)
    return enc not in ("", "identity")


def _parse_sse(body: bytes) -> list[dict[str, Any]]:
    """Best-effort SSE event parsing; raw bytes are preserved separately. Returns [] if not SSE."""
    try:
        text = body.decode("utf-8", errors="replace")
    except Exception:
        return []
    events: list[dict[str, Any]] = []
    for block in re.split(r"\r\n\r\n|\n\n|\r\r", text):
        block = block.strip("\r\n")
        if not block:
            continue
        ev: dict[str, Any] = {}
        data_lines: list[str] = []
        for line in re.split(r"\r\n|\n|\r", block):
            if line == "" or line.startswith(":"):
                continue
            if ":" in line:
                field_name, _, value = line.partition(":")
                value = value.lstrip(" ")
            else:
                field_name, value = line, ""
            if field_name == "data":
                data_lines.append(value)
            elif field_name in ("event", "id", "retry"):
                ev[field_name] = value
        if data_lines:
            ev["data"] = "\n".join(data_lines)
        if ev:
            events.append(ev)
    return events


def _status(resp: Any) -> int | None:
    code = getattr(resp, "status_code", None)
    if code is None:
        code = getattr(resp, "status", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _err_msg(err: Any) -> str:
    if err is None:
        return ""
    return _to_str(getattr(err, "msg", None) or getattr(err, "message", None) or err)


# --------------------------------------------------------------------------- #
# mitmproxy addon
# --------------------------------------------------------------------------- #

class CassetteAgentRecorder:
    """mitmproxy addon recording HTTP exchanges into a WAL."""

    def __init__(
        self,
        wal_path: str | os.PathLike[str],
        *,
        run_id: str | None = None,
        allowed_hosts: Iterable[str] | None = None,
        allow_all_hosts: bool = False,
        sensitive_headers: Iterable[str] | None = None,
        redacted_value: str = DEFAULT_REDACTED_VALUE,
        kind: str | None = None,
        max_buffered_bytes: int = 16 * 1024 * 1024,
    ):
        self.wal_path = os.fspath(wal_path)
        self.wal = _EventWalWriter(self.wal_path, run_id=run_id,
                                    sensitive_headers=(frozenset(s.lower() for s in sensitive_headers) if sensitive_headers is not None else DEFAULT_SENSITIVE_HEADERS),
                                    redacted_value=redacted_value)
        self.allowed_hosts: frozenset[str] = frozenset(
            h.strip() for h in (allowed_hosts or []) if h and h.strip()
        )
        self.allow_all_hosts = allow_all_hosts
        self.sensitive_headers: frozenset[str] = (
            frozenset(s.lower() for s in sensitive_headers) if sensitive_headers is not None
            else DEFAULT_SENSITIVE_HEADERS
        )
        self.redacted_value = redacted_value
        self.kind_override = kind
        self.max_buffered_bytes = max_buffered_bytes
        self._pending: dict[str, _Pending] = {}
        self.errors: list[tuple[str, str]] = []

    # -- helpers --
    def _host_allowed(self, host: str) -> bool:
        if self.allow_all_hosts:
            return True
        h = (host or "").lower().strip().rstrip(".")
        if not h:
            return False
        if not self.allowed_hosts:
            return False  # nothing recorded unless explicitly allowed
        for pat in self.allowed_hosts:
            p = pat.lower().strip().rstrip(".")
            if p == "*":
                return True
            if p.startswith("*."):
                suffix = p[1:]  # ".example.com"
                if h.endswith(suffix) or h == p[2:]:
                    return True
                continue
            if h == p:
                return True
        return False

    def _redact(self, headers: Any) -> list[tuple[str, str]]:
        return redact_headers(headers, sensitive_headers=self.sensitive_headers, redacted_value=self.redacted_value)

    # -- state --
    def pending_count(self) -> int:
        return len(self._pending)

    def recorded_pending_event_ids(self) -> list[str]:
        return list(self._pending)

    # -- mitmproxy hooks --
    def request(self, flow: Any) -> None:
        """Append request line immediately (request-first). Safe; never crashes the proxy."""
        try:
            req = flow.request
            if _is_synthetic_circuit(getattr(flow, "response", None)):
                return  # synthetic circuit response: not recorded in WAL
            url = _url(req)
            host = _host(req, url)
            if not self._host_allowed(host):
                return  # unrelated traffic: not recorded
            event_id = _event_id(flow)
            kind = self.kind_override or classify_kind(url)
            started = time.monotonic()
            seq = self.wal.write_request(
                kind=kind,
                method=_method(req),
                url=url,
                headers=self._redact(getattr(req, "headers", None)),
                body=_content(req),
                event_id=event_id,
            )
            self._pending[event_id] = _Pending(seq=seq, event_id=event_id, kind=kind, started_monotonic=started)
        except Exception as e:  # recording must never break the proxy
            self.errors.append(("request", repr(e)))

    def responseheaders(self, flow: Any) -> None:
        """mitmproxy hook (before body). Attach a streaming callable for streaming responses.

        NOT `flow.response.stream = True`. We set `flow.response.stream = <callable>`; mitmproxy
        calls it with each `bytes` chunk; it must return bytes to forward. `b""` marks end-of-stream.
        Non-streaming responses are left untouched.
        """
        try:
            event_id = _event_id(flow)
            pending = self._pending.get(event_id)
            if pending is None:
                return
            resp = getattr(flow, "response", None)
            if resp is None:
                return
            if not _is_streaming_response(resp):
                return  # non-streaming: unchanged behaviour in `response`
            pending.streaming_active = True
            pending.streamed = True
            pending.resp_ref = resp

            def _stream_chunk(chunk: bytes, _eid: str = event_id) -> bytes:
                return self._on_stream_chunk(_eid, chunk)

            resp.stream = _stream_chunk  # callable, not boolean True
        except Exception as e:
            self.errors.append(("responseheaders", repr(e)))

    def _on_stream_chunk(self, event_id: str, chunk: Any) -> bytes:
        """Streaming callable. Accumulate raw bytes; `b""` = end; ALWAYS return chunk unchanged."""
        original = chunk
        try:
            pending = self._pending.get(event_id)
            if pending is not None:
                data = _as_bytes(chunk)
                if data == b"":  # mitmproxy end-of-stream signal
                    pending.saw_end_chunk = True
                    self._finalize_stream(event_id, complete=True)
                else:
                    pending.append_chunk(data, self.max_buffered_bytes)
        except Exception as e:
            self.errors.append(("stream", repr(e)))
        return original  # never break streaming; forward unchanged

    def _finalize_stream(
        self, event_id: str, *, complete: bool, error: WalError | None = None, resp: Any = None
    ) -> None:
        """Append ONE response line for a streamed response. Re-entrancy safe; no duplicate."""
        pending = self._pending.get(event_id)
        if pending is None or pending.finalized:
            return
        pending.finalized = True  # set before write; later response/error no-op
        if resp is None:
            resp = pending.resp_ref
        _strip_circuit_header(resp)
        body = pending.buffered_bytes()
        duration_ms = (time.monotonic() - pending.started_monotonic) * 1000.0
        extra: dict[str, Any] = {
            "streamed": True,
            "body_complete": complete,
            "truncated": pending.truncated,
            "chunks": len(pending.chunks),
            "body_bytes_captured": pending.buffered_len,
            "end_chunk_seen": pending.saw_end_chunk,   # saw explicit b"" end chunk
            "content_encoding": _content_encoding(resp),  # e.g. gzip/br/deflate/identity/''
        }
        # SSE: raw bytes preserved; optional parsed events; **skip parsing encoded/compressed body**
        is_sse = "event-stream" in _header_get(getattr(resp, "headers", None), "content-type").lower()
        if is_sse:
            extra["sse"] = True
            if not _is_encoded(resp):
                extra["sse_events"] = _parse_sse(body)
            else:
                extra["sse_events"] = []   # don't parse kachra on compressed bytes
        self.wal.write_response(
            parent_seq=pending.seq,
            event_id=event_id,
            kind=pending.kind,
            status=_status(resp),
            headers=self._redact(getattr(resp, "headers", None)),
            body=body,                      # accumulated raw bytes, encoded ONCE
            duration_ms=duration_ms,
            error=error,
            extra=extra,
        )
        self._pending.pop(event_id, None)

    def response(self, flow: Any) -> None:
        """Append matching response line sharing the same `event_id`. Safe no-op if no pending request."""
        try:
            event_id = _event_id(flow)
            pending = self._pending.get(event_id)
            if pending is None:
                return  # response without a recorded request (or unrelated/interrupted): no-op
            if _is_synthetic_circuit(getattr(flow, "response", None)):
                self._pending.pop(event_id, None)  # synthetic circuit 503: not recorded in WAL
                return
            if pending.finalized:
                self._pending.pop(event_id, None)  # streamed & already finalized in stream callable
                return
            if pending.streaming_active:
                # streamed flow; `resp.content` is empty. finalize from accumulated buffer; no duplicate.
                self._finalize_stream(event_id, complete=True, resp=getattr(flow, "response", None))
                return
            # ---- non-streaming (unchanged) ----
            self._pending.pop(event_id, None)
            resp = getattr(flow, "response", None)
            _strip_circuit_header(resp)
            duration_ms = (time.monotonic() - pending.started_monotonic) * 1000.0
            if resp is None:
                self.wal.write_response(
                    parent_seq=pending.seq, event_id=event_id, kind=pending.kind,
                    response=None,
                    error=WalError(type="no_response", message="response hook fired with no response object"),
                    duration_ms=duration_ms,
                )
                return
            err = _flow_error(flow)
            self.wal.write_response(
                parent_seq=pending.seq,
                event_id=event_id,
                kind=pending.kind,
                status=_status(resp),
                headers=self._redact(getattr(resp, "headers", None)),
                body=_content(resp),
                duration_ms=duration_ms,
                error=err,
            )
        except Exception as e:
            self.errors.append(("response", repr(e)))

    def error(self, flow: Any) -> None:
        """mitmproxy error hook: append a recorded error response. Safe; never crashes the proxy."""
        try:
            event_id = _event_id(flow)
            pending = self._pending.get(event_id)
            if pending is None:
                return  # error without a recorded request: no-op
            message = _err_msg(getattr(flow, "error", None)) or "proxy error"
            wal_error = WalError(type="proxy_error", message=message)
            if pending.streaming_active:
                # interrupted stream: partial buffer, body_complete=false, no duplicate
                self._finalize_stream(
                    event_id, complete=False, error=wal_error,
                    resp=getattr(flow, "response", None) or pending.resp_ref,
                )
                return
            self._pending.pop(event_id, None)
            duration_ms = (time.monotonic() - pending.started_monotonic) * 1000.0
            self.wal.write_response(
                parent_seq=pending.seq,
                event_id=event_id,
                kind=pending.kind,
                response=None,
                error=wal_error,
                duration_ms=duration_ms,
            )
        except Exception as e:
            self.errors.append(("error", repr(e)))

    def done(self) -> None:
        try:
            self.wal.close()
        except Exception as e:
            self.errors.append(("done", repr(e)))

    # convenience
    def close(self) -> None:
        self.done()


def _flow_error(flow: Any) -> WalError | None:
    err = getattr(flow, "error", None)
    if err is None:
        return None
    return WalError(type="proxy_error", message=_err_msg(err) or "proxy error")


# --------------------------------------------------------------------------- #
# mitmproxy loading
# --------------------------------------------------------------------------- #

addons: list[Any] = []


_LEGACY_ENV_PREFIXES = ("AGENTCASSETTE_", "TRACEFORGE_")


def _env(name: str, default: str | None = None) -> str | None:
    """Read CASSETTEAGENT_<name>, falling back to deprecated AGENTCASSETTE_/TRACEFORGE_ names."""
    value = os.environ.get("CASSETTEAGENT_" + name)
    if value is None:
        for prefix in _LEGACY_ENV_PREFIXES:
            legacy = os.environ.get(prefix + name)
            if legacy is not None:
                import warnings
                warnings.warn(f"{prefix}{name} is deprecated; use CASSETTEAGENT_{name}",
                              DeprecationWarning, stacklevel=2)
                return legacy
    return default if value is None else value


def load(loader: Any) -> None:
    """mitmproxy entry point. Configure via env:
    CASSETTEAGENT_WAL, CASSETTEAGENT_RUN_ID, CASSETTEAGENT_ALLOWED_HOSTS (csv),
    CASSETTEAGENT_ALLOW_ALL_HOSTS, CASSETTEAGENT_KIND, CASSETTEAGENT_REDACTED_VALUE.
    Legacy AGENTCASSETTE_* and TRACEFORGE_* names remain as deprecated fallbacks.
    """
    wal_path = _env("WAL", "cassetteagent.wal")
    run_id = _env("RUN_ID") or None
    allowed_env = (_env("ALLOWED_HOSTS", "") or "").strip()
    allowed_hosts = [h.strip() for h in allowed_env.split(",") if h.strip()] if allowed_env else []
    allow_all = (_env("ALLOW_ALL_HOSTS", "") or "").lower() in ("1", "true", "yes", "on")
    kind = _env("KIND") or None
    redacted_value = _env("REDACTED_VALUE", DEFAULT_REDACTED_VALUE)
    addons.append(CassetteAgentRecorder(
        wal_path,
        run_id=run_id,
        allowed_hosts=allowed_hosts,
        allow_all_hosts=allow_all,
        kind=kind,
        redacted_value=redacted_value,
    ))


# running directly under `mitmdump -s proxy.py`, mitmproxy uses `load` + `addons`


CIRCUIT_HEADER = "X-CassetteAgent-Circuit"


def _is_synthetic_circuit(resp: Any) -> bool:
    """True only for a circuit response created by this process (in-process marker).

    503 + ``X-CassetteAgent-Circuit`` alone is NOT trusted: upstream can spoof it.
    """
    return resp is not None and bool(getattr(resp, "_cassetteagent_synthetic_circuit", False))


def _strip_circuit_header(resp: Any) -> None:
    """Remove `X-CassetteAgent-Circuit` from an upstream response (never from our synthetic)."""
    if resp is None or getattr(resp, "_cassetteagent_synthetic_circuit", False):
        return
    headers = getattr(resp, "headers", None)
    if not headers:
        return
    for key in (CIRCUIT_HEADER, CIRCUIT_HEADER.lower()):
        try:
            del headers[key]
        except (KeyError, TypeError, AttributeError):
            pass
    try:
        headers.remove(CIRCUIT_HEADER)
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
