"""C2.2 Time-Travel Forking (minimal, offline). Reuses C1 WAL + C2.1 event_id/step + `match_key_normalized`.

Fork boundary N: recorded **1..N-1** ordered replay -> **step N (optionally edited)** -> after-N live.
This module implements the **offline ordered-prefix + Divergence + forked_from + RecordedError->connection
reset** part. **No live upstream; no workspace snapshot; original WAL immutable.** No WAL/Replay/Proxy change.

`forked_from` = `{wal_sha256, step, event_id, parent_seq}`; NOT a WAL header (v1 has none); sidecar +
in-band; `wal_sha256` verified. `Divergence` != `ReplayMiss`. `RecordedError` -> `ConnectionReset`.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable

from .replay import RecordedError, _canon_body_sha, normalize_for_match  # reuse
from .wal import match_key, sha256_hex
from .wal import WalCall, WalSchemaError, pair_calls, record_from_dict


class Divergence(Exception):
    """Recorded prefix order/key/occurrence/step mismatch. NOT ReplayMiss; never silently live."""


class ConnectionReset(Exception):
    """RecordedError replayed in a fork -> connection reset/close. NOT a fake HTTP response.

    The message is deliberately discarded: mitmproxy logs exception values, and the
    recorded error text may contain body or header content.
    """

    def __init__(self, message: str = ""):
        super().__init__(type(self).__name__)


# Fork boundary kind — NEVER silently mix.
BOUNDARY_COMPLETE_ORDINAL = "complete_ordinal"  # Nth *complete* call (1-based); incomplete can't shift it
BOUNDARY_SEQ = "seq"                             # raw WAL `seq` (request `seq`); exact
BOUNDARY_STEP = "step"                           # C2.1 `step` (request `step`); duplicate step -> Divergence
BOUNDARIES = (BOUNDARY_COMPLETE_ORDINAL, BOUNDARY_SEQ, BOUNDARY_STEP)


@dataclass(frozen=True)
class ForkedFrom:
    wal_sha256: str
    step: int
    event_id: str | None = None
    parent_seq: int | None = None
    boundary: str = BOUNDARY_COMPLETE_ORDINAL
    at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"wal_sha256": self.wal_sha256, "step": self.step,
                "event_id": self.event_id, "parent_seq": self.parent_seq,
                "boundary": self.boundary, "at": self.at}


def _load_calls_from_bytes(raw: bytes, source: str = "<wal>") -> list[WalCall]:
    """Parse schema-valid records + `pair_calls` from raw bytes (no second file read).

    Mirrors `wal.read_records` crash tolerance: a final line without a newline that is
    not valid JSON is treated as a partial tail and ignored; every other line is strict.
    """
    records = []
    lines = raw.decode("utf-8").splitlines(keepends=True)
    for lineno, line in enumerate(lines, start=1):
        s = line.strip()
        if not s:
            continue
        try:
            d = json.loads(s)
        except json.JSONDecodeError:
            if lineno == len(lines) and not line.endswith(("\n", "\r")):
                break
            raise
        records.append(record_from_dict(d, source=f"{source}:{lineno}"))
    return pair_calls(records)


def _key_normalized(method: str, url: str, body: Any, ignore_fields: Iterable[str], normalizers: Iterable[dict[str, Any]]) -> str:
    canon = normalize_for_match(body, ignore_fields=tuple(ignore_fields), normalizers=tuple(normalizers))
    digest = sha256_hex(canon.encode("utf-8")) if canon is not None else None
    return match_key(method, url, _canon_body_sha(digest))


def _req_key(call: WalCall, ignore_fields: Iterable[str], normalizers: Iterable[dict[str, Any]]) -> str:
    r = call.request.request
    body = _raw_body(r.body, r.body_encoding)
    return _key_normalized(r.method, r.url, body, ignore_fields=tuple(ignore_fields), normalizers=tuple(normalizers))


def _raw_body(body: str | None, body_encoding: str | None) -> bytes | None:
    if body is None:
        return None
    if body_encoding == "base64":
        import base64
        return base64.b64decode(body)
    return body.encode("utf-8")


def _validate_call(call: WalCall) -> None:
    """Consistently validate `seq`, `event_id`, `parent_seq`, `step`. `Divergence` on inconsistency."""
    req = call.request
    rec = call.response
    if req.seq < 0:
        raise Divergence(f"invalid request seq {req.seq}")
    if rec is None:
        return
    if rec.parent_seq != req.seq:
        raise Divergence(f"parent_seq mismatch: response.parent_seq={rec.parent_seq} != request.seq={req.seq}")
    if req.event_id is not None and rec.event_id is not None and req.event_id != rec.event_id:
        raise Divergence(f"event_id mismatch request={req.event_id!r} response={rec.event_id!r}")
    if req.step is not None and rec.step is not None and req.step != rec.step:
        raise Divergence(f"step mismatch request={req.step} response={rec.step}")


def _locate_boundary(calls: list[WalCall], at: int, boundary: str) -> int:
    """Return raw index in ordered `calls` of boundary N. `Divergence` on ambiguous/missing."""
    if boundary not in BOUNDARIES:
        raise Divergence(f"unknown boundary {boundary!r}; expected one of {BOUNDARIES}")
    if boundary == BOUNDARY_COMPLETE_ORDINAL:
        complete = [c for c in calls if not _incomplete(c)]
        if at < 1 or at > len(complete):
            raise Divergence(f"complete_ordinal N={at} out of range (complete={len(complete)})")
        target = complete[at - 1]
        return next(i for i, c in enumerate(calls) if c is target)
    if boundary == BOUNDARY_SEQ:
        matches = [i for i, c in enumerate(calls) if c.request.seq == at]
        if len(matches) != 1:
            raise Divergence(f"seq N={at} not uniquely found ({len(matches)} matches)")
        return matches[0]
    # BOUNDARY_STEP
    matches = [i for i, c in enumerate(calls) if c.request.step is not None and c.request.step == at]
    if len(matches) == 0:
        raise Divergence(f"step N={at} not found")
    if len(matches) > 1:
        raise Divergence(f"duplicate step N={at}: {len(matches)} requests share it")
    return matches[0]


def _incomplete(call: WalCall) -> bool:
    rec = call.response
    if rec is None:
        return True
    if rec.body_complete is False or rec.truncated is True:
        return True
    if rec.response is None and rec.error is None:
        return True
    return False


class ForkedReplayer:
    """Ordered recorded-prefix replay up to N-1; N editable; N+1 live (live not implemented here)."""

    def __init__(self, source_wal: str, *, at: int, edit: dict[str, Any] | None = None,
                 ignore_fields: Iterable[str] = (), normalizers: Iterable[dict[str, Any]] = (),
                 wal_sha256: str | None = None, boundary: str = BOUNDARY_COMPLETE_ORDINAL):
        self.source_wal = source_wal
        self.at = at
        self.boundary = boundary
        self.edit = edit
        self.ignore_fields = tuple(ignore_fields)
        self.normalizers = tuple(normalizers)
        # verify source WAL identity (original immutable); **read source bytes ONCE**
        try:
            with open(source_wal, "rb") as fh:
                raw = fh.read()
        except OSError as e:
            raise Divergence(f"cannot read source WAL {source_wal}: {e}") from e
        self.wal_sha256 = hashlib.sha256(raw).hexdigest()
        if wal_sha256 is not None and wal_sha256 != self.wal_sha256:
            raise Divergence(f"forked_from.wal_sha256 mismatch: {wal_sha256} != {self.wal_sha256}")
        if at < 1:
            raise Divergence(f"fork boundary N must be >=1, got {at}")
        # raw recorded order; incomplete retained ONLY for boundary placement; NOT silently mixed
        try:
            ordered_all = sorted(_load_calls_from_bytes(raw, source=source_wal), key=lambda c: c.request.seq)
        except WalSchemaError as e:
            raise Divergence(f"invalid WAL structure: {e}") from e
        except (json.JSONDecodeError, ValueError) as e:
            raise Divergence(f"invalid WAL JSON: {e}") from e
        for c in ordered_all:
            _validate_call(c)
        n_idx = _locate_boundary(ordered_all, at, boundary)            # raw index of N (not shifted by incomplete)
        # replayable prefix = complete calls strictly before N; incomplete can't shift boundary
        self._prefix: list[WalCall] = [c for c in ordered_all[:n_idx] if not _incomplete(c)]
        # request at N (recorded or edited); kept SEPARATE from recorded prefix
        self._n_call: WalCall | None = ordered_all[n_idx] if 0 <= n_idx < len(ordered_all) else None
        # ordered (key, occurrence) prefix index — deterministic
        self._ordered: list[tuple[str, int]] = []
        seen: dict[str, int] = {}
        for call in self._prefix:
            key = _req_key(call, self.ignore_fields, self.normalizers)
            occ = seen.get(key, 0)
            seen[key] = occ + 1
            self._ordered.append((key, occ))
        self._cursor = 0
        n_event = self._n_call.request.event_id if self._n_call else None
        n_parent = None
        if self._n_call is not None and self._n_call.response is not None:
            n_parent = self._n_call.response.parent_seq
        self.forked_from = ForkedFrom(wal_sha256=self.wal_sha256, step=at, event_id=n_event,
                                      parent_seq=n_parent, boundary=boundary, at=at)

    # ---- ordered prefix replay (1..N-1) ----
    def replay_prefix(self, method: str, url: str, body: Any = None, *, body_sha256: str | None = None,
                      event_id: str | None = None, step: int | None = None) -> WalCall:
        """Replay next recorded call in order. `(key,occurrence)`; step/event_id cross-check; Divergence."""
        if self._cursor >= len(self._ordered):
            raise Divergence(f"prefix exhausted at {self._cursor}; recorded prefix len {len(self._ordered)}")
        key_in = _key_normalized(method, url, body, ignore_fields=self.ignore_fields, normalizers=self.normalizers)
        expected_key, expected_occ = self._ordered[self._cursor]
        # compute current occurrence for incoming key within replayed prefix
        cur_occ = sum(1 for k, _ in self._ordered[: self._cursor] if k == key_in)
        if key_in != expected_key:
            raise Divergence(f"key mismatch at prefix[{self._cursor}]: {key_in!r} != {expected_key!r}")
        if cur_occ != expected_occ:
            raise Divergence(f"occurrence mismatch at prefix[{self._cursor}]: {cur_occ} != {expected_occ}")
        call = self._prefix[self._cursor]
        # step cross-check (only; not the matching key)
        if step is not None and call.request.step is not None and step != call.request.step:
            raise Divergence(f"step mismatch: {step} != {call.request.step}")
        if event_id is not None and call.request.event_id is not None and event_id != call.request.event_id:
            raise Divergence(f"event_id mismatch: {event_id} != {call.request.event_id}")
        self._cursor += 1
        # recorded error in prefix -> connection reset
        rec = call.response
        if rec is not None and rec.error is not None:
            raise ConnectionReset(f"recorded error at prefix[{self._cursor - 1}]: {rec.error.type}: {rec.error.message}")
        return call

    # ---- step N (edited request; NOT subject to Divergence on recorded prefix) ----
    def step_n_request(self) -> dict[str, Any]:
        """Return request to send live at N: `edit` merged over recorded N. `Divergence` checks prefix only."""
        base: dict[str, Any] = {}
        if self._n_call is not None:
            r = self._n_call.request.request
            base = {"method": r.method, "url": r.url, "headers": dict(r.headers),
                    "body": r.body, "body_encoding": r.body_encoding}
        merged = {**base, **(self.edit or {})}
        return merged

    def step_n_body_bytes(self) -> bytes | None:
        """Raw Step-N request body bytes, preserving recorded `body_encoding`.

        An edited body is used as-is: bytes stay bytes; str is UTF-8 unless the edit
        explicitly supplies ``body_encoding="base64"``.
        """
        edit = self.edit or {}
        if "body" in edit:
            body = edit["body"]
            if body is None:
                return None
            if isinstance(body, (bytes, bytearray, memoryview)):
                return bytes(body)
            if edit.get("body_encoding") == "base64":
                import base64
                return base64.b64decode(str(body))
            return str(body).encode("utf-8")
        if self._n_call is None:
            return None
        r = self._n_call.request.request
        return _raw_body(r.body, r.body_encoding)

    @property
    def prefix_len(self) -> int:
        return len(self._ordered)

    @property
    def cursor(self) -> int:
        return self._cursor


def fork(source_wal: str, at: int, *, edit: dict[str, Any] | None = None,
         ignore_fields: Iterable[str] = (), normalizers: Iterable[dict[str, Any]] = (),
         boundary: str = BOUNDARY_COMPLETE_ORDINAL) -> ForkedReplayer:
    """Convenience: build a `ForkedReplayer` at boundary N. `boundary` in `BOUNDARIES`."""
    return ForkedReplayer(source_wal, at=at, edit=edit, ignore_fields=ignore_fields,
                          normalizers=normalizers, boundary=boundary)
