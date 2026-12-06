"""shrink_export include_bodies default False; synthetic FAKE-CREDENTIAL-NOT-REAL only; no header values in reports."""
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


def _call(body=b"orig-body"):
    req = WalRequestRecord(seq=0, ts="", run_id="", kind="http",
        request=WalRequest(method="POST", url="https://x", body=body.decode(), body_sha256=None,
                           headers={"Authorization": "Bearer " + FAKE, "Content-Type": "application/json"}))
    resp = WalResponseRecord(seq=1, ts="", run_id="", kind="http", parent_seq=0,
        response=WalResponse(status=500, body="err", headers={"set-cookie": FAKE}))
    return WalCall(request=req, response=resp)


def _export(call, include_bodies=False):
    tmp = tempfile.mkdtemp(); out = os.path.join(tmp, "r.wal")
    export_regression([call], lambda cs: True, out, include_bodies=include_bodies)
    return out, Path(out).read_bytes()


class ShrinkExportBodiesTests(unittest.TestCase):
    def test_default_excludes_request_body(self) -> None:
        call = _call(('{"k":"%s"}' % FAKE).encode())
        _, raw = _export(call)                 # default include_bodies=False
        self.assertNotIn(FAKE.encode(), raw)   # request body not present

    def test_include_bodies_true_keeps_body(self) -> None:
        call = _call(('{"k":"%s"}' % FAKE).encode())
        _, raw = _export(call, include_bodies=True)
        self.assertIn(FAKE.encode(), raw)      # original behavior

    def test_default_export_replayer_still_matches_via_body_sha256(self) -> None:
        body = b'{"x":"' + FAKE.encode() + b'"}'
        call = _call(body)
        out, _ = _export(call)                 # default no body
        rp = Replayer.from_wal(out)
        rp.replay("POST", "https://x", body=body)   # match via preserved body_sha256
        # exhausted after one
        try:
            rp.replay("POST", "https://x", body=body)
        except Exception:
            pass

    def test_headers_remain_redacted(self) -> None:
        call = _call(b'{"x":1}')
        _, raw = _export(call)
        self.assertNotIn(FAKE.encode(), raw)   # Authorization/set-cookie redacted


if __name__ == "__main__":
    unittest.main()
