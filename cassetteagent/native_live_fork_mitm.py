"""C2.6 TF-06 NativeLiveForkAddon (minimal; separate; no change to live_fork/LiveForkAddon/C1/C3).

Native mitmproxy forwarding ONLY. No injected upstream callable.
- trigger once: replay recorded prefix 1..N-1 + restore workspace + explicit Step N; write child WAL scaffold + forked_from;
  rewrite `flow.request` to first recorded N+1 (or leave incoming) and let MITMPROXY natively forward.
- `response`: record ACTUAL forwarded response into child WAL. `error`: recorded error (honest; not faked).
- sequential incoming live requests forwarded natively + recorded. Original WAL byte-for-byte unchanged.
- child WAL written atomically (temp + os.replace); on failure partial temp removed; original never touched.
- once every expected recorded live response (the calls after the boundary)
  has been recorded, a snapshot of the child WAL is published immediately —
  the session does not have to survive until shutdown for the completed
  fork to exist; records after that point are appended at `done()`.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from typing import Any, Iterable

from .fork import (
    BOUNDARY_COMPLETE_ORDINAL,
    ConnectionReset,
    ForkedReplayer,
    _incomplete,
    _load_calls_from_bytes,
    _locate_boundary,
    _raw_body,
)
from .forked_from import add_forked_from_in_band
from .live_fork import _atomic_create_no_overwrite, _with_idempotency_key
from .proxy import _EventWalWriter, _event_id
from .wal import WalCall, WalWriter, _norm_headers
from .workspace import WorkspaceSnapshot, restore_snapshot

SYNTHETIC_MARK = "X-CassetteAgent-Circuit"


def _req_view(call: WalCall) -> tuple[str, str, dict[str, str], bytes]:
    r = call.request.request
    return (r.method, r.url, dict(r.headers), _raw_body(r.body, r.body_encoding) or b"")


def _apply_request(flow: Any, method: str, url: str, headers: dict[str, str], body: bytes) -> None:
    req = flow.request
    req.method = method
    req.url = url                       # mitmproxy updates scheme/host/port/path
    req.headers.clear()
    for k, v in headers.items():
        if k.lower() in ("host", "content-length"):
            continue                    # let mitmproxy recompute
        req.headers[k] = v
    req.content = body


class NativeLiveForkAddon:
    """Separate native mitmproxy fork addon. Never breaks proxy; no injected upstream."""

    def __init__(
        self,
        source_wal: str,
        *,
        at: int,
        child_wal: str,
        edit: dict[str, Any] | None = None,
        ignore_fields: Iterable[str] = (),
        normalizers: Iterable[dict[str, Any]] = (),
        boundary: str = BOUNDARY_COMPLETE_ORDINAL,
        workspace_snapshot: WorkspaceSnapshot | str | None = None,
        workspace_target: str | None = None,
        restore_workspace: bool = True,
        kind: str = "http",
        trigger_url_substring: str | None = None,
    ):
        self.source_wal = os.path.abspath(source_wal)
        self.at = at
        self.child_wal = os.path.abspath(child_wal)
        self.edit = edit
        self.ignore_fields = tuple(ignore_fields)
        self.normalizers = tuple(normalizers)
        self.boundary = boundary
        self.workspace_snapshot = workspace_snapshot
        self.workspace_target = workspace_target
        self.restore_workspace = restore_workspace
        self.kind = kind
        self.trigger_url_substring = trigger_url_substring
        self._started = False
        self._child_tmp: str | None = None
        self._writer: WalWriter | None = None
        self._pending: dict[str, int] = {}          # event_id -> request seq (request-first)
        self._live_occurrences: dict[str, int] = {}  # (method,url,body-hash) -> live occurrence count
        self._expected_live: int = 0                # recorded live calls after the boundary
        self._live_recorded: int = 0                # live responses recorded so far
        self._published: bool = False               # snapshot already published to child_wal
        self._published_lines: int = 0              # complete WAL lines included in the snapshot
        self._original_bytes: bytes | None = None
        self._original_sha256: str | None = None
        self._forked_from: dict[str, Any] | None = None
        self.errors: list[tuple[str, str]] = []
        self.workspace_restored: str | None = None

    # -- trigger --
    def request(self, flow: Any) -> None:
        try:
            if not self._started:
                url = str(getattr(getattr(flow, "request", None), "url", "") or "")
                if self.trigger_url_substring is not None and self.trigger_url_substring not in url:
                    return
                self._begin(flow)              # replay prefix + restore + scaffold; leave flow.response unset
            self._record_request(flow)         # request-first, before mitmproxy forwards it
        except ConnectionReset:
            self._fail_cleanup()
            _kill_flow(flow)                   # prevent native forwarding; no fake success
            raise                              # RecordedError in prefix -> ConnectionReset (honest)
        except Exception as e:
            self.errors.append(("request", repr(e)))
            self._fail_cleanup()
            _kill_flow(flow)                   # fork setup failed: do not silently forward unrecorded

    def _record_request(self, flow: Any) -> None:
        """Write the live request line before forwarding; pair it later in response/error."""
        if self._writer is None:
            return
        resp = getattr(flow, "response", None)
        if resp is not None and getattr(resp, "_cassetteagent_synthetic_circuit", False):
            return                              # breaker synthetic response: not recorded
        eid = _event_id(flow)
        if eid in self._pending:
            return                              # already written for this flow
        req = flow.request
        hdrs = _hdrs(req.headers)
        keyed = _with_idempotency_key(hdrs, req.method, "")  # probe: adds header only if applicable
        if "Idempotency-Key" in keyed and not any(k.lower() == "idempotency-key" for k in hdrs):
            idem = self._live_idempotency_key(req.method, req.url, req.content or b"")
            try:
                req.headers["Idempotency-Key"] = idem  # forwarded natively by mitmproxy
                hdrs["Idempotency-Key"] = idem
            except Exception:
                pass  # header injection best-effort; recording below still proceeds
        seq = self._writer.write_request(kind=self.kind, method=req.method, url=req.url,
                                         headers=_norm_headers(hdrs),
                                         body=req.content or b"", event_id=eid)
        self._pending[eid] = seq

    def _live_idempotency_key(self, method: str, url: str, body: bytes) -> str:
        """Deterministic per live occurrence: re-running this fork reuses the key.

        Occurrence counting keeps two identical live POSTs in one fork run
        distinct, while a re-run in the same order reproduces the same keys.
        """
        base = f"{self._original_sha256}:{self.at}:{method.upper()}:{url}:{hashlib.sha256(body or b'').hexdigest()}"
        n = self._live_occurrences.get(base, 0)
        self._live_occurrences[base] = n + 1
        return hashlib.sha256(f"{base}:{n}".encode()).hexdigest()

    def _begin(self, flow: Any) -> None:
        self._live_occurrences = {}
        self._expected_live = 0
        self._live_recorded = 0
        self._published = False
        self._published_lines = 0
        # read ORIGINAL once; never modify; verify sha
        with open(self.source_wal, "rb") as fh:
            self._original_bytes = fh.read()
        self._original_sha256 = hashlib.sha256(self._original_bytes).hexdigest()

        fr = ForkedReplayer(self.source_wal, at=self.at, edit=self.edit,
                            ignore_fields=self.ignore_fields, normalizers=self.normalizers,
                            boundary=self.boundary, wal_sha256=self._original_sha256)

        # replay recorded prefix 1..N-1 ordered + explicit Step N (recorded originals match)
        for call in sorted(getattr(fr, "_prefix", []), key=lambda c: c.request.seq):
            m, u, _h, b = _req_view(call)
            fr.replay_prefix(m, u, body=b, event_id=call.request.event_id, step=call.request.step)
        self._forked_from = fr.forked_from.to_dict()
        nreq = fr.step_n_request()

        # validate the post-boundary calls BEFORE mutating the workspace or creating a child
        live_after = _calls_after_boundary(self._original_bytes, self.source_wal, self.at, self.boundary)
        self._expected_live = len(live_after)

        # restore workspace snapshot after validation, BEFORE live execution
        if self.restore_workspace and self.workspace_snapshot is not None and self.workspace_target is not None:
            self.workspace_restored = restore_snapshot(self.workspace_snapshot, self.workspace_target)

        # child WAL scaffold (atomic temp; original untouched)
        child_dir = os.path.dirname(self.child_wal) or "."
        os.makedirs(child_dir, exist_ok=True)
        fd, self._child_tmp = tempfile.mkstemp(prefix=".native-fork-", suffix=".wal", dir=child_dir)
        os.close(fd)
        self._writer = _EventWalWriter(self._child_tmp, run_id="native-live-fork", assign_step=True)

        # record Step N (not fabricated live response)
        sN = self._writer.write_request(kind=self.kind, method=nreq.get("method", "GET"),
                                        url=nreq.get("url", ""), headers=nreq.get("headers"),
                                        body=fr.step_n_body_bytes(), step=self.at,
                                        event_id=(fr._n_call.request.event_id if fr._n_call else None))
        self._writer.write_response(parent_seq=sN, kind=self.kind, status=None, response=None,
                                    error={"type": "fork_boundary", "message": "step N replayed; live begins at N+1"})

        # TF-10: deterministic step numbering; prefix Step N (== at) cannot collide with live N+1/N+2/N+3.
        # WalWriter `_assign_step` explicit step does not advance its counter, so seed it past N.
        self._writer._step = self.at + 1

        # rewrite current flow to first recorded N+1; let MITMPROXY natively forward (no injected upstream)
        if live_after:
            m, u, h, b = _req_view(live_after[0])
            _apply_request(flow, m, u, h, b)
        # flow.response intentionally left UNSET -> native server-side forwarding
        self._started = True

    # -- record ACTUAL forwarded responses --
    def response(self, flow: Any) -> None:
        if not self._started or self._writer is None:
            return
        try:
            resp = getattr(flow, "response", None)
            if resp is None:
                return
            if not getattr(resp, "_cassetteagent_synthetic_circuit", False):
                _strip_spoofed_circuit_header(resp)   # upstream cannot spoof breaker header
            ev = _event_id(flow)
            if _is_synthetic(resp):
                self._pending.pop(ev, None)           # synthetic response is not recorded
                return
            s = self._pending.pop(ev, None)
            if s is None:
                return                               # no request-first record for this flow
            raw_resp = resp.content or b""
            self._writer.write_response(parent_seq=s, kind=self.kind, status=resp.status_code,
                                        headers=_norm_headers(_hdrs(resp.headers)), body=raw_resp, event_id=ev)
            self._live_recorded += 1
            if self._expected_live and self._live_recorded >= self._expected_live and not self._published:
                self._publish_snapshot()
        except Exception as e:
            self.errors.append(("response", repr(e)))

    def error(self, flow: Any) -> None:
        if not self._started or self._writer is None:
            return
        try:
            ev = _event_id(flow)
            s = self._pending.pop(ev, None)
            if s is None:
                return
            self._writer.write_response(parent_seq=s, kind=self.kind, response=None, event_id=ev,
                                        error={"type": "proxy_error", "message": str(getattr(flow, "error", ""))[:200] or "proxy error"})
        except Exception as e:
            self.errors.append(("error", repr(e)))

    def _publish_snapshot(self) -> None:
        """Publish a snapshot of the in-progress child WAL to `child_wal`.

        The writer stays open on the temp file; `done()` appends any later
        records to the published child. No-overwrite semantics are kept.
        """
        if self._published or self._child_tmp is None or self._writer is None:
            return
        self._writer._fh.flush()
        with open(self._child_tmp, "rb") as fh:
            data = fh.read()
        snap: str | None = None
        try:
            child_dir = os.path.dirname(self.child_wal) or "."
            fd, snap = tempfile.mkstemp(prefix=".native-snap-", suffix=".wal", dir=child_dir)
            os.close(fd)
            with open(snap, "wb") as fh:
                fh.write(data)
            add_forked_from_in_band(snap, self._forked_from or {}, original_wal=self.source_wal)
            _atomic_create_no_overwrite(snap, self.child_wal)
            snap = None  # consumed by the atomic create
            self._published = True
            self._published_lines = data.count(b"\n")
        finally:
            if snap is not None and os.path.lexists(snap):
                try:
                    os.unlink(snap)
                except OSError:
                    pass

    # -- atomic finalize / cleanup --
    def done(self) -> None:
        try:
            if self._writer is not None:
                self._writer.close()
                self._writer = None
            if self._child_tmp and self._started:
                tmp = self._child_tmp
                if self._published:
                    # snapshot already published mid-session; append only the
                    # records written after it (lines are self-contained JSONL)
                    with open(tmp, "rb") as fh:
                        extra = b"".join(fh.read().splitlines(keepends=True)[self._published_lines:])
                    if extra:
                        with open(self.child_wal, "ab") as fh:
                            fh.write(extra)
                            fh.flush()
                            os.fsync(fh.fileno())
                    os.unlink(tmp)
                else:
                    add_forked_from_in_band(tmp, self._forked_from or {}, original_wal=self.source_wal)
                    _atomic_create_no_overwrite(tmp, self.child_wal)  # no overwrite; original untouched
                self._child_tmp = None
            self._verify_original()
        except Exception as e:
            self.errors.append(("done", repr(e)))
            self._fail_cleanup()

    def _verify_original(self) -> None:
        if self._original_bytes is None:
            return
        with open(self.source_wal, "rb") as fh:
            if fh.read() != self._original_bytes:       # byte-for-byte check
                raise RuntimeError("original WAL modified!")

    def _fail_cleanup(self) -> None:
        try:
            if self._writer is not None:
                self._writer.close()
                self._writer = None
        except Exception:
            pass
        try:
            if self._child_tmp and os.path.lexists(self._child_tmp):
                os.unlink(self._child_tmp)              # safe partial cleanup; only our temp
        except OSError:
            pass
        self._child_tmp = None
        self._pending.clear()
        self._live_occurrences = {}
        self._expected_live = 0
        self._live_recorded = 0
        self._published = False
        self._published_lines = 0
        self._started = False

    @property
    def original_sha256(self) -> str | None:
        return self._original_sha256

    @property
    def forked_from(self) -> dict[str, Any] | None:
        return self._forked_from


def _kill_flow(flow: Any) -> None:
    kill = getattr(flow, "kill", None)
    if callable(kill):
        try:
            kill()
        except Exception:
            pass


def _hdrs(h: Any) -> dict[str, str]:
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
        ks = k.decode('latin-1') if isinstance(k, (bytes, bytearray)) else str(k)
        vs = v.decode('latin-1') if isinstance(v, (bytes, bytearray)) else str(v)
        out[ks] = vs
    return out


def _is_synthetic(resp: Any) -> bool:
    """Synthetic circuit response only (marker or breaker 503 + header); upstream 200 not."""
    if resp is None:
        return False
    if getattr(resp, "_cassetteagent_synthetic_circuit", False):
        return True
    if getattr(resp, "status_code", None) != 503:
        return False
    h = getattr(resp, "headers", None)
    if not h:
        return False
    try:
        items = h.items()
    except AttributeError:
        items = h
    for k, v in items:
        if str(k).lower() == SYNTHETIC_MARK.lower() and str(v) == "open":
            return True
    return False


def _strip_spoofed_circuit_header(resp: Any) -> None:
    """Remove `X-CassetteAgent-Circuit` from UPSTREAM response (not breaker-generated)."""
    if resp is None or getattr(resp, "_cassetteagent_synthetic_circuit", False):
        return
    h = getattr(resp, "headers", None)
    if not h:
        return
    for key in (SYNTHETIC_MARK, SYNTHETIC_MARK.lower()):
        try:
            del h[key]
        except (KeyError, TypeError, AttributeError):
            pass
    try:
        h.remove(SYNTHETIC_MARK)
    except (KeyError, TypeError, AttributeError, ValueError):
        pass


def _calls_after_boundary(raw: bytes, source: str, at: int, boundary: str) -> list[WalCall]:
    calls = sorted(_load_calls_from_bytes(raw, source=source), key=lambda c: c.request.seq)
    n_idx = _locate_boundary(calls, at, boundary)
    return [c for c in calls[n_idx + 1:] if not _incomplete(c)]
