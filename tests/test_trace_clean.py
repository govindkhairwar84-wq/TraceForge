"""Tests for agentcassette.trace_clean. Synthetic WalCalls; no network; no mitmproxy."""
from __future__ import annotations

import unittest

from agentcassette.trace_clean import split_incomplete
from agentcassette.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord


def make_call(seq=0, *, url="https://x", response_line=True, inner_response=True,
              body_complete=None, truncated=None, error=None, status=200) -> WalCall:
    req = WalRequestRecord(seq=seq * 2, ts="t", run_id="r", kind="http", step=seq,
                           request=WalRequest(method="GET", url=url, headers={}, body=None,
                                              body_encoding="utf-8", body_sha256=None))
    if not response_line:
        return WalCall(request=req, response=None)
    inner = WalResponse(status=status, headers={}, body="ok", body_encoding="utf-8", body_sha256=None) if inner_response else None
    rec = WalResponseRecord(seq=seq * 2 + 1, ts="t", run_id="r", kind="http", parent_seq=seq * 2,
                            response=inner, duration_ms=1.0, error=error, step=seq,
                            body_complete=body_complete, truncated=truncated)
    return WalCall(request=req, response=rec)


class SplitIncompleteTests(unittest.TestCase):
    # 1. all complete -> dropped []
    def test_all_complete_dropped_empty(self) -> None:
        calls = [make_call(0), make_call(1), make_call(2)]
        complete, dropped = split_incomplete(calls)
        self.assertEqual(len(complete), 3)
        self.assertEqual(dropped, [])

    # 2. response None without error -> "no_response"
    def test_response_none_without_error_no_response(self) -> None:
        # no response line
        c1, d1 = split_incomplete([make_call(0, response_line=False)])
        self.assertEqual(c1, [])
        self.assertEqual(d1, [(0, "no_response")])
        # inner response=null without error
        c2, d2 = split_incomplete([make_call(0, inner_response=False, error=None)])
        self.assertEqual(c2, [])
        self.assertEqual(d2, [(0, "no_response")])

    # 3. body_complete False and truncated True -> separate reasons
    def test_body_complete_false_and_truncated_reasons(self) -> None:
        calls = [
            make_call(0, body_complete=False),
            make_call(1, truncated=True),
        ]
        complete, dropped = split_incomplete(calls)
        self.assertEqual(complete, [])
        self.assertEqual(dropped, [(0, "body_incomplete"), (1, "truncated")])

    # 4. recorded error (response null + error) -> complete
    def test_recorded_error_response_null_with_error_is_complete(self) -> None:
        call = make_call(0, inner_response=False, error={"type": "proxy_error", "message": "reset"})
        complete, dropped = split_incomplete([call])
        self.assertEqual(complete, [call])
        self.assertEqual(dropped, [])

    # 5. body_complete=False AND truncated=True -> ONE entry, reason per docstring priority
    def test_both_flags_one_entry_priority_reason(self) -> None:
        calls = [make_call(0, body_complete=False, truncated=True)]
        complete, dropped = split_incomplete(calls)
        self.assertEqual(complete, [])
        self.assertEqual(len(dropped), 1)                 # sirf EK entry
        self.assertEqual(dropped, [(0, "body_incomplete")])  # body_incomplete before truncated

    # 6. public is_incomplete_call == private _is_incomplete_call
    def test_public_alias_matches_private(self) -> None:
        from agentcassette import shrink
        calls = [
            make_call(0),                                                   # complete
            make_call(1, response_line=False),                              # no_response
            make_call(2, body_complete=False),                              # body_incomplete
            make_call(3, inner_response=False, error={"type": "x", "message": "y"}),  # recorded error
        ]
        for c in calls:
            self.assertEqual(shrink.is_incomplete_call(c), shrink._is_incomplete_call(c))
        self.assertEqual([shrink.is_incomplete_call(c) for c in calls], [False, True, True, False])


if __name__ == "__main__":
    unittest.main()
