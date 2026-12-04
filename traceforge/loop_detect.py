"""Pure loop detector over recorded WAL calls. No runtime freeze; no mutation; no network.

`detect_loop(calls, repeat=3) -> int | None`
Return 0-based index of the call on which a `(method, url, body_sha256)` identity that is
**failing** has occurred **consecutively** `repeat` times. Reset on any different call in between.
`None` if no such loop.

- `response=None` counts as **failing** only for a **complete recorded WAL**; live pending requests
  must NOT be counted as failing.
- Detects only **exact** repetition (`(method,url,body_sha256)` + consecutive); **not semantic loops.**

Failing = `status >= 400`, OR `response is None` (no response line / `response=null`), OR `error` present.
Fields read from `wal.WalCall` / `WalRequestRecord` / `WalResponseRecord` (see `grep class WalCall`).
"""
from __future__ import annotations

from typing import Iterable

from .wal import WalCall

from .replay import NEVER_IGNORE, match_key_normalized
from .fork import _raw_body

Identity = tuple[str, str, str]


def _identity(call: WalCall, ignore_fields: tuple[str, ...] = ()) -> Identity:
    req = call.request.request
    if not ignore_fields:
        return (req.method, req.url, req.body_sha256 or "")          # unchanged default
    # NEVER_IGNORE semantic fields cannot be ignored
    bad = set(ignore_fields) & NEVER_IGNORE
    if bad:
        raise ValueError(f"cannot ignore NEVER_IGNORE field(s): {sorted(bad)}")
    raw = _raw_body(req.body, req.body_encoding)
    key = match_key_normalized(req.method, req.url, raw, ignore_fields=tuple(ignore_fields))
    digest = key.rsplit(" ", 1)[-1]                                  # reuse match_key_normalized digest
    return (req.method, req.url, digest)


def _is_failing(call: WalCall) -> bool:
    rec = call.response
    if rec is None:
        return True                     # no response line
    if rec.error is not None:
        return True                     # recorded error
    inner = rec.response
    if inner is None:
        return True                     # response=null
    status = inner.status
    if status is not None and status >= 400:
        return True                     # HTTP error
    return False


def detect_loop(calls: Iterable[WalCall], repeat: int = 3, ignore_fields: Iterable[str] = ()) -> int | None:
    """Return index of `repeat`-th consecutive identical failing call, else None. `repeat` < 1 -> ValueError.

    `ignore_fields` (default khaali; unchanged default). When non-empty, identity uses
    `replay.match_key_normalized` digest (not raw `body_sha256`); NEVER_IGNORE -> ValueError.
    """
    if repeat < 1:
        raise ValueError(f"repeat must be >= 1, got {repeat}")
    ignore_fields = tuple(ignore_fields)
    if ignore_fields:
        bad = set(ignore_fields) & NEVER_IGNORE
        if bad:
            raise ValueError(f"cannot ignore NEVER_IGNORE field(s): {sorted(bad)}")
    last: Identity | None = None
    count = 0
    for i, call in enumerate(calls):
        if _is_failing(call):
            key = _identity(call, ignore_fields)
            if key == last:
                count += 1
            else:
                last = key
                count = 1
            if count >= repeat:
                return i
        else:
            last = None                 # any non-failing / different call resets
            count = 0
    return None
