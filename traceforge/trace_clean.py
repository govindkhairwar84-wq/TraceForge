"""Incomplete-call policy helper. No new WAL format; no mutation; no network.

`split_incomplete(calls) -> (complete, dropped)`
- `complete`: calls `shrink.write_calls` would accept (original order).
- `dropped`: list of `(index, reason)`, `reason in {"no_response","body_incomplete","truncated"}` (original order).

**Same rule as `shrink.write_calls`**, reused via `shrink.is_incomplete_call` (== `shrink._is_incomplete_call`; not copied).
Recorded error (`response=null` + `error`) is NOT incomplete. Input is not mutated.

Reason priority (existing code order; do not change): `no_response` (no response line) →
`body_incomplete` (`body_complete is False`) → `truncated` (`truncated is True`) →
`no_response` (`response=null` without `error`). At most ONE reason per dropped call; if both
`body_complete is False` AND `truncated is True`, reason is **`body_incomplete`**.
"""
from __future__ import annotations

from typing import Iterable

from .shrink import is_incomplete_call  # reuse exact rule; no copy (alias of _is_incomplete_call)
from .wal import WalCall

REASON_NO_RESPONSE = "no_response"
REASON_BODY_INCOMPLETE = "body_incomplete"
REASON_TRUNCATED = "truncated"

DropReason = str  # "no_response" | "body_incomplete" | "truncated"


def _reason(call: WalCall) -> DropReason:
    """Label WHY a call is incomplete (after `_is_incomplete_call` has confirmed it)."""
    rec = call.response
    if rec is None:
        return REASON_NO_RESPONSE                     # no response line
    if rec.body_complete is False:
        return REASON_BODY_INCOMPLETE                 # streaming body not fully captured
    if rec.truncated is True:
        return REASON_TRUNCATED                       # memory cap; partial body
    return REASON_NO_RESPONSE                         # response=null without error


def split_incomplete(calls: Iterable[WalCall]) -> tuple[list[WalCall], list[tuple[int, DropReason]]]:
    """Split into (complete, dropped[(index, reason)]). Order preserved; input not mutated."""
    complete: list[WalCall] = []
    dropped: list[tuple[int, DropReason]] = []
    for index, call in enumerate(list(calls)):
        if is_incomplete_call(call):                 # rule shared with shrink.write_calls
            dropped.append((index, _reason(call)))
        else:
            complete.append(call)
    return complete, dropped
