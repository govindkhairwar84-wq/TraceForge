"""C3 Circuit Breaker (minimal, offline). Reuses `loop_detect.detect_loop`. No runtime inside proxy.

- repeated identical failing `(method,url,body_sha256)` `repeat` consecutive -> trip.
- `CircuitOpen`. recorded complete WAL; live pending NOT counted.
- token-burn guard: optional `token_budget`; `TokenBurn` on exceed.
- `frozen`. NOT modifying C1/C2. `RecordedError` not converted here.
"""
from __future__ import annotations

from typing import Iterable

from .loop_detect import detect_loop
from .loop_semantic import detect_error_loop
from .wal import WalCall


class CircuitOpen(Exception):
    """Circuit tripped (repeated failing calls). Runtime freeze signal."""


class TokenBurn(Exception):
    """Token budget exceeded."""


def _tokens(call: WalCall) -> int:
    """Token count: request UTF-8 bytes/4 estimate + response tokens.

    Response: prefer real `usage` from JSON / SSE; fallback to bytes//4 estimate; never raises.
    Request body remains conservative `bytes//4` estimate. Not authoritative.
    """
    req = call.request.request
    n = len((req.body or "").encode("utf-8")) // 4
    rec = call.response
    if rec is not None and rec.response is not None and rec.response.body:
        n += _response_tokens(rec.response.body)
    return n


def _response_tokens(body: str) -> int:
    """Response tokens from real usage if present (OpenAI total_tokens / Anthropic in+out / SSE last usage),
    else bytes//4 estimate. No exception."""
    try:
        # SSE stream: scan `data: {...}` lines (skip `data: [DONE]`); take last JSON that has `usage`.
        if body.lstrip().startswith("data:") or "\ndata:" in body or body.lstrip().startswith("event:"):
            sse_usage = _sse_usage_tokens(body)
            if sse_usage is not None:
                return sse_usage
            # no usage found in SSE -> estimate
        text = body.strip()
        if text.startswith("{"):
            import json
            data = json.loads(text)
            u = _usage_from_json(data)
            if u is not None:
                return u
    except Exception:
        pass
    return len(body.encode("utf-8")) // 4


def _usage_objects(data: Any) -> list[dict]:
    """Collect `usage` dicts: top-level `usage` + nested `message.usage`. No exception."""
    out: list[dict] = []
    if not isinstance(data, dict):
        return out
    u = data.get("usage")
    if isinstance(u, dict):
        out.append(u)
    msg = data.get("message")
    if isinstance(msg, dict):
        mu = msg.get("usage")
        if isinstance(mu, dict):
            out.append(mu)
    return out


def _usage_from_json(data: Any) -> int | None:
    """OpenAI `usage.total_tokens` or Anthropic `input_tokens + output_tokens` (incl. nested `message.usage`)."""
    usages = _usage_objects(data)
    for u in usages:
        total = u.get("total_tokens")
        if isinstance(total, int) and not isinstance(total, bool):
            return total
        inp = u.get("input_tokens"); out = u.get("output_tokens")
        has_in = isinstance(inp, int) and not isinstance(inp, bool)
        has_out = isinstance(out, int) and not isinstance(out, bool)
        if has_in or has_out:
            return (inp if has_in else 0) + (out if has_out else 0)
    return None


def _sse_usage_tokens(body: str) -> int | None:
    """SSE merge across ALL `data: {...}` events (skip `data: [DONE]`, skip bad lines; no exception).

    Per field take MAX across events: `total_tokens`, `input_tokens`, `output_tokens`; usage can be
    top-level or nested `message.usage`. Total = `total_tokens` if seen, else `input_tokens + output_tokens`.
    """
    max_total = None; max_in = None; max_out = None
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]" or not payload:
            continue
        try:
            import json
            data = json.loads(payload)
        except Exception:
            continue                          # kharab data line; rest still counts
        for u in _usage_objects(data):
            total = u.get("total_tokens")
            inp = u.get("input_tokens")
            out = u.get("output_tokens")
            if isinstance(total, int) and not isinstance(total, bool):
                max_total = total if max_total is None else max(max_total, total)
            if isinstance(inp, int) and not isinstance(inp, bool):
                max_in = inp if max_in is None else max(max_in, inp)
            if isinstance(out, int) and not isinstance(out, bool):
                max_out = out if max_out is None else max(max_out, out)
    if max_total is not None:
        return max_total
    if max_in is not None or max_out is not None:
        return (max_in or 0) + (max_out or 0)
    return None


class CircuitBreaker:
    """Offline circuit breaker over recorded WAL calls. `check(calls)`."""

    def __init__(self, repeat: int = 3, token_budget: int | None = None, ignore_fields=(),
                 semantic: bool = False):
        if repeat < 1:
            raise ValueError("repeat must be >=1")
        self.repeat = repeat
        self.token_budget = token_budget
        self.ignore_fields = tuple(ignore_fields)
        self.semantic = semantic
        self.frozen = False

    def check(self, calls: Iterable[WalCall]) -> int | None:
        """Return loop index if tripped -> `frozen=True` + raise `CircuitOpen`. None if safe."""
        calls = list(calls)
        # token-burn (only complete recorded; nothing invented)
        if self.token_budget is not None:
            spent = sum(_tokens(c) for c in calls)
            if spent > self.token_budget:
                self.frozen = True
                raise TokenBurn(f"token budget {self.token_budget} exceeded: {spent}")
        idx = (detect_error_loop(calls, repeat=self.repeat) if self.semantic
               else detect_loop(calls, repeat=self.repeat, ignore_fields=self.ignore_fields))
        if idx is not None:
            self.frozen = True
            raise CircuitOpen(f"loop detected at index {idx}; repeat={self.repeat}")
        return None

    def reset(self) -> None:
        self.frozen = False


class CircuitBreakerHook:
    """Optional runtime hook (NOT wired into proxy.py; no C1 change). Feed recorded calls; raise on trip."""

    def __init__(self, breaker: CircuitBreaker | None = None, on_trip=None):
        self.breaker = breaker or CircuitBreaker()
        self.on_trip = on_trip

    def feed(self, calls: Iterable[WalCall]) -> int | None:
        try:
            # TF-13: synthetic circuit responses never enter loop detection or token accounting.
            return self.breaker.check([c for c in calls if not _is_synthetic_circuit_response(c)])
        except (CircuitOpen, TokenBurn) as e:
            if self.on_trip is not None:
                self.on_trip(e)
            raise

    @property
    def frozen(self) -> bool:
        return self.breaker.frozen


CIRCUIT_HEADER = "X-CassetteAgent-Circuit"


def _is_synthetic_circuit_response(call: WalCall) -> bool:
    """True if `call` response is a synthetic circuit-open response (`X-CassetteAgent-Circuit: open`)."""
    rec = call.response
    if rec is None or rec.response is None:
        return False
    headers = rec.response.headers or {}
    try:
        items = headers.items()
    except AttributeError:
        items = headers
    for k, v in items:
        if str(k).lower() == CIRCUIT_HEADER.lower() and str(v) == "open":
            return True
    return False
