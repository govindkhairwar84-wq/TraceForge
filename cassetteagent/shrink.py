"""ddmin shrinking for recorded WAL calls. Reuses `cassetteagent.ddmin.ddmin` + existing `WalWriter`.

No new WAL format; no WAL/proxy/replay modification; no network.

Honest limitation: base `wal.WalWriter` emits only schema-v1 fields. It **cannot** emit proxy-added
additive fields (`event_id`, `body_complete`, `truncated`, `streamed`, `chunks`, `content_encoding`,
`sse*`, `end_chunk_seen`, `forked_from`, ...), and it renumbers `seq`/`parent_seq`. Core request/
response fields round-trip. Sensitive headers are **redacted** before writing (`proxy.redact_headers`).
"""
from __future__ import annotations

import base64
from typing import Any, Callable, Iterable

from .ddmin import ddmin
from .proxy import redact_headers
from .wal import WalCall, WalResponse, WalWriter

Test = Callable[[list[WalCall]], bool]


def shrink_calls(calls: Iterable[WalCall], test: Test) -> tuple[list[WalCall], int]:
    """ddmin over recorded WAL calls. Returns (smallest failure-preserving calls, test_calls)."""
    return ddmin(list(calls), test)


def write_calls(calls: Iterable[WalCall], path: str) -> None:
    """Write calls to `path` using existing `wal.WalWriter` (schema v1; no new format); redacts sensitive headers.

    **Incomplete calls are rejected with `ValueError`** before anything is written (never silently
    written as "complete", never served later): `call.response is None`, `body_complete is False`,
    `truncated is True`, or `response=null` without a recorded `error`. Choice **(a)** over (b):
    `WalWriter` cannot emit `body_complete`/`truncated` and no new format/wal change is allowed.
    `response=null` + recorded `error` (recorded error) is NOT incomplete.
    """
    calls = list(calls)
    for call in calls:
        if _is_incomplete_call(call):
            raise ValueError(f"incomplete call not written: {call.request.request.url!r}")
    with WalWriter(path) as w:
        for call in calls:
            _write_call(w, call)


def _is_incomplete_call(call: WalCall) -> bool:
    """Incomplete: no response line; body_complete False; truncated True; response=null without error."""
    rec = call.response
    if rec is None:
        return True                       # no response line at all (can't carry recorded error)
    if rec.body_complete is False:
        return True                       # streaming body not fully captured
    if rec.truncated is True:
        return True                       # memory cap; recorded body partial
    if rec.response is None and rec.error is None:
        return True                       # response=null bina error -> incomplete
    return False                          # complete, OR recorded error (response=null + error)


# public alias for `_is_incomplete_call`; no logic change, no copy
is_incomplete_call = _is_incomplete_call


def _raw(body: str | None, body_encoding: str | None) -> bytes | None:
    if body is None:
        return None
    if body_encoding == "base64":
        return base64.b64decode(body)
    return body.encode("utf-8")


def _write_call(w: WalWriter, call: WalCall) -> None:
    req = call.request.request
    seq = w.write_request(
        kind=call.request.kind, method=req.method, url=req.url,
        headers=redact_headers(req.headers), body=_raw(req.body, req.body_encoding),
        step=call.request.step, ts=call.request.ts,
    )
    if call.response is not None:
        o = call.response
        inner = o.response
        w.write_response(
            parent_seq=seq, kind=o.kind,
            response=_response(inner) if inner is not None else None,
            duration_ms=o.duration_ms, error=o.error, step=o.step, ts=o.ts,
        )


def _response(inner: Any) -> WalResponse:
    return WalResponse(
        status=inner.status, headers=redact_headers(inner.headers),
        body=inner.body, body_encoding=inner.body_encoding, body_sha256=inner.body_sha256,
    )
