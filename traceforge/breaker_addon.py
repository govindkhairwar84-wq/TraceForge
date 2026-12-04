"""C3 BreakerAddon: mitmproxy addon wrapping CircuitBreaker (new file; no change to proxy/breaker/wal).

Per-client state keyed by ``flow.client_conn.peername[0]``.
- ``request``: if this client is frozen, set a synthetic 503 (``X-TraceForge-Circuit: open``); never raises.
- ``response``/``error``: feed the completed call (built with existing WAL types) into this client's
  CircuitBreaker. Synthetic 503 (``X-TraceForge-Circuit``) responses are NOT fed.
- ``reset(client_key)``: unfreeze one client.
match_key / WAL schema unchanged.
"""
from __future__ import annotations

import itertools
from typing import Any

from .breaker import CircuitBreaker, CircuitOpen, TokenBurn
from .wal import (
    REQUEST_PHASE,
    RESPONSE_PHASE,
    WAL_VERSION,
    WalCall,
    WalError,
    WalRequest,
    WalRequestRecord,
    WalResponse,
    WalResponseRecord,
    _norm_headers,
    encode_body,
    sha256_hex,
)

CIRCUIT_HEADER = "X-TraceForge-Circuit"
SYNTHETIC_STATUS = 503
SYNTHETIC_BODY = b"circuit open"

_seq = itertools.count()


def _client_key(flow: Any) -> str:
    """Per-client key. mitmproxy: ``flow.client_conn.peername[0]``."""
    conn = getattr(flow, "client_conn", None)
    peer = getattr(conn, "peername", None)
    if peer:
        try:
            return str(peer[0])
        except (IndexError, KeyError, TypeError):
            pass
    cid = getattr(conn, "id", None)
    if cid:
        return str(cid)
    return "unknown"


def _req_body(flow_request: Any) -> bytes:
    raw = getattr(flow_request, "raw_content", None)
    if raw is None:
        raw = getattr(flow_request, "content", None)
    if raw is None:
        return b""
    return raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")


def _hdrs(h: Any) -> dict[str, str]:
    """Convert mitmproxy/dict headers to a plain str->str dict."""
    if not h:
        return {}
    out: dict[str, str] = {}
    try:
        it = h.items()
    except AttributeError:
        it = h
    for item in it:
        if not (isinstance(item, (tuple, list)) and len(item) >= 2):
            continue
        k, v = item[0], item[1]
        ks = k.decode("latin-1") if isinstance(k, (bytes, bytearray)) else str(k)
        vs = v.decode("latin-1") if isinstance(v, (bytes, bytearray)) else str(v)
        out[ks] = vs
    return out


def _is_synthetic(flow_response: Any) -> bool:
    if flow_response is None:
        return False
    if getattr(flow_response, "_traceforge_synthetic_circuit", False):
        return True
    status = getattr(flow_response, "status_code", None)
    if status != SYNTHETIC_STATUS:
        return False                      # upstream 200 + spoofed header is NOT synthetic
    headers = _hdrs(getattr(flow_response, "headers", None))
    for k, v in headers.items():
        if k.lower() == CIRCUIT_HEADER.lower() and v == "open":
            return True
    return False


def _make_synthetic() -> Any:
    headers = {CIRCUIT_HEADER: "open", "Content-Type": "text/plain"}
    try:
        from mitmproxy.http import Response  # type: ignore
        resp = Response.make(SYNTHETIC_STATUS, SYNTHETIC_BODY, headers)
        try:
            resp._traceforge_synthetic_circuit = True  # noqa: SLF001 - internal marker
        except Exception:
            pass
        return resp
    except Exception:
        class _Synthetic:
            def __init__(self, hdrs):
                self.status_code = SYNTHETIC_STATUS
                self.content = SYNTHETIC_BODY
                self.headers = hdrs
                self._traceforge_synthetic_circuit = True
        return _Synthetic(headers)


