"""C3 CircuitBreaker. Synthetic; no network; no C1/C2 modify."""
from __future__ import annotations

import unittest

from cassetteagent.breaker import CircuitBreaker, CircuitBreakerHook, CircuitOpen, TokenBurn, _response_tokens, _tokens
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord


def failing(seq=0, url="https://x", method="GET", sha=None, body="x", status=500):
    req = WalRequestRecord(seq=seq * 2, ts="t", run_id="r", kind="http", step=None,
                           request=WalRequest(method=method, url=url, headers={}, body=body, body_encoding="utf-8", body_sha256=sha))
    rec = WalResponseRecord(seq=seq * 2 + 1, ts="t", run_id="r", kind="http", parent_seq=seq * 2,
                            response=WalResponse(status=status, headers={}, body="e", body_encoding="utf-8", body_sha256=None),
                            duration_ms=1.0, error=None, step=None)
    return WalCall(request=req, response=rec)


class BreakerTests(unittest.TestCase):
    def test_loop_trips(self):
        b = CircuitBreaker(repeat=3)
        with self.assertRaises(CircuitOpen):
            b.check([failing(0), failing(1), failing(2)])
        self.assertTrue(b.frozen)

    def test_safe_no_trip(self):
        b = CircuitBreaker(repeat=3)
        self.assertIsNone(b.check([failing(0), failing(1, status=200)]))
        self.assertFalse(b.frozen)

    def test_token_burn(self):
        b = CircuitBreaker(token_budget=1)
        with self.assertRaises(TokenBurn):
            b.check([failing(0, body="x" * 100, status=200)])
        self.assertTrue(b.frozen)

    def test_token_estimate_uses_utf8_bytes(self):
        # "é" is 2 UTF-8 bytes: request 4 chars = 8 bytes -> 2 tokens
        # (response body "e" in failing() contributes 0). Code-point count
        # would give 1 token here.
        self.assertEqual(_tokens(failing(0, body="é" * 4, status=200)), 2)
        self.assertEqual(_response_tokens("é" * 8), 4)

    def test_reset(self):
        b = CircuitBreaker(repeat=2)
        with self.assertRaises(CircuitOpen):
            b.check([failing(0), failing(1)])
        b.reset(); self.assertFalse(b.frozen)




class SyntheticCircuitFilterTests(unittest.TestCase):
    """TF-13: synthetic 503 (X-CassetteAgent-Circuit: open) never enters CircuitBreakerHook accounting."""

    def _synthetic(self, url="u"):
        from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord
        req = WalRequestRecord(seq=0, ts="", run_id="", kind="http", request=WalRequest(method="GET", url=url))
        resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0,
                                 response=WalResponse(status=503, headers={"X-CassetteAgent-Circuit": "open"}, body="circuit open"))
        return WalCall(request=req, response=resp)

    def test_synthetic_503_not_loop_or_token(self) -> None:
        h = CircuitBreakerHook(CircuitBreaker(repeat=3, token_budget=1))
        # would trip TokenBurn + CircuitOpen if synthetic counted; it must not
        h.feed([self._synthetic(), self._synthetic(), self._synthetic()])
        self.assertFalse(h.frozen)

if __name__ == "__main__":
    unittest.main()

class HookTests(unittest.TestCase):
    def test_hook_feed_trip_and_callback(self):
        seen=[]; h=CircuitBreakerHook(CircuitBreaker(repeat=2), on_trip=lambda e: seen.append(e))
        with self.assertRaises(CircuitOpen): h.feed([failing(0), failing(1)])
        self.assertTrue(h.frozen); self.assertEqual(len(seen),1)




class SyntheticCircuitFilterTests(unittest.TestCase):
    """TF-13: synthetic 503 (X-CassetteAgent-Circuit: open) never enters CircuitBreakerHook accounting."""

    def _synthetic(self, url="u"):
        from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord
        req = WalRequestRecord(seq=0, ts="", run_id="", kind="http", request=WalRequest(method="GET", url=url))
        resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0,
                                 response=WalResponse(status=503, headers={"X-CassetteAgent-Circuit": "open"}, body="circuit open"))
        return WalCall(request=req, response=resp)

    def test_synthetic_503_not_loop_or_token(self) -> None:
        h = CircuitBreakerHook(CircuitBreaker(repeat=3, token_budget=1))
        # would trip TokenBurn + CircuitOpen if synthetic counted; it must not
        h.feed([self._synthetic(), self._synthetic(), self._synthetic()])
        self.assertFalse(h.frozen)

if __name__ == "__main__":
    unittest.main()
