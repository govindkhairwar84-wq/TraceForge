"""C2.5 minimal Live Fork Integration (offline; no C1/C3/C4/C5 change; no external services).

Replay original calls through explicit Step N boundary; forward Step N+1 onward LIVE to an
injected local `upstream`; restore selected workspace snapshot BEFORE live execution; write a
CHILD WAL with correct `forked_from`. Original WAL byte-for-byte unchanged. No live-N+1 fake
success; no zero-duplicate-side-effects claim. `http-only` default.

Mitigation (not a guarantee): live requests with side-effect-capable methods
get a deterministic `Idempotency-Key` header derived from the source WAL
hash, boundary step, and recorded seq, unless the caller already supplied
one. Re-running the same fork therefore reuses the same key, so an upstream
that honours idempotency keys can deduplicate a repeated live call. This
does not make local tool effects, non-idempotent APIs, or external systems
exactly-once.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .fork import (
    BOUNDARY_COMPLETE_ORDINAL,
    ForkedReplayer,
    _raw_body,
)
from .forked_from import add_forked_from_in_band, write_forked_from
from .wal import WalCall, WalWriter, _norm_headers
from .workspace import WorkspaceSnapshot, restore_snapshot

# upstream: (method, url, headers, body) -> LiveResponse
Upstream = Callable[[str, str, dict[str, str], bytes], "LiveResponse"]

IDEMPOTENCY_HEADER = "Idempotency-Key"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _with_idempotency_key(headers: dict[str, str], method: str, key: str) -> dict[str, str]:
    """Copy headers, adding a deterministic Idempotency-Key for unsafe methods.

    Safe methods (GET/HEAD/OPTIONS) and requests that already carry an
    idempotency key (any casing) are returned unchanged apart from the copy.
    """
    out = dict(headers or {})
    if str(method).upper() in _SAFE_METHODS:
        return out
    if any(k.lower() == IDEMPOTENCY_HEADER.lower() for k in out):
        return out
    out[IDEMPOTENCY_HEADER] = key
    return out


def _live_idempotency_key(source_sha256: str, at: int, seq: int, event_id: str | None) -> str:
    """Stable across re-runs of the same fork (same source WAL, boundary, seq)."""
    material = f"{source_sha256}:{at}:{seq}:{event_id or ''}".encode()
    return hashlib.sha256(material).hexdigest()


@dataclass
class LiveResponse:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass
class LiveForkResult:
    child_wal: str
    sidecar: str | None
    forked_from: dict[str, Any]
    original_sha256: str
    replayed_prefix_len: int
    live_calls: int
    workspace_restored: str | None
    original_unchanged: bool


def _req_view(call: WalCall) -> tuple[str, str, dict[str, str], bytes]:
    r = call.request.request
    return (r.method, r.url, dict(r.headers), _raw_body(r.body, r.body_encoding) or b"")


def live_fork(
    source_wal: str,
    *,
    at: int,
    upstream: Upstream,
    child_wal: str,
    edit: dict[str, Any] | None = None,
    ignore_fields: Iterable[str] = (),
    normalizers: Iterable[dict[str, Any]] = (),
    boundary: str = BOUNDARY_COMPLETE_ORDINAL,
    workspace_snapshot: WorkspaceSnapshot | str | None = None,
    workspace_target: str | None = None,
    restore_workspace: bool = True,
    kind: str = "http",
) -> LiveForkResult:
    """Minimal C2.5. See module docstring. Original WAL read once; child written atomically."""
    source_wal = os.path.abspath(source_wal)
    child_wal = os.path.abspath(child_wal)
    if child_wal == source_wal:
        raise ValueError("child_wal must differ from source_wal; original WAL is immutable")

    # read source bytes ONCE; verify identity; original never touched
    with open(source_wal, "rb") as fh:
        raw = fh.read()
    original_sha256 = hashlib.sha256(raw).hexdigest()
    original_bytes = raw

    fr = ForkedReplayer(source_wal, at=at, edit=edit, ignore_fields=ignore_fields,
                        normalizers=normalizers, boundary=boundary, wal_sha256=original_sha256)
    forked_from = fr.forked_from.to_dict()

    # REPLAY original calls through explicit Step N boundary: recorded prefix 1..N-1 (ordered)
    # is replayed via ForkedReplayer.replay_prefix; Step N itself is `step_n_request` (editable).
    # This validation happens BEFORE any workspace mutation.
    _replay_recorded_prefix(fr)

    # live N+1 onward = original recorded calls strictly after N (not served from recorded responses)
    live_after = _calls_after_boundary(source_wal, fr, raw, at, boundary)

    # restore selected workspace snapshot only after the fork boundary validated, before live execution
    workspace_restored: str | None = None
    if restore_workspace and workspace_snapshot is not None and workspace_target is not None:
        workspace_restored = restore_snapshot(workspace_snapshot, workspace_target)

    child_dir = os.path.dirname(child_wal) or "."
    os.makedirs(child_dir, exist_ok=True)
    # P1.1 O_EXCL hardening: never overwrite/truncate a pre-existing destination.
    if os.path.lexists(child_wal):
        raise ValueError(f"child_wal already exists; refusing to overwrite: {child_wal!r}")
    # exclusive secure temp (mkstemp O_EXCL); not insecure tempfile.mktemp
    fd, tmp_child = tempfile.mkstemp(prefix=".live-fork-", suffix=".wal", dir=child_dir)
    os.close(fd)

    live_calls = 0
    sidecar: str | None = None
    try:
        with WalWriter(tmp_child, run_id="live-fork") as w:
            # step N (edited request, kept separate; recorded prefix already validated by ForkedReplayer)
            nreq = fr.step_n_request()
            sN = w.write_request(kind=kind, method=nreq.get("method", "GET"), url=nreq.get("url", ""),
                                 headers=nreq.get("headers"), body=fr.step_n_body_bytes(), step=at)
            # step N itself is replayed, not live-forwarded; mark with no fabricated response line here
            w.write_response(parent_seq=sN, kind=kind, status=None, response=None,
                             error={"type": "fork_boundary", "message": "step N replayed; live begins at N+1"})

            # live N+1 onward -> injected local upstream
            for call in live_after:
                method, url, headers, body = _req_view(call)
                headers = _with_idempotency_key(
                    headers, method,
                    _live_idempotency_key(original_sha256, at, call.request.seq, call.request.event_id))
                # request-first: the child WAL records the call before the upstream side effect
                s = w.write_request(kind=kind, method=method, url=url, headers=headers, body=body)
                resp = upstream(method, url, headers, body)
                w.write_response(parent_seq=s, kind=kind, status=resp.status,
                                 headers=_norm_headers(resp.headers), body=resp.body)
                live_calls += 1

        # in-band forked_from on first request
        add_forked_from_in_band(tmp_child, forked_from, original_wal=source_wal)
        _atomic_create_no_overwrite(tmp_child, child_wal)   # atomic O_EXCL; never overwrites existing; original untouched
        try:
            # sidecar only after the child exists; a failed child creation must not leave a sidecar
            sidecar = write_forked_from(forked_from, child_dir)
        except Exception:
            try:
                os.unlink(child_wal)                         # child created by THIS invocation
            except OSError:
                pass
            raise
    except Exception:
        try:
            if os.path.lexists(tmp_child):
                os.unlink(tmp_child)
        except OSError:
            pass
        # original WAL must remain byte-for-byte unchanged
        raise

    # verify original unchanged
    with open(source_wal, "rb") as fh:
        original_unchanged = (fh.read() == original_bytes)

    return LiveForkResult(
        child_wal=child_wal,
        sidecar=sidecar,
        forked_from=forked_from,
        original_sha256=original_sha256,
        replayed_prefix_len=fr.prefix_len,
        live_calls=live_calls,
        workspace_restored=workspace_restored,
        original_unchanged=original_unchanged,
    )


def _replay_recorded_prefix(fr: ForkedReplayer) -> None:
    """Replay recorded ordered prefix 1..N-1 through `replay_prefix` (matches recorded originals)."""
    for call in sorted(getattr(fr, "_prefix", []), key=lambda c: c.request.seq):
        method, url, _headers, body = _req_view(call)
        req = call.request
        fr.replay_prefix(method, url, body=body,
                         event_id=req.event_id, step=req.step)


def _calls_after_boundary(source_wal: str, fr: ForkedReplayer, raw: bytes,
                          at: int, boundary: str) -> list[WalCall]:
    """Original recorded calls strictly AFTER Step N boundary (live N+1 onward); read-only."""
    from .fork import _incomplete, _load_calls_from_bytes, _locate_boundary
    calls = sorted(_load_calls_from_bytes(raw, source=source_wal), key=lambda c: c.request.seq)
    n_idx = _locate_boundary(calls, at, boundary)
    return [c for c in calls[n_idx + 1:] if not _incomplete(c)]

# hard-link UNSUPPORTED only -> fallback. Unknown OSError + FileExistsError fail closed.
_UNSUPPORTED_HARDLINK_ERRNOS = frozenset(
    n for n in (
        getattr(os, "ENOSYS", None), getattr(os, "EOPNOTSUPP", None), getattr(os, "ENOTSUP", None),
        getattr(os, "EPERM", None), getattr(os, "EACCES", None), getattr(os, "EXDEV", None),
        getattr(os, "EMLINK", None),
    ) if n is not None
)


def _atomic_create_no_overwrite(tmp: str, dst: str) -> None:
    """Atomically create `dst` without overwriting. `os.link` no-clobber; FileExistsError not swallowed.

    Fallback only for explicitly recognized unsupported-hard-link errors. Cleanup removes ONLY `tmp`;
    `dst` removed only if THIS invocation created it via O_EXCL + identity re-verified. Not universal
    filesystem atomicity / not TF-07 race-free.
    """
    try:
        try:
            os.link(tmp, dst)            # atomic no-clobber; FileExistsError NOT swallowed
            return
        except FileExistsError:
            raise
        except NotImplementedError:
            pass                         # explicitly unsupported hard-link -> fallback
        except OSError as e:
            if e.errno not in _UNSUPPORTED_HARDLINK_ERRNOS:
                raise                    # unknown OSError: fail closed

        # fallback: O_EXCL create + copy (never truncate pre-existing dst)
        import shutil
        created_this_call = False
        created_dev = created_ino = None
        fd = None
        try:
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created_this_call = True
            st = os.fstat(fd)
            created_dev, created_ino = st.st_dev, st.st_ino
            try:
                out = os.fdopen(fd, "wb"); fd = None
                with out, open(tmp, "rb") as inp:
                    shutil.copyfileobj(inp, out)
            except Exception:
                if fd is not None:                   # close before unlink: Windows cannot unlink an open file
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fd = None
                if created_this_call:
                    try:
                        cur = os.lstat(dst)
                        if cur.st_dev == created_dev and cur.st_ino == created_ino:
                            os.unlink(dst)   # proven created by THIS invocation; no other winner replaced it
                    except OSError:
                        pass
                raise
        finally:
            if fd is not None:
                try: os.close(fd)
                except OSError: pass
    finally:
        try: os.unlink(tmp)                  # own temp only; always cleanup
        except OSError: pass