def _strip_spoofed_circuit_header(resp: Any) -> None:
    """Remove `X-TraceForge-Circuit` from an UPSTREAM response (not breaker-generated)."""
    if resp is None or getattr(resp, "_traceforge_synthetic_circuit", False):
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
        headers.remove(CIRCUIT_HEADER)  # mitmproxy Headers.remove
    except (KeyError, TypeError, AttributeError, ValueError):
        pass


def _request_record(flow: Any, seq: int) -> WalRequestRecord:
    req = flow.request
    raw = _req_body(req)
    text, enc, digest = encode_body(raw)
    return WalRequestRecord(
        seq=seq, ts="", run_id="", kind="http",
        request=WalRequest(method=str(getattr(req, "method", "GET")), url=str(getattr(req, "url", "")),
                           headers=_norm_headers(_hdrs(getattr(req, "headers", None))),
                           body=text, body_encoding=enc, body_sha256=digest),
        v=WAL_VERSION, phase=REQUEST_PHASE,
    )


class _ClientState:
    def __init__(self, ignore_fields=()) -> None:
        self.breaker = CircuitBreaker(ignore_fields=ignore_fields)
        self.calls: list[WalCall] = []
        self.seq = 0


class BreakerAddon:
    """mitmproxy addon. Order: put this addon first; it does not share state with TraceForgeRecorder."""

    def __init__(self, ignore_fields=()) -> None:
        self.ignore_fields = tuple(ignore_fields)
        self._state: dict[str, _ClientState] = {}

    def _st(self, key: str) -> _ClientState:
        if key not in self._state:
            self._state[key] = _ClientState(ignore_fields=self.ignore_fields)
        return self._state[key]

    def request(self, flow: Any) -> None:
        key = _client_key(flow)
        st = self._st(key)
        if st.breaker.frozen:
            flow.response = _make_synthetic()

    def response(self, flow: Any) -> None:
        resp = getattr(flow, "response", None)
        synthetic = _is_synthetic(resp) or getattr(resp, "_traceforge_synthetic_circuit", False)
        if synthetic:
            return  # never feed synthetic 503
        _strip_spoofed_circuit_header(resp)   # upstream cannot spoof breaker's header
        key = _client_key(flow)
        st = self._st(key)
        req_rec = _request_record(flow, st.seq)
        st.seq += 1
        inner = None
        if resp is not None:
            raw = getattr(resp, "raw_content", None)
            if raw is None:
                raw = getattr(resp, "content", None)
            if raw is None:
                raw = b""
            raw = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
            text, enc, digest = encode_body(raw)
            inner = WalResponse(status=getattr(resp, "status_code", None),
                                headers=_norm_headers(_hdrs(getattr(resp, "headers", None))),
                                body=text, body_encoding=enc, body_sha256=digest)
        rec = WalResponseRecord(seq=st.seq, ts="", run_id="", kind="http", parent_seq=req_rec.seq,
                                response=inner, v=WAL_VERSION, phase=RESPONSE_PHASE)
        st.seq += 1
        st.calls.append(WalCall(request=req_rec, response=rec))
        self._check(st)

    def error(self, flow: Any) -> None:
        key = _client_key(flow)
        st = self._st(key)
        req_rec = _request_record(flow, st.seq)
        st.seq += 1
        err = WalError(type=type(getattr(flow, "error", None)).__name__ or "error",
                       message=str(getattr(flow, "error", ""))[:200])
        rec = WalResponseRecord(seq=st.seq, ts="", run_id="", kind="http", parent_seq=req_rec.seq,
                                response=None, error=err, v=WAL_VERSION, phase=RESPONSE_PHASE)
        st.seq += 1
        st.calls.append(WalCall(request=req_rec, response=rec))
        self._check(st)

    def _check(self, st: _ClientState) -> None:
        try:
            st.breaker.check(st.calls)
        except (CircuitOpen, TokenBurn):
            st.breaker.frozen = True

    def reset(self, client_key: str) -> None:
        st = self._st(client_key)
        st.breaker.reset()
        st.calls.clear()
        st.seq = 0

    def frozen(self, client_key: str) -> bool:
        return self._st(client_key).breaker.frozen
