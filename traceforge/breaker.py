"""C3 Circuit Breaker (minimal, offline). Reuses `loop_detect.detect_loop`. No runtime inside proxy.

- repeated identical failing `(method,url,body_sha256)` `repeat` consecutive -> trip.
- `CircuitOpen`. recorded complete WAL; live pending NOT counted.
- token-burn guard: optional `token_budget`; `TokenBurn` on exceed.
- `frozen`. NOT modifying C1/C2. `RecordedError` not converted here.
"""
from __future__ import annotations

from typing import Iterable

from .loop_detect import detect_loop
from .wal import WalCall


class CircuitOpen(Exception):
    """Circuit tripped (repeated failing calls). Runtime freeze signal."""


class TokenBurn(Exception):
    """Token budget exceeded."""


def _tokens(call: WalCall) -> int:
    """Approx token count from recorded body lengths (chars/4). Not authoritative."""
    req = call.request.request
    n = len(req.body or "") // 4
    rec = call.response
    if rec is not None and rec.response is not None and rec.response.body:
        n += len(rec.response.body) // 4
    return n


class CircuitBreaker:
    """Offline circuit breaker over recorded WAL calls. `check(calls)`."""

    def __init__(self, repeat: int = 3, token_budget: int | None = None, ignore_fields=()):
        if repeat < 1:
            raise ValueError("repeat must be >=1")
        self.repeat = repeat
        self.token_budget = token_budget
        self.ignore_fields = tuple(ignore_fields)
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
        idx = detect_loop(calls, repeat=self.repeat, ignore_fields=self.ignore_fields)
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


CIRCUIT_HEADER = "X-TraceForge-Circuit"


def _is_synthetic_circuit_response(call: WalCall) -> bool:
    """True if `call` response is a synthetic circuit-open response (`X-TraceForge-Circuit: open`)."""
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
