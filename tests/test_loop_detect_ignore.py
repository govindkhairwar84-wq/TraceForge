"""detect_loop ignore_fields. synthetic; no body values in reports."""
from __future__ import annotations

import json
import unittest

from cassetteagent.loop_detect import detect_loop
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord, sha256_hex

URL = "https://x"


def _call(timestamp, messages=None, model="claude", status=500):
    body = {"model": model, "messages": messages or [{"role": "user", "content": "hi"}], "timestamp": timestamp}
    raw = json.dumps(body).encode()
    req = WalRequestRecord(seq=0, ts="", run_id="", kind="http",
        request=WalRequest(method="POST", url=URL, body=raw.decode(), body_sha256=sha256_hex(raw)))
    resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0, response=WalResponse(status=status, body="e"))
    return WalCall(request=req, response=resp)


class IgnoreFieldsTests(unittest.TestCase):
    def test_ignore_timestamp_three_same_failing_index2(self) -> None:
        calls = [_call("t1"), _call("t2"), _call("t3")]
        self.assertEqual(detect_loop(calls, repeat=3, ignore_fields=("timestamp",)), 2)

    def test_default_no_ignore_none(self) -> None:
        calls = [_call("t1"), _call("t2"), _call("t3")]
        self.assertIsNone(detect_loop(calls, repeat=3))            # purana behavior
        self.assertIsNone(detect_loop(calls, repeat=3, ignore_fields=()))

    def test_never_ignore_model_valueerror(self) -> None:
        calls = [_call("t1"), _call("t1"), _call("t1")]
        with self.assertRaises(ValueError):
            detect_loop(calls, repeat=3, ignore_fields=("model",))

    def test_semantic_change_messages_not_loop_even_ignore_timestamp(self) -> None:
        calls = [_call("t1", messages=[{"role": "user", "content": "a"}]),
                 _call("t2", messages=[{"role": "user", "content": "b"}]),
                 _call("t3", messages=[{"role": "user", "content": "c"}])]
        self.assertIsNone(detect_loop(calls, repeat=3, ignore_fields=("timestamp",)))   # messages semantic


if __name__ == "__main__":
    unittest.main()
