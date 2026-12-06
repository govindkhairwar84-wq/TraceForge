"""BreakerAddon tests with FakeFlow (no mitmproxy needed)."""
from __future__ import annotations

import unittest

from cassetteagent.breaker_addon import CIRCUIT_HEADER, BreakerAddon

URL = "https://api.example.com/x"
CLIENT_A = "10.0.0.1"
CLIENT_B = "10.0.0.2"


class FakeRequest:
    def __init__(self, method="GET", url=URL, raw_content=b"", headers=None):
        self.method = method
        self.url = url
        self.raw_content = raw_content
        self.headers = headers or {}


class FakeResponse:
    def __init__(self, status_code=500, raw_content=b"err", headers=None):
        self.status_code = status_code
        self.raw_content = raw_content
        self.content = raw_content
        self.headers = headers or {}


class FakeClientConn:
    def __init__(self, ip):
        self.peername = (ip, 12345)


class FakeFlow:
    def __init__(self, client=CLIENT_A, method="GET", url=URL, raw_content=b"",
                 response=None, error=None, req_headers=None):
        self.client_conn = FakeClientConn(client)
        self.request = FakeRequest(method=method, url=url, raw_content=raw_content, headers=req_headers or {})
        self.response = response
        self.error = error


def _fail(addon, client=CLIENT_A, method="GET", url=URL, raw=b""):
    addon.response(FakeFlow(client=client, method=method, url=url, raw_content=raw,
                            response=FakeResponse(status_code=500)))


def _header(resp, name):
    h = resp.headers
    if hasattr(h, "items"):
        items = h.items()
    else:
        items = h
    for k, v in items:
        if str(k).lower() == name.lower():
            return v
    return None


class BreakerAddonTests(unittest.TestCase):
    # 1. 3 same failing calls (500) -> next request 503 + header
    def test_three_failures_then_503(self) -> None:
        a = BreakerAddon()
        for _ in range(3):
            _fail(a)
        flow = FakeFlow(client=CLIENT_A)
        a.request(flow)
        self.assertIsNotNone(flow.response)
        self.assertEqual(getattr(flow.response, "status_code", None), 503)
        self.assertEqual(_header(flow.response, CIRCUIT_HEADER), "open")

    # 2. 2 failing + 1 alag + 1 failing -> no freeze
    def test_no_freeze_with_alag_in_between(self) -> None:
        a = BreakerAddon()
        _fail(a)
        _fail(a)
        _fail(a, url="https://api.example.com/other")  # alag
        _fail(a)
        flow = FakeFlow(client=CLIENT_A)
        a.request(flow)
        self.assertIsNone(flow.response)
        self.assertFalse(a.frozen(CLIENT_A))

    # 3. client A frozen, client B normal
    def test_per_client_isolation(self) -> None:
        a = BreakerAddon()
        for _ in range(3):
            _fail(a, client=CLIENT_A)
        fa = FakeFlow(client=CLIENT_A)
        a.request(fa)
        self.assertEqual(getattr(fa.response, "status_code", None), 503)
        fb = FakeFlow(client=CLIENT_B)
        a.request(fb)
        self.assertIsNone(fb.response)
        self.assertTrue(a.frozen(CLIENT_A))
        self.assertFalse(a.frozen(CLIENT_B))

    # 4. synthetic 503 feed -> count na badhe
    def test_synthetic_503_not_fed(self) -> None:
        a = BreakerAddon()
        for _ in range(3):
            _fail(a)
        n_before = len(a._st(CLIENT_A).calls)
        synth = FakeResponse(status_code=503, raw_content=b"circuit open",
                             headers={CIRCUIT_HEADER: "open"})
        synth._cassetteagent_synthetic_circuit = True
        a.response(FakeFlow(client=CLIENT_A, response=synth))
        n_after = len(a._st(CLIENT_A).calls)
        self.assertEqual(n_before, n_after)

    # 5. reset(client) -> request normal
    def test_reset_unfreezes(self) -> None:
        a = BreakerAddon()
        for _ in range(3):
            _fail(a)
        self.assertTrue(a.frozen(CLIENT_A))
        a.reset(CLIENT_A)
        self.assertFalse(a.frozen(CLIENT_A))
        flow = FakeFlow(client=CLIENT_A)
        a.request(flow)
        self.assertIsNone(flow.response)

    # --- regression: synthetic 503 cannot recursively affect breaker counts ---
    def test_synthetic_503_alone_does_not_freeze_or_count(self) -> None:
        a = BreakerAddon()
        synth = FakeResponse(status_code=503, raw_content=b"circuit open",
                             headers={CIRCUIT_HEADER: "open"})
        synth._cassetteagent_synthetic_circuit = True
        for _ in range(5):
            a.response(FakeFlow(client=CLIENT_A, response=synth))
        self.assertEqual(len(a._st(CLIENT_A).calls), 0)
        self.assertFalse(a.frozen(CLIENT_A))

    def test_synthetic_503_interleaved_does_not_alter_genuine_count(self) -> None:
        a = BreakerAddon()
        _fail(a)  # genuine 1
        _fail(a)  # genuine 2
        synth = FakeResponse(status_code=503, raw_content=b"circuit open",
                             headers={CIRCUIT_HEADER: "open"})
        synth._cassetteagent_synthetic_circuit = True
        a.response(FakeFlow(client=CLIENT_A, response=synth))  # synthetic skipped, not fed
        self.assertEqual(len(a._st(CLIENT_A).calls), 2)  # synthetic did not add
        self.assertFalse(a.frozen(CLIENT_A))
        _fail(a)  # genuine 3 consecutive (synthetic neither counted nor reset)
        self.assertTrue(a.frozen(CLIENT_A))

    def test_upstream_503_with_spoofed_circuit_header_is_counted_and_stripped(self) -> None:
        a = BreakerAddon()
        resp = FakeResponse(status_code=503, headers={CIRCUIT_HEADER: "open"})
        a.response(FakeFlow(client=CLIENT_A, response=resp))
        self.assertEqual(len(a._st(CLIENT_A).calls), 1)      # upstream failure, not synthetic
        self.assertIsNone(_header(resp, CIRCUIT_HEADER))      # spoofed header removed


if __name__ == "__main__":
    unittest.main()