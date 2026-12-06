"""Versioned, append-only JSON Lines Write-Ahead Log (WAL).

Schema v1 — see docs/WAL.md.

**request-first / response-later**: a ``request`` line is appended (flushed + fsync'd)
*before* the call is sent; a ``response`` line is appended afterwards and references
its request via ``parent_seq``. Every line is self-contained JSON with ``"v": 1``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Union

from .redact import DEFAULT_REDACTED_VALUE, DEFAULT_SENSITIVE_HEADERS, redact_headers

WAL_VERSION = 1
REQUEST_PHASE = "request"
RESPONSE_PHASE = "response"
PHASES = (REQUEST_PHASE, RESPONSE_PHASE)
KINDS = ("llm", "tool", "http")

_BODY_ENCODINGS = ("utf-8", "base64")
_UNSET = object()


class WalSchemaError(ValueError):
    """Raised when a WAL line violates the schema."""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def new_run_id() -> str:
    return uuid.uuid4().hex


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_body(body: bytes | bytearray | memoryview | str | None) -> tuple[str | None, str, str | None]:
    """Return ``(text, body_encoding, sha256_hex_of_raw_bytes)``.

    UTF-8 text is stored as-is; binary bodies are base64-encoded. ``None`` -> ``(None, "utf-8", None)``.
    """
    if body is None:
        return None, "utf-8", None
    if isinstance(body, str):
        raw = body.encode("utf-8")
        return body, "utf-8", sha256_hex(raw)
    if isinstance(body, (bytes, bytearray, memoryview)):
        raw = bytes(body)
        try:
            return raw.decode("utf-8"), "utf-8", sha256_hex(raw)
        except UnicodeDecodeError:
            return base64.b64encode(raw).decode("ascii"), "base64", sha256_hex(raw)
    raise TypeError(f"unsupported body type: {type(body)!r}")


def match_key(method: str, url: str, body_sha256: str | None) -> str:
    """Offline replay matching key: ``METHOD url body_sha256``."""
    return f"{method.upper()} {url} {body_sha256 or ''}"


def _hdr_value(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("latin-1")
    return str(v)


def _norm_headers(headers: Any) -> dict[str, str]:
    if not headers:
        return {}
    out: dict[str, str] = {}
    items = headers.items() if isinstance(headers, dict) else headers
    for k, v in items:
        name = _hdr_value(k)
        value = _hdr_value(v)
        out[name] = value if name not in out else out[name] + ", " + value
    return out


def _validate_kind(kind: Any, source: str) -> str:
    if not isinstance(kind, str) or kind not in KINDS:
        raise WalSchemaError(f"{source}: unknown kind {kind!r}; expected one of {KINDS}")
    return kind


def _req_str(d: dict[str, Any], key: str, source: str) -> str:
    v = d.get(key)
    if not isinstance(v, str) or v == "":
        raise WalSchemaError(f"{source}: {key!r} must be a non-empty string, got {v!r}")
    return v


def _opt_str(v: Any, key: str, source: str) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise WalSchemaError(f"{source}: {key!r} must be a string or null, got {v!r}")
    return v


def _req_int(d: dict[str, Any], key: str, source: str) -> int:
    v = d.get(key)
    if not isinstance(v, int) or isinstance(v, bool):
        raise WalSchemaError(f"{source}: {key!r} must be an integer, got {v!r}")
    return v


def _opt_bool(v: Any, key: str, source: str) -> bool | None:
    if v is None:
        return None
    if not isinstance(v, bool):
        raise WalSchemaError(f"{source}: {key!r} must be a boolean or null, got {v!r}")
    return v


def _opt_int(v: Any, key: str, source: str) -> int | None:
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool):
        raise WalSchemaError(f"{source}: {key!r} must be an integer or null, got {v!r}")
    return v


def _body_encoding(v: Any, source: str) -> str:
    enc = v or "utf-8"
    if enc not in _BODY_ENCODINGS:
        raise WalSchemaError(f"{source}: body_encoding {enc!r} not in {_BODY_ENCODINGS}")
    return enc


# --------------------------------------------------------------------------- #
# records
# --------------------------------------------------------------------------- #

@dataclass
class WalRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: str | None = None
    body_encoding: str = "utf-8"
    body_sha256: str | None = None


@dataclass
class WalResponse:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: str | None = None
    body_encoding: str = "utf-8"
    body_sha256: str | None = None


@dataclass
class WalError:
    type: str
    message: str


@dataclass
class WalRequestRecord:
    seq: int
    ts: str
    run_id: str
    kind: str
    request: WalRequest
    step: int | None = None
    v: int = WAL_VERSION
    phase: str = REQUEST_PHASE
    event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        r = self.request
        return {
            "v": self.v,
            "seq": self.seq,
            "ts": self.ts,
            "run_id": self.run_id,
            "kind": self.kind,
            "phase": self.phase,
            "step": self.step,
            **({"event_id": self.event_id} if self.event_id is not None else {}),
            "request": {
                "method": r.method,
                "url": r.url,
                "headers": dict(r.headers),
                "body": r.body,
                "body_encoding": r.body_encoding,
                "body_sha256": r.body_sha256,
            },
        }


@dataclass
class WalResponseRecord:
    seq: int
    ts: str
    run_id: str
    kind: str
    parent_seq: int
    response: WalResponse | None = None
    duration_ms: float | None = None
    error: WalError | None = None
    step: int | None = None
    # ---- additive optional streaming fields (schema v1 unchanged; absent => None) ----
    body_complete: bool | None = None      # streaming: full body captured (b"" seen / response hook)
    truncated: bool | None = None          # memory cap crossed; recorded body partial
    streamed: bool | None = None
    event_id: str | None = None
    v: int = WAL_VERSION
    phase: str = RESPONSE_PHASE

    def to_dict(self) -> dict[str, Any]:
        response = None
        if self.response is not None:
            r = self.response
            response = {
                "status": r.status,
                "headers": dict(r.headers),
                "body": r.body,
                "body_encoding": r.body_encoding,
                "body_sha256": r.body_sha256,
            }
        error = None
        if self.error is not None:
            error = {"type": self.error.type, "message": self.error.message}
        return {
            "v": self.v,
            "seq": self.seq,
            "ts": self.ts,
            "run_id": self.run_id,
            "kind": self.kind,
            "phase": self.phase,
            "step": self.step,
            "parent_seq": self.parent_seq,
            **({"event_id": self.event_id} if self.event_id is not None else {}),
            "response": response,
            "duration_ms": self.duration_ms,
            "error": error,
            **({"body_complete": self.body_complete} if self.body_complete is not None else {}),
            **({"truncated": self.truncated} if self.truncated is not None else {}),
            **({"streamed": self.streamed} if self.streamed is not None else {}),
        }


WalRecord = Union[WalRequestRecord, WalResponseRecord]


@dataclass
class WalCall:
    """A request paired with its response (request-first)."""

    request: WalRequestRecord
    response: WalResponseRecord | None = None


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #

def record_from_dict(d: Any, source: str = "<memory>") -> WalRecord:
    if not isinstance(d, dict):
        raise WalSchemaError(f"{source}: expected a JSON object, got {type(d).__name__}")
    if d.get("v") != WAL_VERSION:
        raise WalSchemaError(f"{source}: unsupported WAL version {d.get('v')!r}; expected {WAL_VERSION}")
    kind = _validate_kind(d.get("kind"), source)
    seq = _req_int(d, "seq", source)
    if seq < 0:
        raise WalSchemaError(f"{source}: 'seq' must be >= 0, got {seq}")
    ts = _req_str(d, "ts", source)
    run_id = _req_str(d, "run_id", source)
    step = _opt_int(d.get("step"), "step", source)
    phase = d.get("phase")

    if phase == REQUEST_PHASE:
        req = d.get("request")
        if not isinstance(req, dict):
            raise WalSchemaError(f"{source}: 'request' must be an object, got {req!r}")
        request = WalRequest(
            method=_req_str(req, "method", source),
            url=_req_str(req, "url", source),
            headers=_norm_headers(req.get("headers")),
            body=_opt_str(req.get("body"), "body", source),
            body_encoding=_body_encoding(req.get("body_encoding"), source),
            body_sha256=_opt_str(req.get("body_sha256"), "body_sha256", source),
        )
        return WalRequestRecord(seq=seq, ts=ts, run_id=run_id, kind=kind, request=request, step=step,
                                event_id=_opt_str(d.get("event_id"), "event_id", source))

    if phase == RESPONSE_PHASE:
        parent_seq = _req_int(d, "parent_seq", source)
        if parent_seq < 0:
            raise WalSchemaError(f"{source}: 'parent_seq' must be >= 0, got {parent_seq}")
        if seq <= parent_seq:
            raise WalSchemaError(f"{source}: response seq {seq} must be greater than parent_seq {parent_seq}")
        response: WalResponse | None = None
        resp = d.get("response")
        if resp is not None:
            if not isinstance(resp, dict):
                raise WalSchemaError(f"{source}: 'response' must be an object or null, got {resp!r}")
            status = resp.get("status")
            if status is not None and (not isinstance(status, int) or isinstance(status, bool)):
                raise WalSchemaError(f"{source}: response.status must be an integer or null, got {status!r}")
            response = WalResponse(
                status=status,
                headers=_norm_headers(resp.get("headers")),
                body=_opt_str(resp.get("body"), "body", source),
                body_encoding=_body_encoding(resp.get("body_encoding"), source),
                body_sha256=_opt_str(resp.get("body_sha256"), "body_sha256", source),
            )
        error: WalError | None = None
        err = d.get("error")
        if err is not None:
            if not isinstance(err, dict):
                raise WalSchemaError(f"{source}: 'error' must be an object or null, got {err!r}")
            error = WalError(
                type=_opt_str(err.get("type"), "error.type", source) or "error",
                message=_opt_str(err.get("message"), "error.message", source) or "",
            )
        duration = d.get("duration_ms")
        if duration is not None and (not isinstance(duration, (int, float)) or isinstance(duration, bool)):
            raise WalSchemaError(f"{source}: 'duration_ms' must be a number or null, got {duration!r}")
        return WalResponseRecord(
            seq=seq, ts=ts, run_id=run_id, kind=kind, parent_seq=parent_seq,
            response=response, duration_ms=duration, error=error, step=step,
            body_complete=_opt_bool(d.get("body_complete"), "body_complete", source),
            truncated=_opt_bool(d.get("truncated"), "truncated", source),
            streamed=_opt_bool(d.get("streamed"), "streamed", source),
            event_id=_opt_str(d.get("event_id"), "event_id", source),
        )

    raise WalSchemaError(f"{source}: unknown phase {phase!r}; expected one of {PHASES}")


# --------------------------------------------------------------------------- #
# writer
# --------------------------------------------------------------------------- #

def _recover_last_seq(path: str) -> int:
    """Highest ``seq`` already in an append-only WAL, or -1. Tolerates a partial trailing line."""
    last = -1
    if not os.path.exists(path):
        return last
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                d = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(d, dict):
                seq = d.get("seq")
                if isinstance(seq, int) and not isinstance(seq, bool) and seq > last:
                    last = seq
    return last


def _repair_partial_tail(path: str) -> None:
    """Repair a trailing line that has no final newline before appending.

    A crash can leave a partial line, but it can also leave a *complete* JSON
    record whose final newline was not written. The latter is preserved by
    appending the missing newline; only a line that is not a schema-valid WAL
    record is truncated. Earlier records are never modified.
    """
    try:
        fh = open(path, "rb+")
    except FileNotFoundError:
        return
    with fh:
        fh.seek(0, os.SEEK_END)
        end = fh.tell()
        if end == 0:
            return
        fh.seek(end - 1)
        if fh.read(1) == b"\n":
            return
        pos = end
        start = 0
        while pos > 0:
            chunk_start = max(0, pos - 65536)
            fh.seek(chunk_start)
            chunk = fh.read(pos - chunk_start)
            idx = chunk.rfind(b"\n")
            if idx != -1:
                start = chunk_start + idx + 1
                break
            pos = chunk_start
        fh.seek(start)
        tail = fh.read()
        keep = False
        try:
            record_from_dict(json.loads(tail.decode("utf-8")), source=f"{path}:trailing")
            keep = True
        except Exception:
            keep = False
        if keep:
            fh.seek(0, os.SEEK_END)
            fh.write(b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        else:
            fh.truncate(start)


def _recover_last_step(path: str, run_id: str | None) -> int:
    """Highest `step` on a `request` line for `run_id`, or -1. Tolerates partial trailing line."""
    last = -1
    if not os.path.exists(path):
        return last
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                d = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            if d.get("phase") != REQUEST_PHASE:
                continue
            if run_id is not None and d.get("run_id") != run_id:
                continue
            step = d.get("step")
            if isinstance(step, int) and not isinstance(step, bool) and step > last:
                last = step
    return last


class WalWriter:
    """Append-only WAL writer. request-first; flush + fsync per line; ``seq`` recovered on open."""

    def __init__(self, path: str | os.PathLike[str], *, run_id: str | None = None, assign_step: bool = False,
                 sensitive_headers: Any = None, redacted_value: str = DEFAULT_REDACTED_VALUE):
        self.path = os.fspath(path)
        self.run_id = run_id or new_run_id()
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        _repair_partial_tail(self.path)
        self._seq = _recover_last_seq(self.path) + 1
        self._assign_step = assign_step
        self.sensitive_headers = DEFAULT_SENSITIVE_HEADERS if sensitive_headers is None else frozenset(s.lower() for s in sensitive_headers)
        self.redacted_value = redacted_value
        self._step_lock = threading.Lock()
        self._step = _recover_last_step(self.path, self.run_id) + 1 if assign_step else 0
        # create new WAL with owner-only 0o600; do NOT chmod/change existing files
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self._fh = os.fdopen(fd, "a", encoding="utf-8")

    # -- low level --
    def _append(self, record: dict[str, Any]) -> int:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        self._fh.write(line + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        return record["seq"]

    # -- API --
    def write_request(
        self,
        *,
        kind: str,
        method: str,
        url: str,
        headers: Any = None,
        body: bytes | bytearray | memoryview | str | None = None,
        step: int | None = None,
        ts: str | None = None,
    ) -> int:
        """Append a request line (write-ahead). Returns its ``seq`` for ``write_response(parent_seq=...)``."""
        _validate_kind(kind, "write_request")
        if not isinstance(method, str) or method == "":
            raise WalSchemaError(f"write_request: method must be a non-empty string, got {method!r}")
        if not isinstance(url, str) or url == "":
            raise WalSchemaError(f"write_request: url must be a non-empty string, got {url!r}")
        text, enc, digest = encode_body(body)
        assigned_step = step
        if self._assign_step:
            with self._step_lock:
                if assigned_step is None:
                    assigned_step = self._step
                    self._step += 1
        assigned_step = _opt_int(assigned_step, "step", "write_request")
        seq = self._seq
        self._seq += 1
        record = WalRequestRecord(
            seq=seq, ts=ts or _iso_now(), run_id=self.run_id, kind=kind,
            request=WalRequest(method=method, url=url, headers=_norm_headers(redact_headers(headers, sensitive_headers=self.sensitive_headers, redacted_value=self.redacted_value)),
                               body=text, body_encoding=enc, body_sha256=digest),
            step=assigned_step,
        )
        return self._append(record.to_dict())

    def write_response(
        self,
        *,
        parent_seq: int,
        kind: str,
        status: int | None = None,
        headers: Any = None,
        body: bytes | bytearray | memoryview | str | None = None,
        duration_ms: float | None = None,
        error: WalError | dict[str, Any] | None = None,
        step: int | None = None,
        ts: str | None = None,
        response: WalResponse | None = _UNSET,  # type: ignore[assignment]
    ) -> int:
        """Append a response line later, linked by ``parent_seq``. ``response=None`` => call failed pre-response."""
        _validate_kind(kind, "write_response")
        if not isinstance(parent_seq, int) or isinstance(parent_seq, bool) or parent_seq < 0:
            raise WalSchemaError(f"write_response: parent_seq must be int >= 0, got {parent_seq!r}")
        if parent_seq >= self._seq:
            raise WalSchemaError(
                f"write_response: parent_seq {parent_seq} must refer to an earlier request "
                f"(next response seq is {self._seq})"
            )
        if status is not None and (not isinstance(status, int) or isinstance(status, bool)):
            raise WalSchemaError(f"write_response: status must be an integer or null, got {status!r}")
        if duration_ms is not None and (not isinstance(duration_ms, (int, float)) or isinstance(duration_ms, bool)):
            raise WalSchemaError(f"write_response: duration_ms must be a number or null, got {duration_ms!r}")
        step = _opt_int(step, "step", "write_response")
        if response is _UNSET:
            text, enc, digest = encode_body(body)
            response = WalResponse(status=status, headers=_norm_headers(redact_headers(headers, sensitive_headers=self.sensitive_headers, redacted_value=self.redacted_value)), body=text,
                                   body_encoding=enc, body_sha256=digest)
        elif response is not None:
            # An explicit WalResponse still goes through the same schema checks and header redaction.
            if response.status is not None and (not isinstance(response.status, int) or isinstance(response.status, bool)):
                raise WalSchemaError(f"write_response: response.status must be an integer or null, got {response.status!r}")
            _body_encoding(response.body_encoding, "write_response")
            _opt_str(response.body, "body", "write_response")
            _opt_str(response.body_sha256, "body_sha256", "write_response")
            response = WalResponse(
                status=response.status,
                headers=_norm_headers(redact_headers(response.headers, sensitive_headers=self.sensitive_headers,
                                                     redacted_value=self.redacted_value)),
                body=response.body,
                body_encoding=response.body_encoding,
                body_sha256=response.body_sha256,
            )
        wal_error: WalError | None = None
        if error is not None:
            if isinstance(error, WalError):
                wal_error = error
            elif isinstance(error, dict):
                wal_error = WalError(type=str(error.get("type", "error")), message=str(error.get("message", "")))
            else:
                raise WalSchemaError(f"write_response: error must be WalError|dict|None, got {error!r}")
        seq = self._seq
        self._seq += 1
        record = WalResponseRecord(
            seq=seq, ts=ts or _iso_now(), run_id=self.run_id, kind=kind, parent_seq=parent_seq,
            response=response, duration_ms=duration_ms, error=wal_error, step=step,
        )
        return self._append(record.to_dict())

    def close(self) -> None:
        if self._fh and not self._fh.closed:
            self._fh.flush()
            os.fsync(self._fh.fileno())
            self._fh.close()

    def __enter__(self) -> "WalWriter":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# reader
# --------------------------------------------------------------------------- #

def read_records(path: str | os.PathLike[str]) -> Iterator[WalRecord]:
    """Yield validated records. Strict JSON; skips blank lines; rejects unknown version/kind/phase.

    A crash-truncated trailing line (no final newline) is ignored, as documented in
    ``docs/WAL.md``; every complete line is still strictly validated.
    """
    path = os.fspath(path)
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            s = line.strip()
            if not s:
                continue
            try:
                d = json.loads(s)
            except json.JSONDecodeError as e:
                if not line.endswith("\n") and not fh.read().strip():
                    return                     # partial trailing line only: ignore it
                raise WalSchemaError(f"{path}:{lineno}: invalid JSON: {e}") from e
            yield record_from_dict(d, source=f"{path}:{lineno}")


def pair_calls(records: Iterable[WalRecord]) -> list[WalCall]:
    """Pair request/response by ``parent_seq`` (request-first). Requests without responses -> response=None."""
    pending: dict[int, WalCall] = {}
    order: list[WalCall] = []
    seen_seq: set[int] = set()
    for rec in records:
        if rec.seq in seen_seq:
            raise WalSchemaError(f"duplicate seq {rec.seq}")
        seen_seq.add(rec.seq)
        if isinstance(rec, WalRequestRecord):
            call = WalCall(request=rec)
            pending[rec.seq] = call
            order.append(call)
        else:  # WalResponseRecord
            if rec.seq <= rec.parent_seq:
                raise WalSchemaError(
                    f"response seq={rec.seq} must be greater than parent_seq={rec.parent_seq}"
                )
            call = pending.get(rec.parent_seq)
            if call is None:
                raise WalSchemaError(f"orphan response seq={rec.seq}: no request with seq={rec.parent_seq}")
            if rec.run_id != call.request.run_id:
                raise WalSchemaError(
                    f"response seq={rec.seq} run_id={rec.run_id!r} does not match "
                    f"request seq={call.request.seq} run_id={call.request.run_id!r}"
                )
            if rec.kind != call.request.kind:
                raise WalSchemaError(
                    f"response seq={rec.seq} kind={rec.kind!r} does not match "
                    f"request seq={call.request.seq} kind={call.request.kind!r}"
                )
            if call.response is not None:
                raise WalSchemaError(f"duplicate response for parent_seq={rec.parent_seq}")
            call.response = rec
    return order


def load_calls(path: str | os.PathLike[str]) -> list[WalCall]:
    return pair_calls(read_records(path))
