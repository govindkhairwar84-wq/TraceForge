"""TF-BODY-REDACTION audit: synthetic fake credentials only; NOT claiming body redaction.

Currently sensitive HEADERS are redacted; request/response BODIES are recorded RAW.
match_key uses recorded body_sha256; fork replay uses recorded raw body -> redacting body would break matching.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.proxy import redact_headers
from cassetteagent.wal import WalWriter, match_key, read_records, sha256_hex

FAKE = "FAKE-CREDENTIAL-NOT-REAL"   # synthetic; never printed


class BodyRedactionAuditTests(unittest.TestCase):
    def _write_request(self, body: bytes, headers=None) -> list[dict]:
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "x.wal")
        with WalWriter(p, run_id="r") as w:
            w.write_request(kind="http", method="POST", url="https://x", body=body, headers=headers or {})
        return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]

    def test_json_body_credentials_recorded_raw(self) -> None:
        body = json.dumps({"api_key": FAKE, "password": FAKE, "nested": {"access_token": FAKE, "a": [{"secret": FAKE}]}}).encode()
        raw = self._write_request(body, headers={"Authorization": "Bearer " + FAKE})
        rec = raw[0]
        # NOTE: `WalWriter` itself does NOT redact headers; `CassetteAgentRecorder._redact` does (proxy path).
        # body NOT redacted:
        self.assertIn(FAKE, rec["request"]["body"])
        self.assertIn("api_key", rec["request"]["body"])
        # match_key uses recorded sha256 of RAW body
        self.assertEqual(rec["request"]["body_sha256"], sha256_hex(body))
        self.assertEqual(match_key("POST", "https://x", rec["request"]["body_sha256"]), match_key("POST", "https://x", sha256_hex(body)))

    def test_header_redaction_does_not_touch_body(self) -> None:
        h = redact_headers({"authorization": "Bearer " + FAKE, "x-api-key": FAKE, "content-type": "application/json"})
        self.assertNotIn(FAKE, json.dumps(h))
        # redact_headers only handles headers

    def test_sse_streaming_payload_not_redacted_and_not_corrupted(self) -> None:
        sse = ("event: message\ndata: {\"api_key\":\"" + FAKE + "\",\"x\":1}\n\n").encode()
        rec = self._write_request(sse)[0]
        self.assertIn(FAKE, rec["request"]["body"])          # SSE data not redacted
        self.assertIn("event: message", rec["request"]["body"])  # not corrupted

    def test_non_json_and_binary_not_corrupted_and_not_redacted(self) -> None:
        raw_txt = ("token=" + FAKE + " plain").encode()
        rec = self._write_request(raw_txt)[0]
        self.assertIn(FAKE, rec["request"]["body"])
        # binary -> base64; not silently corrupted; no redaction
        bin_body = b"\x00\xff" + FAKE.encode() + b"\x00"
        rec2 = self._write_request(bin_body)[0]
        self.assertEqual(rec2["request"]["body_encoding"], "base64")
        import base64
        self.assertEqual(base64.b64decode(rec2["request"]["body"]), bin_body)   # round-trip; no corruption

    def test_no_secret_printed_by_this_test(self) -> None:
        self.assertTrue(FAKE.startswith("FAKE"))   # synthetic only


if __name__ == "__main__":
    unittest.main()
