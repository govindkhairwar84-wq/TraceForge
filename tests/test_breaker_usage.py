"""token_budget from real usage (OpenAI/Anthropic/SSE) + estimate fallback. synthetic bodies; no values in reports."""
from __future__ import annotations

import json
import unittest

from agentcassette.breaker import CircuitBreaker, TokenBurn, _tokens
from agentcassette.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord

URL = "https://x"


def _call(resp_body, req_body="", status=200):
    req = WalRequestRecord(seq=0, ts="", run_id="", kind="http", request=WalRequest(method="POST", url=URL, body=req_body))
    resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0,
                             response=WalResponse(status=status, body=resp_body))
    return WalCall(request=req, response=resp)


class BreakerUsageTests(unittest.TestCase):
    def test_openai_total_tokens(self) -> None:
        body = json.dumps({"choices": [], "usage": {"total_tokens": 42, "prompt_tokens": 10, "completion_tokens": 32}})
        self.assertEqual(_tokens(_call(body)), 42)

    def test_anthropic_input_output(self) -> None:
        body = json.dumps({"content": [], "usage": {"input_tokens": 11, "output_tokens": 7}})
        self.assertEqual(_tokens(_call(body)), 18)

    def test_nested_message_usage_when_top_level_usage_empty(self) -> None:
        body = json.dumps({"type": "message_start", "usage": {},
                           "message": {"usage": {"input_tokens": 11, "output_tokens": 7}}})
        self.assertEqual(_tokens(_call(body)), 18)

    def test_sse_last_usage_chunk(self) -> None:
        sse = ('data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
               'data: {"choices":[],"usage":{"total_tokens":99}}\n\n'
               'data: [DONE]\n\n')
        self.assertEqual(_tokens(_call(sse)), 99)

    def test_bad_json_falls_back_estimate_no_exception(self) -> None:
        body = "not json at all " * 10
        n = _tokens(_call(body))     # no exception; estimate
        self.assertEqual(n, len(body) // 4)

    def test_token_budget_trips_on_real_usage(self) -> None:
        body = json.dumps({"usage": {"total_tokens": 1000}})
        b = CircuitBreaker(token_budget=10)
        with self.assertRaises(TokenBurn):
            b.check([_call(body)])
        self.assertTrue(b.frozen)


if __name__ == "__main__":
    unittest.main()
