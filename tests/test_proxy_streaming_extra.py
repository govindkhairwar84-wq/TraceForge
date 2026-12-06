"""Extra streaming tests: SSE-only trigger (no chunked), gzip, b""+response, no-b"" finalize.

Synthetic flows; no network. Reuses synthetic types from test_proxy_streaming.
"""
from __future__ import annotations

import base64
import gzip
import json
import os
import tempfile
import unittest

from cassetteagent.proxy import CassetteAgentRecorder

from tests.test_proxy_streaming import ALLOWED, REQ_BODY, URL, StreamFlow, StreamRequest, StreamResponse


class StreamingTriggerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")
        self.rec = CassetteAgentRecorder(self.path, run_id="t", allowed_hosts=[ALLOWED])

    def tearDown(self) -> None:
        try:
            self.rec.done()
        except Exception:
            pass
        self._tmp.cleanup()

    def lines(self) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(s) for s in fh.read().splitlines() if s.strip()]

    def _resp_lines(self) -> list[dict]:
        return [l for l in self.lines() if l["phase"] == "response"]

    # --- point 1: chunked JSON must NOT trigger streaming; non-streaming unchanged ---
    def test_chunked_json_is_not_streaming(self) -> None:
        req = StreamRequest(raw_content=b'{"x":1}', content=b'{"x":1}')
        resp = StreamResponse(
            status_code=200,
            headers={"content-type": "application/json", "transfer-encoding": "chunked"},
            raw_content=b'{"ok":true}', content=b'{"ok":true}', stream=False,
        )
        self.rec.request(StreamFlow(id="cj", request=req, response=None))
        flow = StreamFlow(id="cj", request=req, response=resp)
        self.rec.responseheaders(flow)
        self.assertIs(resp.stream, False, "chunked JSON must NOT attach streaming callable")
        self.rec.response(flow)
        lines = self.lines()
        self.assertEqual([l["phase"] for l in lines], ["request", "response"])
        out = self._resp_lines()[0]
        self.assertEqual(out["response"]["body"], '{"ok":true}')
        self.assertNotIn("streamed", out)          # not streaming
        self.assertNotIn("body_complete", out)
        self.assertNotIn("truncated", out)

    def test_only_event_stream_triggers_streaming_not_chunked(self) -> None:
        # transfer-encoding chunked + application/json -> not streaming
        resp = StreamResponse(status_code=200, headers={"content-type": "application/json", "transfer-encoding": "chunked"}, stream=False)
        self.rec.request(StreamFlow(id="t1", request=StreamRequest(), response=None))
        f1 = StreamFlow(id="t1", request=StreamRequest(), response=resp)
        self.rec.responseheaders(f1)
        self.assertIs(resp.stream, False)
        self.rec.response(f1)
        # content-type text/event-stream -> streaming callable
        resp2 = StreamResponse(status_code=200, headers={"content-type": "text/event-stream"}, stream=False)
        self.rec.request(StreamFlow(id="t2", request=StreamRequest(), response=None))
        f2 = StreamFlow(id="t2", request=StreamRequest(), response=resp2)
        self.rec.responseheaders(f2)
        self.assertTrue(callable(resp2.stream))

    # --- point 4a: b"" then response hook -> exactly one line ---
    def test_end_chunk_then_response_hook_single_line(self) -> None:
        req = StreamRequest(raw_content=REQ_BODY, content=REQ_BODY)
        resp = StreamResponse(status_code=200, headers={"content-type": "text/event-stream"}, raw_content=None, content=None, stream=False)
        self.rec.request(StreamFlow(id="e1", request=req, response=None))
        flow = StreamFlow(id="e1", request=req, response=resp)
        self.rec.responseheaders(flow)
        stream = resp.stream
        stream(b"data: hi\n\n")
        stream(b"")                     # end chunk
        self.assertEqual(len(self._resp_lines()), 1)
        # response hook fires afterwards on streamed flow; must NOT duplicate
        resp.raw_content = b""; resp.content = b""
        self.rec.response(flow)
        self.assertEqual(len(self._resp_lines()), 1, "no duplicate after b'' + response")
        self.assertEqual(len(self.lines()), 2)
        self.assertIs(self._resp_lines()[0]["end_chunk_seen"], True)
        self.assertIs(self._resp_lines()[0]["body_complete"], True)

    # --- point 4b: b"" never arrives, response hook finalizes -> body_complete=? ---
    def test_no_end_chunk_response_hook_finalize_body_complete(self) -> None:
        req = StreamRequest(raw_content=REQ_BODY, content=REQ_BODY)
        resp = StreamResponse(status_code=200, headers={"content-type": "text/event-stream"}, raw_content=None, content=None, stream=False)
        self.rec.request(StreamFlow(id="n1", request=req, response=None))
        flow = StreamFlow(id="n1", request=req, response=resp)
        self.rec.responseheaders(flow)
        stream = resp.stream
        stream(b"abc")
        # NOTE: b"" end chunk NEVER sent; response hook finalizes
        resp.raw_content = b""; resp.content = b""
        self.rec.response(flow)
        lines = self.lines()
        self.assertEqual([l["phase"] for l in lines], ["request", "response"])
        out = self._resp_lines()[0]
        self.assertEqual(out["response"]["body"], "abc")
        self.assertIs(out["body_complete"], True)        # response hook means body complete
        self.assertIs(out["end_chunk_seen"], False)      # but no explicit b"" observed
        self.assertIs(out["streamed"], True)
        self.assertEqual(len(self._resp_lines()), 1)

    # --- point 2: gzip — raw + content-encoding stored; skip SSE parse on encoded body ---
    def test_gzip_streaming_raw_and_content_encoding_skip_sse(self) -> None:
        sse = b"event: message\ndata: {\"x\":1}\n\n"
        gz = gzip.compress(sse)
        req = StreamRequest(raw_content=REQ_BODY, content=REQ_BODY)
        resp = StreamResponse(
            status_code=200,
            headers={"content-type": "text/event-stream", "content-encoding": "gzip"},
            raw_content=None, content=None, stream=False,
        )
        self.rec.request(StreamFlow(id="g1", request=req, response=None))
        flow = StreamFlow(id="g1", request=req, response=resp)
        self.rec.responseheaders(flow)
        self.assertTrue(callable(resp.stream))
        stream = resp.stream
        # split compressed bytes across chunks; forwarded unchanged
        self.assertEqual(stream(gz[:5]), gz[:5])
        stream(gz[5:])
        stream(b"")
        out = self._resp_lines()[0]
        # raw (compressed) bytes preserved losslessly; not SSE-parsed kachra
        self.assertEqual(out["response"]["body_encoding"], "base64")
        self.assertEqual(base64.b64decode(out["response"]["body"]), gz)
        self.assertEqual(out["content_encoding"], "gzip")
        self.assertIs(out.get("sse"), True)
        self.assertEqual(out["sse_events"], [])           # skip parsing on encoded body

    def test_gzip_non_streaming_raw_and_content_encoding_stored(self) -> None:
        payload = b'{"ok":true}'
        gz = gzip.compress(payload)
        req = StreamRequest(raw_content=b'{"x":1}', content=b'{"x":1}')
        resp = StreamResponse(status_code=200, headers={"content-type": "application/json", "content-encoding": "gzip"},
                              raw_content=gz, content=payload, stream=False)  # raw vs decoded
        self.rec.request(StreamFlow(id="g2", request=req, response=None))
        self.rec.response(StreamFlow(id="g2", request=req, response=resp))
        out = self._resp_lines()[0]
        # raw_content (compressed) preserved; content-encoding recorded in headers
        self.assertEqual(base64.b64decode(out["response"]["body"]), gz)
        self.assertEqual(out["response"]["headers"].get("content-encoding"), "gzip")


if __name__ == "__main__":
    unittest.main()
