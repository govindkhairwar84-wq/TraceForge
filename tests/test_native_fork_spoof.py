"""native_live_fork_mitm `_is_synthetic` spoof protection. No header values in reports."""
from __future__ import annotations

import unittest

from cassetteagent.native_live_fork_mitm import SYNTHETIC_MARK, _is_synthetic, _strip_spoofed_circuit_header


class FakeResp:
    def __init__(self, status, headers=None, synthetic=False):
        self.status_code = status; self.headers = dict(headers or {}); self.content = b""; self.raw_content = b""
        self._cassetteagent_synthetic_circuit = synthetic


class NativeSpoofTests(unittest.TestCase):
    def test_upstream_200_spoofed_header_not_synthetic(self) -> None:
        r = FakeResp(200, {SYNTHETIC_MARK: "open"})
        self.assertFalse(_is_synthetic(r))      # not synthetic; normal treat
        _strip_spoofed_circuit_header(r)
        self.assertNotIn(SYNTHETIC_MARK, r.headers)   # header stripped before forwarding/recording

    def test_real_synthetic_503_still_synthetic(self) -> None:
        r = FakeResp(503, {SYNTHETIC_MARK: "open"}, synthetic=True)
        self.assertTrue(_is_synthetic(r))
        # marker alone (breaker-generated) counts
        self.assertTrue(_is_synthetic(FakeResp(503, {}, synthetic=True)))


if __name__ == "__main__":
    unittest.main()
