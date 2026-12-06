"""X-CassetteAgent-Circuit spoof protection. No header values in reports."""
from __future__ import annotations

import os
import tempfile
import unittest

from cassetteagent.breaker_addon import BreakerAddon, CIRCUIT_HEADER
from cassetteagent.proxy import CassetteAgentRecorder
from cassetteagent.wal import read_records

CLIENT = "10.0.0.1"


class FakeReq:
    method = "GET"; url = "https://x"; headers = {}; raw_content = b""; content = b""


class FakeResp:
    def __init__(self, status, headers=None, content=b""):
        self.status_code = status; self.headers = headers or {}; self.content = content; self.raw_content = content


class FakeConn:
    peername = (CLIENT, 1); id = "c"


class FakeFlow:
    def __init__(self, resp=None):
        self.client_conn = FakeConn(); self.request = FakeReq(); self.response = resp; self.error = None; self.id = "flow"; self.killed = False
    def kill(self): self.killed = True


def _hdrs(rec):
    if getattr(rec, "phase", None) != "response":
        return {}
    inner = rec.response
    return inner.headers if inner else {}


def _status(rec):
    if getattr(rec, "phase", None) != "response":
        return None
    inner = rec.response
    return inner.status if inner else None


class CircuitHeaderSpoofTests(unittest.TestCase):
    def _run(self, resp):
        tmp = tempfile.mkdtemp(); wal = os.path.join(tmp, "x.wal")
        breaker = BreakerAddon(); rec = CassetteAgentRecorder(wal, allow_all_hosts=True)
        flow = FakeFlow(resp)
        breaker.request(flow); rec.request(flow)
        breaker.response(flow); rec.response(flow)
        rec.done()
        recs = list(read_records(wal)) if os.path.exists(wal) else []
        return recs, flow

    # 1. upstream 200 + X-CassetteAgent-Circuit -> recorded, header not forwarded
    def test_upstream_spoofed_header_not_forwarded_recorded(self) -> None:
        resp = FakeResp(200, {CIRCUIT_HEADER: "open"}, b"ok")
        recs, flow = self._run(resp)
        self.assertTrue(any(_status(r) == 200 for r in recs))            # WAL recorded
        self.assertNotIn(CIRCUIT_HEADER, resp.headers)                   # header stripped (not client-forwarded)
        self.assertNotIn(CIRCUIT_HEADER.lower(), {k.lower() for k in resp.headers})
        self.assertNotIn(CIRCUIT_HEADER, {k for k, _ in _hdrs(recs[1])} if len(recs) > 1 else set())

    # 2. breaker's own synthetic 503 -> not in WAL
    def test_real_synthetic_503_not_recorded(self) -> None:
        tmp = tempfile.mkdtemp(); wal = os.path.join(tmp, "x.wal")
        breaker = BreakerAddon(); rec = CassetteAgentRecorder(wal, allow_all_hosts=True)
        # trip breaker with 3 genuine failures
        for _ in range(3):
            breaker.response(FakeFlow(FakeResp(500)))
        flow = FakeFlow()                       # next request -> breaker sets synthetic 503
        breaker.request(flow); rec.request(flow)
        breaker.response(flow); rec.response(flow); rec.done()
        recs = list(read_records(wal)) if os.path.exists(wal) else []
        self.assertFalse(any(_status(r) == 503 and any(k.lower() == CIRCUIT_HEADER.lower() for k, _ in _hdrs(r)) for r in recs))

    # 3. normal 503 (no header) -> recorded
    def test_normal_503_recorded(self) -> None:
        recs, _ = self._run(FakeResp(503, {"content-type": "text/plain"}, b"err"))
        self.assertTrue(any(_status(r) == 503 for r in recs))


if __name__ == "__main__":
    unittest.main()
