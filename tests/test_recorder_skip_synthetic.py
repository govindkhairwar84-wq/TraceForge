"""Synthetic circuit 503 (X-AgentCassette-Circuit) not recorded in WAL; normal 503 recorded. No header values in reports."""
from __future__ import annotations

import os
import tempfile
import unittest

from agentcassette.proxy import AgentCassetteRecorder
from agentcassette.wal import read_records

CIRCUIT = "X-AgentCassette-Circuit"


class FakeRequest:
    method = "GET"; url = "https://x"; headers = {}; raw_content = b""; content = b""


class FakeResponse:
    def __init__(self, status, headers=None, content=b""):
        self.status_code = status; self.headers = headers or {}; self.content = content; self.raw_content = content


class FakeFlow:
    def __init__(self, resp=None):
        self.request = FakeRequest(); self.response = resp; self.error = None; self.killed = False; self.id = 'fixed-id'
    def kill(self): self.killed = True


def _rec(tmp):
    p = os.path.join(tmp, "x.wal"); r = AgentCassetteRecorder(p, allow_all_hosts=True); return r, p


class SkipSyntheticTests(unittest.TestCase):
    def test_synthetic_circuit_503_not_in_wal(self) -> None:
        tmp = tempfile.mkdtemp(); rec, p = _rec(tmp)
        resp = FakeResponse(503, {CIRCUIT: "open"}, b"circuit open")
        resp._agentcassette_synthetic_circuit = True
        flow = FakeFlow(resp)
        rec.request(flow)            # synthetic set before recorder in real addon order
        rec.response(flow)
        rec.done()
        recs = list(read_records(p)) if os.path.exists(p) else []
        self.assertEqual(len(recs), 0)   # no synthetic call, no incomplete pending

    def test_upstream_503_with_spoofed_circuit_header_recorded_and_stripped(self) -> None:
        tmp = tempfile.mkdtemp(); rec, p = _rec(tmp)
        resp = FakeResponse(503, {CIRCUIT: "open"}, b"err")
        flow = FakeFlow(resp)
        rec.request(flow)
        rec.response(flow)
        rec.done()
        recs = list(read_records(p))
        statuses = [r.response.status for r in recs if r.phase == "response" and r.response is not None]
        self.assertIn(503, statuses)                        # upstream 503 is recorded
        self.assertNotIn(CIRCUIT, resp.headers)               # spoofed header stripped

    def test_normal_503_recorded(self) -> None:
        tmp = tempfile.mkdtemp(); rec, p = _rec(tmp)
        flow = FakeFlow(FakeResponse(503, {"content-type": "text/plain"}, b"err"))
        rec.request(FakeFlow())      # request recorded (no synthetic)
        rec.response(flow)
        rec.done()
        recs = list(read_records(p))
        statuses = [ (r.response.status if hasattr(r,'response') and r.response else None) for r in recs ]
        self.assertTrue(any(s == 503 for s in statuses))   # normal 503 recorded


if __name__ == "__main__":
    unittest.main()
