"""Tests for cassetteagent.loop_detect. Synthetic WalCalls; no network; no mitmproxy; pure."""
from __future__ import annotations

import unittest

from cassetteagent.loop_detect import detect_loop
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord

URL = "https://api.example.com/tool"
BODY_SHA = "deadbeef"


def call(*, method="POST", url=URL, body_sha256=BODY_SHA, status=500,
         response_line=True, inner_response=True, error=None) -> WalCall:
    req = WalRequestRecord(
        seq=0, ts="t", run_id="r", kind="tool", step=None,
        request=WalRequest(method=method, url=url, headers={}, body="{}",
                           body_encoding="utf-8", body_sha256=body_sha256),
    )
    if not response_line:
        return WalCall(request=req, response=None)          # no response line
    inner = WalResponse(status=status, headers={}, body="x", body_encoding="utf-8", body_sha256=None) if inner_response else None
    rec = WalResponseRecord(seq=1, ts="t", run_id="r", kind="tool", parent_seq=0,
                            response=inner, duration_ms=1.0, error=error, step=None)
    return WalCall(request=req, response=rec)


def failing(**kw) -> WalCall:
    kw.setdefault("status", 500)
    return call(**kw)


def ok(**kw) -> WalCall:
    kw.setdefault("status", 200)
    return call(**kw)


class LoopDetectTests(unittest.TestCase):
    # 1. 3 same failing consecutive -> index 2
    def test_three_same_failing_index_2(self) -> None:
        calls = [failing(), failing(), failing()]
        self.assertEqual(detect_loop(calls), 2)

    # 2. 2 same failing + 1 alag + 1 same failing -> None (reset)
    def test_intervening_different_call_resets(self) -> None:
        calls = [failing(), failing(), ok(url="https://other"), failing()]
        self.assertIsNone(detect_loop(calls))
        # explicitly "koi alag call" (different identity failing too) resets
        calls2 = [failing(), failing(), failing(url="https://other"), failing()]
        self.assertIsNone(detect_loop(calls2))

    # 3. same call 3x status 200 -> None
    def test_same_call_three_times_status_200_none(self) -> None:
        calls = [ok(), ok(), ok()]
        self.assertIsNone(detect_loop(calls))

    # 4. response=None wali 3 same calls -> index 2
    def test_response_none_three_same_index_2(self) -> None:
        # no response line
        calls = [call(response_line=False), call(response_line=False), call(response_line=False)]
        self.assertEqual(detect_loop(calls), 2)
        # inner response=null (no error)
        calls2 = [call(inner_response=False, error=None), call(inner_response=False, error=None), call(inner_response=False, error=None)]
        self.assertEqual(detect_loop(calls2), 2)

    # 5. repeat=2 + 2 same failing -> index 1
    def test_repeat_2_two_same_failing_index_1(self) -> None:
        calls = [failing(), failing()]
        self.assertEqual(detect_loop(calls, repeat=2), 1)

    # 6. fail, fail, success (same call, status 200), fail -> None (success resets)
    def test_success_between_failures_resets(self) -> None:
        calls = [failing(), failing(), ok(), failing()]
        self.assertIsNone(detect_loop(calls))

    # 7. repeat=0 and repeat=-1 -> ValueError
    def test_repeat_below_1_raises_value_error(self) -> None:
        calls = [failing(), failing(), failing()]
        with self.assertRaises(ValueError):
            detect_loop(calls, repeat=0)
        with self.assertRaises(ValueError):
            detect_loop(calls, repeat=-1)

    # 8. body_sha256=None wali 3 same failing calls -> index 2
    def test_body_sha256_none_three_same_failing_index_2(self) -> None:
        calls = [call(body_sha256=None), call(body_sha256=None), call(body_sha256=None)]
        self.assertEqual(detect_loop(calls), 2)

    # 9. khaali list -> None
    def test_empty_list_none(self) -> None:
        self.assertIsNone(detect_loop([]))


if __name__ == "__main__":
    unittest.main()
