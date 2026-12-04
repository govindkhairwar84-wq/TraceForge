"""C4 ddmin shrinker + CI regression export (minimal). Reuses `ddmin`, `shrink`, `trace_clean`.

- `shrink_to_failing(calls, test)` -> minimal failing sublist + calls.
- `export_regression(calls, test, out_wal, meta_path=None)`: ddmin -> `trace_clean` incomplete drop ->
  `shrink.write_calls` (schema v1; **no new format**; renumber; drops additive; redaction) -> shrunk WAL.
- **No replay integration; no network; no new WAL format.** C3 not required.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from .shrink import shrink_calls, write_calls
from .trace_clean import split_incomplete
from .wal import WalCall

Test = Callable[[list[WalCall]], bool]


def shrink_to_failing(calls: list[WalCall], test: Test) -> tuple[list[WalCall], int]:
    """ddmin minimal failure-preserving sublist; incomplete removed first (not served)."""
    complete, _dropped = split_incomplete(calls)
    return shrink_calls(complete, test)


def export_regression(calls: list[WalCall], test: Test, out_wal: str, *, meta_path: str | None = None,
                      include_bodies: bool | None = None,
                      include_request_bodies: bool = False,
                      include_response_bodies: bool = True) -> dict[str, Any]:
    """Shrink then export CI regression WAL. `test` full-input must be True.

    Split body flags:
    - `include_request_bodies` (default False): `False` strips request body, keeps `body_sha256`+`size`.
    - `include_response_bodies` (default True): response body kept for replay output.
    - `include_bodies=True` sets BOTH True (previous full-body behavior); `include_bodies=False` sets BOTH False.
    Sensitive headers stay redacted. No new WAL format.
    `meta` includes `response_bodies_included` and `possible_secret`.
    """
    if include_bodies is not None:
        include_request_bodies = include_bodies
        include_response_bodies = include_bodies
    complete, dropped = split_incomplete(calls)
    shrunk, test_calls = shrink_calls(complete, test)
    write_calls(shrunk, out_wal)                       # existing schema v1; no new format; redaction; sha preserved
    possible_secret = _scan_possible_secret_response(out_wal)
    _strip_bodies(out_wal, strip_request=not include_request_bodies, strip_response=not include_response_bodies)
    meta = {"original": len(calls), "complete": len(complete), "dropped_incomplete": len(dropped),
            "shrunk": len(shrunk), "ddmin_calls": test_calls, "out_wal": out_wal,
            "response_bodies_included": bool(include_response_bodies), "possible_secret": possible_secret}
    if meta_path:
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, sort_keys=True)
    return meta


_SECRET_RE = None


def _scan_possible_secret_response(out_wal: str) -> bool:
    """Best-effort scan of recorded response bodies for secret-looking patterns. Flag only; no content."""
    global _SECRET_RE
    if _SECRET_RE is None:
        import re
        _SECRET_RE = re.compile(r"sk-ant|Bearer |api_key|password|FAKE-CREDENTIAL", re.IGNORECASE)
    try:
        with open(out_wal, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    for line in lines:
        s = line.strip()
        if not s:
            continue
        rec = json.loads(s)
        if rec.get("phase") != "response":
            continue
        resp = rec.get("response")
        if not isinstance(resp, dict):
            continue
        body = resp.get("body")
        if isinstance(body, str) and _SECRET_RE.search(body):
            return True
    return False


def _strip_bodies(out_wal: str, *, strip_request: bool, strip_response: bool) -> None:
    """Remove selected body text; keep `body_sha256` + additive `size`. Schema otherwise unchanged. No secrets retained."""
    if not strip_request and not strip_response:
        return
    try:
        with open(out_wal, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    out_lines: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            out_lines.append(line); continue
        rec = json.loads(s)
        if strip_request and rec.get("phase") == "request" and isinstance(rec.get("request"), dict):
            body = rec["request"].get("body")
            raw = _body_bytes(body, rec["request"].get("body_encoding"))
            rec["request"]["body"] = None
            rec["request"]["size"] = len(raw)
        elif strip_response and rec.get("phase") == "response" and isinstance(rec.get("response"), dict):
            body = rec["response"].get("body")
            raw = _body_bytes(body, rec["response"].get("body_encoding"))
            rec["response"]["body"] = None
            rec["response"]["size"] = len(raw)
        out_lines.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
    with open(out_wal, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out_lines) + ("\n" if out_lines else ""))


def _body_bytes(body: Any, body_encoding: str | None) -> bytes:
    if body is None:
        return b""
    if isinstance(body, str):
        if body_encoding == "base64":
            import base64
            try:
                return base64.b64decode(body)
            except Exception:
                return body.encode("utf-8")
        return body.encode("utf-8")
    return bytes(body)
