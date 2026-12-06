"""shrink_export split body flags + possible_secret. synthetic FAKE-CREDENTIAL-NOT-REAL; no values in reports."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.replay import Replayer
from cassetteagent.shrink_export import export_regression
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord

FAKE = "FAKE-CREDENTIAL-NOT-REAL"


def _call(req_body=b"req-body", resp_body=b"resp-body"):
    req = WalRequestRecord(seq=0, ts="", run_id="", kind="http",
        request=WalRequest(method="POST", url="https://x", body=req_body.decode(), body_sha256=None))
    resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0,
        response=WalResponse(status=200, body=resp_body.decode()))
    return WalCall(request=req, response=resp)


def _export(call, **kw):
    tmp = tempfile.mkdtemp(); out = os.path.join(tmp, "r.wal")
    meta = export_regression([call], lambda cs: True, out, **kw)
    return out, meta, Path(out).read_bytes()


class SplitBodyFlagsTests(unittest.TestCase):
    def test_default_excludes_request_body(self) -> None:
        call = _call(('{"k":"%s"}' % FAKE).encode())
        _, _, raw = _export(call)
        self.assertNotIn(FAKE.encode(), raw.split(b'"response"')[0])  # request part no body
        # request body FAKE not in request record
        reqs = [json.loads(l) for l in raw.decode().splitlines() if json.loads(l)["phase"] == "request"]
        self.assertNotIn(FAKE, reqs[0]["request"].get("body") or "")

    def test_default_keeps_response_body(self) -> None:
        call = _call(b"req", b"resp-keep")
        _, _, raw = _export(call)
        resps = [json.loads(l) for l in raw.decode().splitlines() if json.loads(l)["phase"] == "response"]
        self.assertIn("resp-keep", resps[0]["response"].get("body") or "")

    def test_default_replayer_match_and_response_body_identical(self) -> None:
        body = b"req-original"; resp = b"resp-original"
        call = _call(body, resp)
        out, _, _ = _export(call)
        rp = Replayer.from_wal(out)
        r = rp.replay("POST", "https://x", body=body)   # match via preserved body_sha256
        self.assertEqual(r.body_bytes(), resp)          # byte-identical response body

    def test_possible_secret_flag_no_content(self) -> None:
        call = _call(b"req", ('{"k":"%s"}' % FAKE).encode())
        _, meta, raw = _export(call)
        self.assertTrue(meta.get("possible_secret") is True)
        self.assertNotIn(FAKE.encode(), json.dumps(meta).encode())   # flag only, no content
        self.assertIn("possible_secret", meta)
        self.assertIn("response_bodies_included", meta)

    def test_include_bodies_true_keeps_request_body(self) -> None:
        call = _call(('{"k":"%s"}' % FAKE).encode())
        _, _, raw = _export(call, include_bodies=True)
        reqs = [json.loads(l) for l in raw.decode().splitlines() if json.loads(l)["phase"] == "request"]
        self.assertIn(FAKE, reqs[0]["request"].get("body") or "")


if __name__ == "__main__":
    unittest.main()
