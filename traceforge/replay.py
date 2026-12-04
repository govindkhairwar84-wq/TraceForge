"""Deterministic offline replay over a recorded WAL.

Component 1, replay half. Loads request/response pairs via the existing
:mod:`traceforge.wal` APIs (``load_calls`` / ``pair_calls``), matches incoming
requests by :func:`traceforge.wal.match_key`, serves recorded responses
**deterministically in sequence order**, raises :class:`ReplayMiss` for
unmatched requests, replays recorded error responses faithfully, and
**never silently skips duplicate requests**.

No proxy here; no network; pure in-memory replay.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

from .wal import (
    WalCall,
    WalError,
    WalRecord,
    WalRequestRecord,
    WalResponse,
    WalResponseRecord,
    encode_body,
    load_calls,
    match_key,
    pair_calls,
    sha256_hex,
)

REASON_NO_RECORDED_MATCH = "no_recorded_match"
REASON_EXHAUSTED = "exhausted"


class ReplayMiss(Exception):
    """Incoming request has no (remaining) recorded response in the WAL."""

    def __init__(self, key: str, reason: str, message: str | None = None):
        self.key = key
        # also expose as `match_key` for callers; does not shadow the helper
        self.match_key = key
        self.reason = reason
        super().__init__(message or f"replay miss ({reason}): {key!r}")


class RecordedError(Exception):
    """A recorded response carried an error. Replayed faithfully; distinct from ReplayMiss."""

    def __init__(self, key: str, error: WalError | None, response: WalResponse | None,
                 request_seq: int, response_seq: int):
        self.key = key
        self.match_key = key
        self.error = error
        self.response = response
        self.request_seq = request_seq
        self.response_seq = response_seq
        etype = error.type if error else "error"
        emsg = error.message if error else ""
        super().__init__(f"recorded error ({etype}) for {key!r}: {emsg}")


@dataclass(frozen=True)
class ReplayedResponse:
    """Normalized view of one recorded response served for an incoming request."""

    key: str
    kind: str
    status: int | None
    headers: dict[str, str]
    body: str | None
    body_encoding: str
    body_sha256: str | None
    duration_ms: float | None
    error: WalError | None
    response_present: bool
    request_seq: int
    response_seq: int
    request: WalRequestRecord
    recorded: WalResponseRecord

    @property
    def has_error(self) -> bool:
        return self.error is not None

    def body_bytes(self) -> bytes | None:
        """Raw response body bytes (decode base64 / re-encode utf-8). ``None`` if no body."""
        if self.body is None:
            return None
        if self.body_encoding == "base64":
            return base64.b64decode(self.body)
        return self.body.encode("utf-8")


def _is_incomplete_response(rec: WalResponseRecord) -> bool:
    """A recorded response that must NOT be replayed.

    Recorded **errors** (``response=null`` + ``error``) are replayable; but **incomplete streams**
    are not: ``body_complete is False`` or ``truncated is True``.
    """
    if rec.body_complete is False:
        return True
    if rec.truncated is True:
        return True
    return False


# canonical sha for "no body / empty body": None, "" and sha256(b"") are all equivalent.
EMPTY_SHA = sha256_hex(b"")


def _canon_body_sha(s: str | None) -> str:
    """Canonicalize body sha256: None, "" and sha256-of-empty -> "" (match_key unchanged)."""
    return "" if s in (None, "", EMPTY_SHA) else s


def _recorded_key(call: WalCall) -> str:
    r = call.request.request
    return match_key(r.method, r.url, _canon_body_sha(r.body_sha256))


def _incoming_key(method: str, url: str, body: Any, body_sha256: str | None) -> str:
    if body_sha256 is None:
        _, _, body_sha256 = encode_body(body)
    return match_key(method, url, _canon_body_sha(body_sha256))


class Replayer:
    """Deterministic offline replayer built from recorded WAL request/response pairs."""

    def __init__(self, calls: Iterable[WalCall]):
        self._calls: list[WalCall] = list(calls)
        self._by_key: dict[str, list[WalCall]] = {}
        self._incomplete: list[WalCall] = []  # request logged, no response line -> not replayable
        for call in self._calls:
            if call.response is None:
                self._incomplete.append(call)  # request with no response line: not replayable
                continue
            if _is_incomplete_response(call.response):
                self._incomplete.append(call)  # incomplete stream: not served
                continue
            self._by_key.setdefault(_recorded_key(call), []).append(call)
        # deterministic: recorded seq order within each key
        for key in self._by_key:
            self._by_key[key].sort(key=lambda c: c.request.seq)
        self._cursor: dict[str, int] = {}

    # ------------------------------------------------------------------ #
    # constructors — load via existing WAL APIs
    # ------------------------------------------------------------------ #
    @classmethod
    def from_wal(cls, path: str) -> "Replayer":
        """Load request-response pairs from a `.wal` file via `wal.load_calls`."""
        return cls(load_calls(path))

    @classmethod
    def from_records(cls, records: Iterable[WalRecord]) -> "Replayer":
        """Build from raw WAL records via `wal.pair_calls`."""
        return cls(pair_calls(records))

    @classmethod
    def from_calls(cls, calls: Iterable[WalCall]) -> "Replayer":
        return cls(calls)

    # ------------------------------------------------------------------ #
    # matching key
    # ------------------------------------------------------------------ #
    def key_for(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None) -> str:
        """The `match_key` for an incoming request (digest computed unless `body_sha256` given)."""
        return _incoming_key(method, url, body, body_sha256)

    # ------------------------------------------------------------------ #
    # core
    # ------------------------------------------------------------------ #
    def _bucket(self, key: str) -> list[WalCall]:
        return self._by_key.get(key, [])

    def _next(self, method: str, url: str, body: Any, body_sha256: str | None) -> WalCall:
        key = _incoming_key(method, url, body, body_sha256)
        bucket = self._bucket(key)
        idx = self._cursor.get(key, 0)
        if not bucket:
            raise ReplayMiss(key, REASON_NO_RECORDED_MATCH,
                             f"no recorded response for request: {key!r}")
        if idx >= len(bucket):
            raise ReplayMiss(key, REASON_EXHAUSTED,
                             f"recorded responses exhausted ({len(bucket)} recorded): {key!r}")
        call = bucket[idx]
        self._cursor[key] = idx + 1
        return call

    def _to_replayed(self, call: WalCall) -> ReplayedResponse:
        assert call.response is not None
        rec = call.response
        inner = rec.response
        key = _recorded_key(call)
        return ReplayedResponse(
            key=key,
            kind=rec.kind,
            status=inner.status if inner is not None else None,
            headers=dict(inner.headers) if inner is not None else {},
            body=inner.body if inner is not None else None,
            body_encoding=inner.body_encoding if inner is not None else "utf-8",
            body_sha256=inner.body_sha256 if inner is not None else None,
            duration_ms=rec.duration_ms,
            error=rec.error,
            response_present=inner is not None,
            request_seq=call.request.seq,
            response_seq=rec.seq,
            request=call.request,
            recorded=rec,
        )

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    def match(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None) -> WalResponseRecord:
        """Match incoming request by `match_key`, consume one recorded response, return the raw `WalResponseRecord`.

        Raises ReplayMiss if unmatched/exhausted. Recorded error responses are returned, not raised.
        """
        call = self._next(method, url, body, body_sha256)
        assert call.response is not None
        return call.response

    def replay(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None) -> ReplayedResponse:
        """Match + serve one recorded response as a normalized `ReplayedResponse`. Raises ReplayMiss."""
        return self._to_replayed(self._next(method, url, body, body_sha256))

    def replay_or_raise(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None) -> ReplayedResponse:
        """Like `replay`, but recorded error responses raise `RecordedError` (ReplayMiss still raised for misses)."""
        rp = self.replay(method, url, body, body_sha256=body_sha256)
        if rp.has_error or not rp.response_present:
            raise RecordedError(rp.key, rp.error, rp.recorded.response, rp.request_seq, rp.response_seq)
        return rp

    def peek(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None) -> ReplayedResponse | None:
        """Non-consuming lookup of the next recorded response for an incoming request. `None` if no match."""
        key = _incoming_key(method, url, body, body_sha256)
        bucket = self._bucket(key)
        idx = self._cursor.get(key, 0)
        if not bucket or idx >= len(bucket):
            return None
        return self._to_replayed(bucket[idx])

    # ------------------------------------------------------------------ #
    # cursor state
    # ------------------------------------------------------------------ #
    def cursor(self, key: str) -> int:
        """Number of recorded responses already consumed for `key`."""
        return self._cursor.get(key, 0)

    def cursors(self) -> dict[str, int]:
        return dict(self._cursor)

    def recorded_count(self, key: str) -> int:
        return len(self._bucket(key))

    def remaining(self, key: str) -> int:
        return max(0, len(self._bucket(key)) - self._cursor.get(key, 0))

    def is_exhausted(self, key: str) -> bool:
        return self.remaining(key) == 0

    def keys(self) -> list[str]:
        """All replayable match keys, in recorded (seq) order of first occurrence."""
        seen: list[str] = []
        for call in self._calls:
            if call.response is None:
                continue
            k = _recorded_key(call)
            if k not in seen:
                seen.append(k)
        return seen

    def total_recorded(self) -> int:
        return sum(len(v) for v in self._by_key.values())

    def total_replayed(self) -> int:
        """Total recorded responses currently consumed across all keys (= sum of cursors)."""
        return sum(self._cursor.values())

    def total_remaining(self) -> int:
        return sum(self.remaining(k) for k in self._by_key)

    def incomplete_calls(self) -> list[WalCall]:
        """Recorded requests with no response line (not replayable; never silently dropped)."""
        return list(self._incomplete)

    def reset(self, key: str | None = None) -> None:
        """Reset replay cursor for one key, or all keys (recorded responses can be served again)."""
        if key is None:
            self._cursor.clear()
        else:
            self._cursor.pop(key, None)


def replay(path: str) -> Replayer:
    """Convenience: build a `Replayer` from a `.wal` file."""
    return Replayer.from_wal(path)


# --------------------------------------------------------------------------- #
# C2 design support: conservative match normalization (additive; match_key unchanged)
# --------------------------------------------------------------------------- #

_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_ISO8601_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_TMPPATH_RE = re.compile(r"(/tmp/|/var/folders/|tmp[_-])[^\s\"']+")

# fields we never auto-ignore; only explicit ignore_fields removes anything
NEVER_IGNORE: frozenset[str] = frozenset({
    "model", "messages", "system", "tools", "role", "content", "temperature",
    "stream", "tool_choice", "max_tokens", "top_p", "n", "stop", "presence_penalty",
    "frequency_penalty", "functions", "function_call", "response_format",
})


def _norm_key_name(name: str) -> str:
    return name.lower().lstrip("$").replace("[", ".").replace("]", "")


def _drop_fields(value: Any, ignore_fields: tuple[str, ...], _path: str = "") -> Any:
    if not ignore_fields:
        return value
    ig = {_norm_key_name(f) for f in ignore_fields}
    ig_leaf = {p.split(".")[-1] for p in ig}
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = _norm_key_name(str(k))
            full = f"{_path}.{key}" if _path else key
            leaf = key
            if full in ig or key in ig or leaf in ig_leaf or full in ig_leaf:
                if leaf in NEVER_IGNORE or key in NEVER_IGNORE:
                    out[k] = _drop_fields(v, ignore_fields, full)  # never auto-ignore semantic fields
                else:
                    continue  # explicitly ignored
            else:
                out[k] = _drop_fields(v, ignore_fields, full)
        return out
    if isinstance(value, list):
        return [_drop_fields(x, ignore_fields, _path) for x in value]
    return value


def _apply_normalizer_str(s: str, kind: str) -> str:
    if kind == "uuid->X":
        return _UUID_RE.sub("X", s)
    if kind == "iso8601->X":
        return _ISO8601_RE.sub("X", s)
    if kind == "tmppath->X":
        return _TMPPATH_RE.sub("X", s)
    return s


def _walk_strings(value: Any, kind: str) -> Any:
    if isinstance(value, str):
        return _apply_normalizer_str(value, kind)
    if isinstance(value, dict):
        return {k: _walk_strings(v, kind) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk_strings(x, kind) for x in value]
    return value


def normalize_for_match(
    body: Any,
    *,
    ignore_fields: Iterable[str] = (),
    normalizers: Iterable[dict[str, Any]] = (),
) -> str | None:
    """Canonical body for matching. **Conservative**: nothing removed unless explicitly in `ignore_fields`;
    semantic fields are never auto-ignored; safe normalizers are opt-in. Non-JSON returned as-is."""
    if body is None:
        return None
    if isinstance(body, (bytes, bytearray)):
        raw = bytes(body)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1")  # binary: returned as-is, no JSON normalization
    elif isinstance(body, str):
        text = body
    else:
        text = json.dumps(body)  # dict/list/etc -> JSON (not Python repr)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text  # non-JSON: no normalization
    data = _drop_fields(data, tuple(ignore_fields))
    for norm in normalizers:
        kind = norm.get("kind")
        if kind in ("uuid->X", "iso8601->X", "tmppath->X"):
            data = _walk_strings(data, kind)
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def match_key_normalized(
    method: str,
    url: str,
    body: Any,
    *,
    ignore_fields: Iterable[str] = (),   # DEFAULT khaali; nothing normalized unless listed
    normalizers: Iterable[dict[str, Any]] = (),
) -> str:
    """C2 match key with conservative normalization. `match_key` (C1) is unchanged."""
    canon = normalize_for_match(body, ignore_fields=ignore_fields, normalizers=normalizers)
    digest = sha256_hex(canon.encode("utf-8")) if canon is not None else None
    return match_key(method, url, _canon_body_sha(digest))
