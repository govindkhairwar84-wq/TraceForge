"""Opt-in semantic error-loop tests. Synthetic WAL calls; no network."""
from __future__ import annotations

import unittest

from agentcassette.breaker import CircuitBreaker, CircuitOpen
from agentcassette.loop_semantic import detect_error_loop
from agentcassette.wal import WalCall, WalError, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord


def _call(seq: int, *, status: int | None = 500, body: str = "", error: str | None = None,
          req_body: str = "same", url: str = "https://x") -> WalCall:
    req = WalRequestRecord(seq=seq * 2, ts="", run_id="", kind="http",
                           request=WalRequest(method="POST", url=url, body=req_body))
    resp = WalResponseRecord(
        seq=seq * 2 + 1, ts="", run_id="", kind="http", parent_seq=req.seq,
        response=WalResponse(status=status, body=body) if status is not None else None,
        error=WalError(type="error", message=error) if error is not None else None,
    )
    return WalCall(request=req, response=resp)


class SemanticLoopTests(unittest.TestCase):
    def test_similar_errors_loop(self) -> None:
        calls = [_call(i, body=f"rate limit exceeded; retry after {i} seconds") for i in range(5)]
        self.assertEqual(detect_error_loop(calls), 4)

    def test_different_errors_no_loop(self) -> None:
        texts = ["connection refused", "invalid api key", "model not found",
                 "quota exhausted", "tls handshake failed"]
        calls = [_call(i, body=t) for i, t in enumerate(texts)]
        self.assertIsNone(detect_error_loop(calls))

    def test_success_in_between_resets(self) -> None:
        calls = [_call(i, body="server overloaded") for i in range(4)]
        calls.append(_call(4, status=200, body="ok"))
        calls += [_call(5 + i, body="server overloaded") for i in range(4)]
        self.assertIsNone(detect_error_loop(calls))

    def test_repeat_below_five_no_loop(self) -> None:
        calls = [_call(i, body="server overloaded") for i in range(4)]
        self.assertIsNone(detect_error_loop(calls))

    def test_request_body_changed_but_error_same_still_loops(self) -> None:
        calls = [_call(i, body="same upstream failure", req_body=f"request-{i}") for i in range(5)]
        self.assertEqual(detect_error_loop(calls), 4)

    def test_empty_error_text_no_loop(self) -> None:
        calls = [_call(i, body="") for i in range(5)]
        self.assertIsNone(detect_error_loop(calls))

    def test_circuit_breaker_semantic_is_opt_in(self) -> None:
        calls = [_call(i, body=f"upstream exploded {i}", url=f"https://x/{i}") for i in range(5)]
        CircuitBreaker(repeat=5).check(calls)          # exact matcher: different URLs, no trip
        with self.assertRaises(CircuitOpen):
            CircuitBreaker(repeat=5, semantic=True).check(calls)


if __name__ == "__main__":
    unittest.main()
