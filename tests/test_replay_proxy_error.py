"""`response=null` (proxy/connection error) replay behavior.

A recorded proxy error must NOT become a fake HTTP response (no synthetic 200/5xx,
no body). replay() returns recorded error; replay_or_raise() raises RecordedError.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from agentcassette.replay import RecordedError, ReplayMiss, Replayer

URL = "https://api.example.com/x"


def request_line(seq: int) -> dict:
    return {"v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "http", "phase": "request", "step": None,
            "request": {"method": "GET", "url": URL, "headers": {}, "body": None, "body_encoding": "utf-8", "body_sha256": None}}


def error_response_line(seq: int, parent_seq: int, *, etype="proxy_error", msg="connection reset by peer") -> dict:
    return {"v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "http", "phase": "response", "step": None,
            "parent_seq": parent_seq, "response": None, "duration_ms": 12.3, "error": {"type": etype, "message": msg}}


class ReplayProxyErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_response_null_proxy_error_replays_connection_error_not_fake_http(self) -> None:
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(request_line(0)) + "\n")
            fh.write(json.dumps(error_response_line(1, 0)) + "\n")
        rp = Replayer.from_wal(self.path)

        # it IS a recorded match (not ReplayMiss) ...
        out = rp.replay("GET", URL)
        # ... but NOT a fake HTTP response
        self.assertFalse(out.response_present)        # inner response was null
        self.assertIsNone(out.status)                 # no synthesized status
        self.assertIsNone(out.body)                   # no synthesized body
        self.assertIsNone(out.body_sha256)
        self.assertEqual(out.headers, {})
        self.assertNotEqual(out.status, 200)          # not fake 200
        self.assertNotEqual(out.status, 500)          # not fake 5xx
        # recorded error surfaced faithfully
        self.assertTrue(out.has_error)
        assert out.error is not None
        self.assertEqual(out.error.type, "proxy_error")
        self.assertEqual(out.error.message, "connection reset by peer")
        self.assertEqual(out.duration_ms, 12.3)
        # NOT counted as incomplete (no body_complete=false / truncated); recorded error replayable
        self.assertEqual(len(rp.incomplete_calls()), 0)

        # connection-error semantics: raise, not return HTTP
        with self.assertRaises(RecordedError) as cm:
            rp2 = Replayer.from_wal(self.path)
            rp2.replay_or_raise("GET", URL)
        self.assertNotIsInstance(cm.exception, ReplayMiss)
        assert cm.exception.error is not None
        self.assertEqual(cm.exception.error.type, "proxy_error")

    def test_response_null_error_still_replayable_separate_from_replay_miss(self) -> None:
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(request_line(0)) + "\n")
            fh.write(json.dumps(error_response_line(1, 0, etype="timeout", msg="timed out")) + "\n")
        rp = Replayer.from_wal(self.path)
        out = rp.replay("GET", URL)          # recorded error served
        self.assertTrue(out.has_error)
        with self.assertRaises(ReplayMiss):  # an actually-unmatched request is ReplayMiss
            rp.replay("GET", URL + "/other")


if __name__ == "__main__":
    unittest.main()
