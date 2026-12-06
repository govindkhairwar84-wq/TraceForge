"""SSE usage merge across events (max per field, nested message.usage, no exception). synthetic; no bodies in reports."""
from __future__ import annotations

import json
import unittest

from cassetteagent.breaker import _tokens
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord

URL = "https://x"


def _call(sse):
    req = WalRequestRecord(seq=0, ts="", run_id="", kind="http", request=WalRequest(method="POST", url=URL, body=""))
    resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0, response=WalResponse(status=200, body=sse))
    return WalCall(request=req, response=resp)


class SSEUsageMergeTests(unittest.TestCase):
    def test_anthropic_message_start_plus_delta_15(self) -> None:
        sse = ('event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":10,"output_tokens":1}}}\n\n'
               'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":5}}\n\n'
               'data: [DONE]\n\n')
        self.assertEqual(_tokens(_call(sse)), 15)   # input 10 + output 5 (max output 5>1)

    def test_openai_last_total_tokens_7(self) -> None:
        sse = ('data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
               'data: {"choices":[],"usage":{"total_tokens":7}}\n\n'
               'data: [DONE]\n\n')
        self.assertEqual(_tokens(_call(sse)), 7)

    def test_no_usage_falls_back_estimate(self) -> None:
        sse = 'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n'
        self.assertEqual(_tokens(_call(sse)), len(sse) // 4)

    def test_bad_data_line_still_counts_rest_no_exception(self) -> None:
        sse = ('data: {"usage":{"input_tokens":3}}\n\n'
               'data: {broken json\n\n'
               'data: {"usage":{"output_tokens":4}}\n\n'
               'data: [DONE]\n\n')
        self.assertEqual(_tokens(_call(sse)), 7)   # 3 + 4; bad line skipped; no exception

    def test_empty_top_level_usage_then_nested_message_usage(self) -> None:
        sse = 'data: {"usage":{},"message":{"usage":{"input_tokens":10,"output_tokens":5}}}\n\n'
        self.assertEqual(_tokens(_call(sse)), 15)

    def test_boolean_usage_values_are_not_counted_as_tokens(self) -> None:
        sse = 'data: {"usage":{"total_tokens":true,"input_tokens":3,"output_tokens":false}}\n\n'
        self.assertEqual(_tokens(_call(sse)), 3)   # bool is not an integer token count

    def test_duplicate_usage_events_do_not_double_count(self) -> None:
        sse = ('data: {"usage":{"input_tokens":10,"output_tokens":1}}\n\n'
               'data: {"usage":{"output_tokens":5}}\n\n'
               'data: {"usage":{"output_tokens":3}}\n\n')   # lower duplicate must not reduce
        self.assertEqual(_tokens(_call(sse)), 15)


if __name__ == "__main__":
    unittest.main()
