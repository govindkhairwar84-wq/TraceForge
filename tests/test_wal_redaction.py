"""WalWriter header redaction (synthetic FAKE-CREDENTIAL-NOT-REAL only; no body redaction)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.wal import WalWriter

FAKE = "FAKE-CREDENTIAL-NOT-REAL"


def _write(headers, *, response_headers=None, body=b"") -> bytes:
    tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "x.wal")
    with WalWriter(p, run_id="r") as w:
        s = w.write_request(kind="http", method="GET", url="https://x", body=body, headers=headers)
        w.write_response(parent_seq=s, kind="http", status=200, body=b"", headers=response_headers or {})
    return Path(p).read_bytes()


class WalWriterHeaderRedactionTests(unittest.TestCase):
    def test_authorization_redacted_in_request(self) -> None:
        raw = _write({"Authorization": "Bearer " + FAKE, "Content-Type": "application/json"})
        self.assertNotIn(FAKE.encode(), raw)

    def test_x_api_key_and_cookie_redacted(self) -> None:
        raw = _write({"x-api-key": FAKE, "Cookie": "session=" + FAKE},
                     response_headers={"set-cookie": "k=" + FAKE, "x-secret": FAKE})
        self.assertNotIn(FAKE.encode(), raw)

    def test_provider_key_header_styles_redacted(self) -> None:
        # Developers may use any provider key header style; none may reach the WAL.
        raw = _write({
            "Ocp-Apim-Subscription-Key": FAKE,   # Azure APIM
            "X-Auth-Key": FAKE,                  # generic auth-key providers
            "X-Goog-Api-Key": FAKE,              # Google / Gemini header style
            "x-rapidapi-key": FAKE,              # RapidAPI
            "Anthropic-Version": "2023-06-01",   # not a secret: preserved
            "Content-Type": "application/json",
        })
        self.assertNotIn(FAKE.encode(), raw)
        req = json.loads(raw.decode().splitlines()[0])["request"]
        self.assertEqual(req["headers"].get("Anthropic-Version"), "2023-06-01")
        self.assertEqual(req["headers"].get("Content-Type"), "application/json")

    def test_normal_header_unchanged(self) -> None:
        raw = _write({"Content-Type": "application/json", "X-Foo": "bar"}, body=b"")
        req = json.loads(raw.decode().splitlines()[0])["request"]
        self.assertEqual(req["headers"].get("Content-Type"), "application/json")
        self.assertEqual(req["headers"].get("X-Foo"), "bar")

    def test_redaction_idempotent(self) -> None:
        once = _write({"Authorization": "Bearer " + FAKE})
        # already-redacted value + sensitive name -> same result on a second pass
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "y.wal")
        with WalWriter(p, run_id="r") as w:
            s = w.write_request(kind="http", method="GET", url="https://x",
                                headers={"Authorization": "[REDACTED]"})
            w.write_response(parent_seq=s, kind="http", status=200, body=b"")
        twice = Path(p).read_bytes()
        a = json.loads(once.decode().splitlines()[0])["request"]["headers"]
        b = json.loads(twice.decode().splitlines()[0])["request"]["headers"]
        self.assertEqual(a, b)
        self.assertNotIn(FAKE.encode(), once)


if __name__ == "__main__":
    unittest.main()
