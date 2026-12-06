"""Replay rule for incomplete entries.

Confirms replay.py handling of `response=null` recorded errors AND incomplete
streaming entries (`body_complete=false` / `truncated=true`).

Finding being verified: previously `replay.py` ignored unknown streaming fields
and would serve an incomplete entry; `wal.py` now retains `body_complete`/
`truncated`, and `replay.py` does NOT serve incomplete entries. Recorded error
responses remain replayable.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from agentcassette.replay import ReplayMiss, Replayer
from agentcassette.wal import sha256_hex

URL = "https://api.anthropic.com/v1/messages"
BODY = b'{"messages":[]}'
REQ_SHA = sha256_hex(BODY)


def request_line(seq: int, event_id: str = "e") -> dict:
    return {
        "v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "llm", "phase": "request",
        "step": None, "event_id": event_id,
        "request": {"method": "POST", "url": URL, "headers": {}, "body": BODY.decode(),
                    "body_encoding": "utf-8", "body_sha256": REQ_SHA},
    }


def response_line(seq: int, parent_seq: int, *, event_id="e", inner=None, error=None,
                  body_complete=None, truncated=None, streamed=None) -> dict:
    d = {
        "v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "llm", "phase": "response",
        "step": None, "event_id": event_id, "parent_seq": parent_seq,
        "response": inner, "duration_ms": 1.0, "error": error,
    }
    if body_complete is not None:
        d["body_complete"] = body_complete
    if truncated is not None:
        d["truncated"] = truncated
    if streamed is not None:
        d["streamed"] = streamed
    return d


class ReplayIncompleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, lines: list[dict]) -> str:
        with open(self.path, "w", encoding="utf-8") as fh:
            for l in lines:
                fh.write(json.dumps(l) + "\n")
        return self.path

    def _inner(self, body="ok"):
        return {"status": 200, "headers": {}, "body": body, "body_encoding": "utf-8", "body_sha256": sha256_hex(body.encode())}

    # --- response=null recorded error entries kaise handle hoti hain ---
    def test_response_null_recorded_error_entry_is_replayable(self) -> None:
        # recorded error: response=null + error, NO body_complete -> replayable (recorded error)
        p = self.write([
            request_line(0),
            response_line(1, 0, inner=None, error={"type": "timeout", "message": "boom"}),
        ])
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 1)
        out = rp.replay("POST", URL, body=BODY)
        self.assertFalse(out.response_present)   # inner response null
        self.assertTrue(out.has_error)
        assert out.error is not None
        self.assertEqual(out.error.type, "timeout")
        self.assertEqual(len(rp.incomplete_calls()), 0)

    def test_request_with_no_response_line_is_not_served(self) -> None:
        p = self.write([request_line(0)])  # no response line
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 0)
        self.assertEqual(len(rp.incomplete_calls()), 1)
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL, body=BODY)

    # --- incomplete streaming entries NOT served ---
    def test_body_complete_false_entry_is_not_served(self) -> None:
        p = self.write([
            request_line(0),
            response_line(1, 0, inner=self._inner("ab"), error={"type": "proxy_error", "message": "reset"},
                          body_complete=False, streamed=True),
        ])
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 0, "incomplete stream not indexed for replay")
        self.assertEqual(rp.keys(), [], "incomplete stream not advertised as replayable")
        self.assertEqual(len(rp.incomplete_calls()), 1, "incomplete surfaced, not silently served")
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL, body=BODY)

    def test_truncated_entry_is_not_served(self) -> None:
        p = self.write([
            request_line(0),
            response_line(1, 0, inner=self._inner("abcd"), body_complete=True, truncated=True, streamed=True),
        ])
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 0)
        self.assertEqual(len(rp.incomplete_calls()), 1)
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL, body=BODY)

    def test_body_complete_true_truncated_false_is_served(self) -> None:
        p = self.write([
            request_line(0),
            response_line(1, 0, inner=self._inner("abc"), body_complete=True, truncated=False, streamed=True),
        ])
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 1)
        out = rp.replay("POST", URL, body=BODY)
        self.assertEqual(out.body, "abc")
        self.assertEqual(len(rp.incomplete_calls()), 0)

    def test_response_null_without_error_is_not_served(self) -> None:
        p = self.write([request_line(0), response_line(1, 0, inner=None, error=None)])
        rp = Replayer.from_wal(p)
        self.assertEqual(rp.total_recorded(), 0)
        self.assertEqual(len(rp.incomplete_calls()), 1)
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL, body=BODY)

    def test_streaming_fields_retained_by_wal_and_replay(self) -> None:
        p = self.write([
            request_line(0),
            response_line(1, 0, inner=self._inner("abc"), body_complete=True, truncated=False, streamed=True),
        ])
        calls = __import__("agentcassette.wal", fromlist=["load_calls"]).load_calls(p)
        rec = calls[0].response
        assert rec is not None
        self.assertIs(rec.body_complete, True)
        self.assertIs(rec.truncated, False)
        self.assertIs(rec.streamed, True)


if __name__ == "__main__":
    unittest.main()
