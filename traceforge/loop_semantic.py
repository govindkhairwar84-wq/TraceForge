"""Opt-in semantic error-loop detection over recorded WAL calls.

Only the RESPONSE error text of failing calls is inspected (status >= 400 or a
recorded error). Request bodies are never read. Text is normalized (UUIDs,
timestamps and digits removed) and compared with token-set Jaccard similarity.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .wal import WalCall

_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_DIGITS_RE = re.compile(r"\d+")
_SPACE_RE = re.compile(r"\s+")


def _error_text(call: WalCall) -> str | None:
    """Response error text for a failing call; None for non-failing calls.

    Never reads ``call.request.request.body``.
    """
    rec = call.response
    if rec is None:
        return None
    if rec.error is not None:
        return rec.error.message or rec.error.type or ""
    inner = rec.response
    if inner is None:
        return None
    if inner.status is not None and inner.status >= 400:
        return inner.body or ""
    return None


def _normalize(text: str) -> str:
    s = text.lower()
    s = _UUID_RE.sub("<uuid>", s)
    s = _TS_RE.sub("<ts>", s)
    s = _DIGITS_RE.sub("<n>", s)
    return _SPACE_RE.sub(" ", s).strip()


def _tokens(text: str) -> set[str]:
    return set(_normalize(text).split())


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_error_loop(calls: Iterable[WalCall], repeat: int = 5,
                      min_similarity: float = 0.9) -> int | None:
    """Return index of the ``repeat``-th consecutive similar failing error, else None.

    A non-failing call, an empty error text, or a dissimilar failing error resets
    the streak.
    """
    if repeat < 1:
        raise ValueError(f"repeat must be >= 1, got {repeat}")
    if not 0.0 <= min_similarity <= 1.0:
        raise ValueError(f"min_similarity must be in [0,1], got {min_similarity}")
    last: set[str] | None = None
    count = 0
    for i, call in enumerate(calls):
        text = _error_text(call)
        toks = _tokens(text) if text is not None else set()
        if not toks:
            last = None
            count = 0
            continue
        if last is not None and _jaccard(last, toks) >= min_similarity:
            count += 1
        else:
            count = 1
        last = toks
        if count >= repeat:
            return i
    return None
