"""`forked_from` output writer + verifier (C2.4 + C2.4.1 hardened). No original-WAL write; no commit.

`forked_from = {wal_sha256, step, event_id, parent_seq, boundary, at}`.
- sidecar `fork.wal.forked_from.json` (atomic temp+`os.replace`+`fsync`, read-back validated)
- in-band additive `forked_from` on first `request` line of a CHILD copy; original never touched;
  no duplicate insertion; atomic; malformed rejected.
- `wal_sha256` sha256 of EXACT source bytes; read source once.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from typing import Any

from .fork import ForkedFrom

SIDECAR_NAME = "fork.wal.forked_from.json"
_REQUIRED = ("wal_sha256", "step")
_HEX = set("0123456789abcdef")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _as_dict(forked_from: ForkedFrom | dict[str, Any]) -> dict[str, Any]:
    return forked_from.to_dict() if isinstance(forked_from, ForkedFrom) else dict(forked_from)


def _validate_forked_from(d: Any) -> dict[str, Any]:
    """Schema-validate `forked_from`. `ValueError` on malformed. `wal_sha256` 64-hex; `step` int>=1."""
    if not isinstance(d, dict):
        raise ValueError("forked_from must be an object")
    for k in _REQUIRED:
        if k not in d:
            raise ValueError(f"forked_from missing {k!r}")
    sha = d["wal_sha256"]
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in _HEX for c in sha.lower()):
        raise ValueError(f"forked_from.wal_sha256 invalid: {sha!r}")
    if not isinstance(d["step"], int) or isinstance(d["step"], bool) or d["step"] < 1:
        raise ValueError(f"forked_from.step invalid: {d['step']!r}")
    if d.get("event_id") is not None and not isinstance(d["event_id"], str):
        raise ValueError("forked_from.event_id must be string|null")
    if d.get("parent_seq") is not None and (not isinstance(d["parent_seq"], int) or isinstance(d["parent_seq"], bool)):
        raise ValueError("forked_from.parent_seq must be int|null")
    if "boundary" in d and d["boundary"] not in ("complete_ordinal", "seq", "step"):
        raise ValueError(f"forked_from.boundary invalid: {d['boundary']!r}")
    return d


def write_forked_from(forked_from: ForkedFrom | dict[str, Any], out_dir: str) -> str:
    """Atomically write sidecar `fork.wal.forked_from.json` + read-back validate. Returns sidecar path."""
    data = _validate_forked_from(_as_dict(forked_from))
    os.makedirs(out_dir, exist_ok=True)
    sidecar = os.path.join(out_dir, SIDECAR_NAME)
    payload = json.dumps(data, indent=2, sort_keys=True).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".forked_from-", dir=out_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, sidecar)                       # atomic
        # read-back validate
        with open(sidecar, "rb") as fh:
            back = json.loads(fh.read().decode("utf-8"))
        if _validate_forked_from(back) != data:
            raise ValueError("sidecar read-back mismatch")
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return sidecar


def read_sidecar(out_dir_or_path: str) -> dict[str, Any]:
    """Read + schema-validate sidecar `fork.wal.forked_from.json`. Accepts dir or full path."""
    p = out_dir_or_path
    if os.path.isdir(p) or not p.endswith(".json"):
        p = os.path.join(p, SIDECAR_NAME)
    with open(p, "rb") as fh:
        return _validate_forked_from(json.loads(fh.read().decode("utf-8")))


def verify_forked_from(forked_from: ForkedFrom | dict[str, Any], source_wal: str) -> bool:
    """`wal_sha256` matches exact source `.wal` bytes. Malformed `forked_from` -> `ValueError`."""
    d = _validate_forked_from(_as_dict(forked_from))
    return d["wal_sha256"] == _sha256_file(source_wal)


def add_forked_from_in_band(child_wal: str, forked_from: ForkedFrom | dict[str, Any], *,
                            in_place_child_only: bool = True, original_wal: str | None = None) -> None:
    """Additive `forked_from` on first `request` line of a CHILD copy. Atomic. Original never touched.

    - reject if `child_wal` == `original_wal` (and original_wal not touched anyway).
    - `os.path.samefile` when `original_wal` given.
    - reject duplicate insertion (any existing `forked_from`).
    - malformed WAL rejected. atomic temp+`os.replace`.
    """
    ff = _validate_forked_from(_as_dict(forked_from))
    child_wal = os.path.abspath(child_wal)
    if original_wal is not None:
        orig = os.path.abspath(original_wal)
        if child_wal == orig:
            raise ValueError("child_wal == original_wal; original WAL not modifiable")
        if os.path.exists(orig) and os.path.exists(child_wal) and os.path.samefile(child_wal, orig):
            raise ValueError("child_wal samefile original_wal; original WAL not modifiable")
    with open(child_wal, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    out: list[str] = []
    added = False
    for line in lines:
        s = line.strip()
        if not s:
            out.append(line)
            continue
        rec = json.loads(s)                            # malformed -> raises
        if "forked_from" in rec:
            raise ValueError("forked_from already present; duplicate insertion rejected")
        if not added and rec.get("phase") == "request":
            rec = {**rec, "forked_from": ff}
            added = True
        out.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
    if not added:
        raise ValueError("no request line found to add forked_from")
    data = ("\n".join(out) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".inband-", dir=os.path.dirname(child_wal) or ".")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, child_wal)                     # atomic
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise
