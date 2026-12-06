"""Design A: WalWriter + recorder share sensitive_headers/redacted_value; idempotent; no 'XXX' hack.

Synthetic values only. No header values in external reports.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.wal import WalWriter


def _read_req(p: str) -> dict:
    return json.loads(Path(p).read_text(encoding="utf-8").splitlines()[0])["request"]["headers"]


class RedactIdempotentTests(unittest.TestCase):
    def test_custom_redacted_value_not_reredacted(self) -> None:
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "x.wal")
        with WalWriter(p, run_id="r", redacted_value="***") as w:
            s = w.write_request(kind="http", method="GET", url="https://x", headers={"Authorization": "hide"})
            w.write_response(parent_seq=s, kind="http", status=200, body=b"")
        h = _read_req(p)
        self.assertEqual(h.get("Authorization"), "***")          # not re-[REDACTED]
        self.assertNotEqual(h.get("Authorization"), "[REDACTED]")

    def test_custom_sensitive_and_base_authorization_both_redacted(self) -> None:
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "x.wal")
        with WalWriter(p, run_id="r", sensitive_headers={"x-custom-secret"}, redacted_value="[REDACTED]") as w:
            s = w.write_request(kind="http", method="GET", url="https://x",
                                headers={"X-Custom-Secret": "hide", "Authorization": "hide", "x": "1"})
            w.write_response(parent_seq=s, kind="http", status=200, body=b"")
        h = _read_req(p)
        self.assertEqual(h.get("X-Custom-Secret"), "[REDACTED]")
        self.assertEqual(h.get("Authorization"), "[REDACTED]")   # base still redacted (substring + sensitive union)
        self.assertEqual(h.get("x"), "1")

    def test_xxx_as_plain_value_on_non_sensitive_header_unchanged(self) -> None:
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "x.wal")
        with WalWriter(p, run_id="r") as w:
            s = w.write_request(kind="http", method="GET", url="https://x", headers={"X-Foo": "XXX", "x": "1"})
            w.write_response(parent_seq=s, kind="http", status=200, body=b"")
        h = _read_req(p)
        self.assertEqual(h.get("X-Foo"), "XXX")                  # no hardcoded-XXX fitting; sensitive-ness decides
        self.assertEqual(h.get("x"), "1")


if __name__ == "__main__":
    unittest.main()
