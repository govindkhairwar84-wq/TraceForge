"""Tests for agentcassette.shrink. Synthetic WalCalls; tempfile; no network; no mitmproxy."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from agentcassette.shrink import shrink_calls, write_calls
from agentcassette.wal import (
    WalCall,
    WalRequest,
    WalRequestRecord,
    WalResponse,
    WalResponseRecord,
    load_calls,
    read_records,
)

SECRET = "Bearer fake-secret-token-123"


def make_call(seq: int, *, url: str = "https://x", kind: str = "http",
              req_headers: dict | None = None, resp_headers: dict | None = None,
              req_body: str | None = None, resp_body: str = "ok", status: int = 200) -> WalCall:
    req = WalRequestRecord(
        seq=seq * 2, ts="2026-12-01T00:00:00Z", run_id="r", kind=kind, step=seq,
        request=WalRequest(method="GET", url=url, headers=dict(req_headers or {}),
                           body=req_body, body_encoding="utf-8", body_sha256=None),
    )
    inner = WalResponse(status=status, headers=dict(resp_headers or {}), body=resp_body,
                        body_encoding="utf-8", body_sha256=None)
    resp = WalResponseRecord(seq=seq * 2 + 1, ts="2026-12-01T00:00:01Z", run_id="r", kind=kind,
                             parent_seq=seq * 2, response=inner, duration_ms=1.0, error=None, step=seq)
    return WalCall(request=req, response=resp)


class ShrinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # 1. 10 synthetic calls, failure iff call 3 and call 8 -> shrink to 2
    def test_shrink_calls_two_culprits(self) -> None:
        calls = [make_call(i, url=f"https://x/{i}") for i in range(10)]

        def failing(sub: list[WalCall]) -> bool:
            urls = {c.request.request.url for c in sub}
            return "https://x/3" in urls and "https://x/8" in urls

        result, calls_made = shrink_calls(calls, failing)
        self.assertEqual(len(result), 2)
        self.assertEqual(sorted(c.request.request.url for c in result), ["https://x/3", "https://x/8"])
        self.assertGreater(calls_made, 0)

    # 2. write_calls then read_records: same calls back
    def test_write_calls_roundtrip_read_records(self) -> None:
        calls = [make_call(i, url=f"https://x/{i}", kind="http", resp_body=f"body{i}", status=200 + i) for i in range(3)]
        path = os.path.join(self.dir, "out.wal")
        write_calls(calls, path)
        recs = list(read_records(path))
        self.assertEqual([r.phase for r in recs], ["request", "response"] * 3)
        back = load_calls(path)
        self.assertEqual(len(back), len(calls))
        for orig, got in zip(calls, back):
            o_req, g_req = orig.request.request, got.request.request
            self.assertEqual(g_req.method, o_req.method)
            self.assertEqual(g_req.url, o_req.url)
            self.assertEqual(g_req.headers, o_req.headers)
            self.assertEqual(orig.request.kind, got.request.kind)
            self.assertEqual(orig.request.step, got.request.step)
            assert got.response is not None and orig.response is not None
            self.assertEqual(got.response.response.status, orig.response.response.status)  # type: ignore[union-attr]
            self.assertEqual(got.response.response.body, orig.response.response.body)      # type: ignore[union-attr]
            self.assertEqual(got.response.kind, orig.response.kind)
            self.assertEqual(got.response.parent_seq, got.request.seq)

    # 3. no API-key-like text after write_calls; sensitive headers redacted
    def test_no_api_key_text_sensitive_headers_redacted(self) -> None:
        calls = [make_call(
            0, url="https://api.anthropic.com/v1/messages",
            req_headers={"Authorization": SECRET, "x-api-key": SECRET, "content-type": "application/json"},
            resp_headers={"content-type": "application/json"},
        )]
        path = os.path.join(self.dir, "secrets.wal")
        write_calls(calls, path)
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
        self.assertNotIn(SECRET, raw)                 # secret not recorded
        self.assertNotIn("fake-secret-token-123", raw)
        self.assertNotIn("Bearer fake", raw)
        self.assertIn("[REDACTED]", raw)              # redaction marker present
        # header NAME preserved, value redacted
        rec = json.loads(raw.splitlines()[0])
        self.assertEqual(rec["request"]["headers"].get("Authorization"), "[REDACTED]")
        self.assertEqual(rec["request"]["headers"].get("x-api-key"), "[REDACTED]")
        self.assertEqual(rec["request"]["headers"].get("content-type"), "application/json")


    # 4. incomplete call (body_complete=False) -> write_calls rejects with ValueError (not served)
    def test_incomplete_body_complete_false_rejected(self) -> None:
        call = make_call(0, url="https://x/incomplete")
        assert call.response is not None
        call.response.body_complete = False      # incomplete stream
        path = os.path.join(self.dir, "inc_bc.wal")
        with self.assertRaises(ValueError):
            write_calls([call], path)

    # 5. truncated=True call -> same rejection
    def test_truncated_true_rejected(self) -> None:
        call = make_call(0, url="https://x/truncated")
        assert call.response is not None
        call.response.truncated = True           # memory cap; partial body
        path = os.path.join(self.dir, "inc_tr.wal")
        with self.assertRaises(ValueError):
            write_calls([call], path)

    # 6. complete call behavior unchanged
    def test_complete_call_behavior_unchanged(self) -> None:
        call = make_call(0, url="https://x/complete", resp_body="ok", status=200)
        assert call.response is not None
        call.response.body_complete = True       # complete stream
        call.response.truncated = False
        call.response.streamed = True
        path = os.path.join(self.dir, "complete.wal")
        write_calls([call], path)                # no error
        back = load_calls(path)
        self.assertEqual(len(back), 1)
        assert back[0].response is not None
        self.assertEqual(back[0].response.response.body, "ok")          # type: ignore[union-attr]
        self.assertEqual(back[0].request.request.url, "https://x/complete")


if __name__ == "__main__":
    unittest.main()
