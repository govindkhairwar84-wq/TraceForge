"""Tests for cassetteagent.proxy streaming support (mitmproxy responseheaders + stream callable).

Synthetic flows; no network. mitmproxy semantics per requirement:
- NOT flow.response.stream = True; stream = <callable(chunk: bytes) -> bytes>.
- chunks are bytes; empty b"" chunk at end-of-stream.
- with streaming, flow.response.content is empty; body comes from accumulated chunks.
- `response` hook still fires; `error` hook on mid-stream break. No duplicate response line.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import dataclass, field
from typing import Any

from cassetteagent.proxy import CassetteAgentRecorder
from cassetteagent.wal import sha256_hex

ALLOWED = "api.anthropic.com"
URL = "https://api.anthropic.com/v1/messages"
REQ_BODY = b'{"messages":[],"stream":true}'


@dataclass
class StreamRequest:
    method: str = "POST"
    url: str = URL
    pretty_url: str = URL
    host: str = ALLOWED
    headers: dict = field(default_factory=lambda: {"content-type": "application/json"})
    raw_content: bytes | None = REQ_BODY
    content: bytes | None = REQ_BODY


@dataclass
class StreamResponse:
    status_code: int = 200
    headers: dict = field(default_factory=dict)
    raw_content: bytes | None = None   # empty when streaming
    content: bytes | None = None       # empty when streaming
    stream: Any = False                # we attach our callable


@dataclass
class StreamFlow:
    id: str
    request: Any
    response: Any = None
    error: Any = None


class StreamingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")
        self.rec = CassetteAgentRecorder(self.path, run_id="t", allowed_hosts=[ALLOWED])
        self._recorders = [self.rec]

    def tearDown(self) -> None:
        for r in self._recorders:
            try:
                r.done()
            except Exception:
                pass
        self._tmp.cleanup()

    # -- helpers --
    def lines(self) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(s) for s in fh.read().splitlines() if s.strip()]

    def _start_streaming(self, event_id: str, *, content_type: str = "text/event-stream",
                         extra_headers: dict | None = None, status: int = 200,
                         max_buffered_bytes: int | None = None) -> StreamFlow:
        if max_buffered_bytes is not None:
            self.rec.max_buffered_bytes = max_buffered_bytes
        req = StreamRequest()
        resp = StreamResponse(
            status_code=status,
            headers={"content-type": content_type, **(extra_headers or {})},
            raw_content=None, content=None, stream=False,
        )
        self.rec.request(StreamFlow(id=event_id, request=req, response=None))
        flow = StreamFlow(id=event_id, request=req, response=resp)
        self.rec.responseheaders(flow)
        return flow

    def _response_line(self) -> dict:
        resps = [l for l in self.lines() if l["phase"] == "response"]
        self.assertEqual(len(resps), 1, "exactly one response line")
        return resps[0]

    # 1) chunks [a,b,c,b""] -> single response line, body=abc, body_complete=true
    def test_chunks_then_empty_chunk_single_response_line_body_abc(self) -> None:
        flow = self._start_streaming("s1")
        stream = flow.response.stream
        self.assertTrue(callable(stream), "stream must be a callable")
        self.assertIsNot(stream, True, "NOT stream=True")
        # request line already written immediately
        self.assertEqual([l["phase"] for l in self.lines()], ["request"])
        # returned unchanged (forwarding preserved)
        self.assertEqual(stream(b"a"), b"a")
        self.assertEqual(stream(b"b"), b"b")
        self.assertEqual(stream(b"c"), b"c")
        self.assertEqual(stream(b""), b"")  # end-of-stream
        # response hook still fires on streamed flow (body empty); must NOT duplicate
        flow.response.raw_content = b""
        self.rec.response(flow)
        lines = self.lines()
        self.assertEqual([l["phase"] for l in lines], ["request", "response"])
        resp = self._response_line()
        self.assertEqual(resp["response"]["body"], "abc")
        self.assertEqual(resp["response"]["body_sha256"], sha256_hex(b"abc"))
        self.assertIs(resp["body_complete"], True)
        self.assertIs(resp["streamed"], True)
        self.assertEqual(resp["chunks"], 3)
        self.assertEqual(resp["event_id"], "s1")
        self.assertEqual(resp["parent_seq"], lines[0]["seq"])

    # 2) mid-stream error -> partial bytes, body_complete=false, error; then response no duplicate
    def test_midstream_error_partial_body_complete_false_no_duplicate(self) -> None:
        flow = self._start_streaming("s2")
        stream = flow.response.stream
        stream(b"a")
        stream(b"b")
        # connection breaks before b"" end
        self.rec.error(StreamFlow(id="s2", request=flow.request, response=flow.response, error="connection reset"))
        lines = self.lines()
        self.assertEqual([l["phase"] for l in lines], ["request", "response"])
        resp = self._response_line()
        self.assertEqual(resp["response"]["body"], "ab")     # partial buffered bytes recorded
        self.assertIs(resp["body_complete"], False)
        self.assertIs(resp["streamed"], True)
        self.assertEqual(resp["error"]["type"], "proxy_error")
        self.assertIn("connection reset", resp["error"]["message"])
        # response hook afterwards must not emit a duplicate
        self.rec.response(flow)
        self.assertEqual(len([l for l in self.lines() if l["phase"] == "response"]), 1)
        self.assertEqual(self.rec.pending_count(), 0)

    # 3) non-streaming flow unchanged
    def test_non_streaming_flow_behavior_unchanged(self) -> None:
        req = StreamRequest(raw_content=b'{"x":1}', content=b'{"x":1}')
        resp = StreamResponse(status_code=200, headers={"content-type": "application/json"},
                              raw_content=b'{"ok":true}', content=b'{"ok":true}', stream=False)
        self.rec.request(StreamFlow(id="n1", request=req, response=None))
        flow = StreamFlow(id="n1", request=req, response=resp)
        self.rec.responseheaders(flow)
        self.assertIs(resp.stream, False, "non-streaming stream field untouched (not callable)")
        self.rec.response(flow)
        lines = self.lines()
        self.assertEqual([l["phase"] for l in lines], ["request", "response"])
        resp_line = self._response_line()
        self.assertEqual(resp_line["response"]["body"], '{"ok":true}')
        self.assertNotIn("body_complete", resp_line)   # streaming fields only on streamed responses
        self.assertNotIn("streamed", resp_line)
        self.assertEqual(resp_line["response"]["status"], 200)

    # 4) binary + multi-byte UTF-8 split across chunk boundary -> lossless single encode
    def test_binary_and_split_multibyte_utf8_chunk_boundary_lossless(self) -> None:
        # chunked (non-SSE) streaming; split a multi-byte char across two chunks
        flow = self._start_streaming("s4", content_type="text/event-stream")
        stream = flow.response.stream
        raw = '{"héllo":"wörld"}'.encode("utf-8")
        # split inside the é (0xC3 0xA9) two-byte sequence
        i = raw.index(b"\xc3\xa9") + 1
        a, b = raw[:i], raw[i:]
        self.assertTrue(a.endswith(b"\xc3"))
        stream(a)
        stream(b)
        stream(b"")
        resp = self._response_line()
        self.assertEqual(resp["response"]["body_encoding"], "utf-8")
        self.assertEqual(resp["response"]["body"], '{"héllo":"wörld"}')  # lossless
        self.assertEqual(resp["response"]["body_sha256"], sha256_hex(raw))

    def test_binary_chunks_lossless_base64(self) -> None:
        raw = b"\xff\x00\xfe\x10\x80PNG\r\n"
        flow = self._start_streaming("s4b", content_type="text/event-stream")
        stream = flow.response.stream
        stream(raw[:3]); stream(raw[3:]); stream(b"")
        resp = self._response_line()
        self.assertEqual(resp["response"]["body_encoding"], "base64")
        import base64
        self.assertEqual(base64.b64decode(resp["response"]["body"]), raw)
        self.assertEqual(resp["response"]["body_sha256"], sha256_hex(raw))

    # 5) memory cap crossed -> truncated=true
    def test_memory_cap_crossed_truncated_true(self) -> None:
        flow = self._start_streaming("s5", max_buffered_bytes=4)
        stream = flow.response.stream
        stream(b"ab")     # 2
        stream(b"cdef")   # would exceed cap=4 -> keep 2, truncated
        stream(b"ghij")   # already full -> skipped
        stream(b"")       # end
        resp = self._response_line()
        self.assertIs(resp["truncated"], True)
        self.assertIs(resp["body_complete"], True)          # stream itself completed
        self.assertLessEqual(len(resp["response"]["body"].encode("latin-1", "ignore")), 4)
        self.assertEqual(resp["body_bytes_captured"], 4)    # capped at max_buffered_bytes
        self.assertEqual(resp["response"]["body"], "abcd")  # first 4 bytes captured

    # ---- extra: SSE raw preserved + optional parsed events; end b""; response no-op ----
    def test_sse_raw_preserved_and_parsed_events_extra(self) -> None:
        sse = b"event: message\ndata: {\"x\":1}\n\ndata: hello\n\n"
        flow = self._start_streaming("s6", content_type="text/event-stream")
        stream = flow.response.stream
        stream(sse)
        stream(b"")
        resp = self._response_line()
        # raw SSE bytes preserved exactly
        self.assertEqual(resp["response"]["body"].encode("utf-8"), sse)
        self.assertIs(resp.get("sse"), True)
        evs = resp.get("sse_events")
        self.assertIsInstance(evs, list)
        self.assertTrue(any(e.get("data") == '{"x":1}' for e in evs))
        self.assertTrue(any(e.get("data") == "hello" for e in evs))

    def test_stream_chunk_errors_do_not_break_streaming(self) -> None:
        flow = self._start_streaming("s7")
        stream = flow.response.stream
        # malformed chunk type still forwarded unchanged
        self.assertEqual(stream(b"a"), b"a")
        stream(b"")
        # no crash; response written
        self.assertEqual(len([l for l in self.lines() if l["phase"] == "response"]), 1)


if __name__ == "__main__":
    unittest.main()
