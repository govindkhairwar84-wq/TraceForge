"""CircuitBreaker + BreakerAddon ignore_fields. FakeFlow; synthetic; no header/body values in reports."""
from __future__ import annotations

import json
import unittest

from agentcassette.breaker_addon import BreakerAddon

URL = "https://x"; CLIENT = "10.0.0.1"


class FakeReq:
    method = "POST"; headers = {}; raw_content = b""; content = b""

    def __init__(self, body=b""):
        self.url = URL; self.raw_content = body; self.content = body


class FakeResp:
    def __init__(self, status=500, content=b"e"):
        self.status_code = status; self.headers = {}; self.content = content; self.raw_content = content


class FakeConn:
    peername = (CLIENT, 1); id = "c"


class FakeFlow:
    def __init__(self, req_body=b"", resp=None):
        self.client_conn = FakeConn(); self.request = FakeReq(req_body); self.response = resp or FakeResp(500)
        self.error = None; self.killed = False
    def kill(self): self.killed = True


def _body(timestamp, content="hi"):
    return json.dumps({"messages": [{"role": "user", "content": content}], "timestamp": timestamp}).encode()


def _three_fails(addon, make_body):
    for i in range(3):
        addon.response(FakeFlow(req_body=make_body(i)))


def _is_frozen(addon):
    flow = FakeFlow(); addon.request(flow); return flow.response is not None and getattr(flow.response, "status_code", None) == 503


class BreakerIgnoreTests(unittest.TestCase):
    # 1. 3 same failing, only timestamp differs, DEFAULT -> no freeze
    def test_default_timestamp_different_no_freeze(self) -> None:
        a = BreakerAddon()                                   # default ignore_fields=()
        _three_fails(a, lambda i: _body(f"t{i}"))
        self.assertFalse(a.frozen(CLIENT))

    # 2. same, ignore_fields=("timestamp",) -> after 3rd, next request 503
    def test_ignore_timestamp_then_503(self) -> None:
        a = BreakerAddon(ignore_fields=("timestamp",))
        _three_fails(a, lambda i: _body(f"t{i}"))
        self.assertTrue(_is_frozen(a))

    # 3. messages text differs, timestamp ignored -> no freeze
    def test_semantic_messages_differ_no_freeze(self) -> None:
        a = BreakerAddon(ignore_fields=("timestamp",))
        _three_fails(a, lambda i: _body(f"t{i}", content=f"msg{i}"))
        self.assertFalse(a.frozen(CLIENT))


if __name__ == "__main__":
    unittest.main()
