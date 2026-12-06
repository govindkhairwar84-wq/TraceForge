"""C4 shrink_export. Synthetic; tempfile; no network; no new WAL format."""
from __future__ import annotations

import os, tempfile, unittest

from cassetteagent.shrink_export import export_regression, shrink_to_failing
from cassetteagent.wal import WalCall, WalRequest, WalRequestRecord, WalResponse, WalResponseRecord, load_calls


def mk(seq, url="https://x"):
    req = WalRequestRecord(seq=seq * 2, ts="t", run_id="r", kind="http", step=None,
                           request=WalRequest(method="GET", url=url + str(seq), headers={}, body=None, body_encoding="utf-8", body_sha256=None))
    rec = WalResponseRecord(seq=seq * 2 + 1, ts="t", run_id="r", kind="http", parent_seq=seq * 2,
                            response=WalResponse(status=200, headers={}, body="ok", body_encoding="utf-8", body_sha256=None), duration_ms=1.0, error=None, step=None)
    return WalCall(request=req, response=rec)


class ShrinkExportTests(unittest.TestCase):
    def test_50_to_small_ci_regression(self):
        calls = [mk(i) for i in range(50)]
        culprits = {calls[3].request.request.url, calls[8].request.request.url}
        def failing(sub):
            urls = {c.request.request.url for c in sub}
            return culprits <= urls
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "regression.wal"); meta = os.path.join(d, "meta.json")
            m = export_regression(calls, failing, out, meta_path=meta)
            self.assertEqual(m["original"], 50)
            self.assertLessEqual(m["shrunk"], 5)          # 50 -> small
            self.assertEqual(m["shrunk"], 2)
            back = load_calls(out)                         # schema-valid WAL v1
            self.assertEqual(sorted(c.request.request.url for c in back), sorted(culprits))
            self.assertTrue(os.path.exists(meta))

    def test_shrink_to_failing(self):
        calls = [mk(i) for i in range(10)]
        def failing(sub):
            urls = {c.request.request.url for c in sub}
            return calls[3].request.request.url in urls
        res, n = shrink_to_failing(calls, failing)
        self.assertEqual(len(res), 1); self.assertEqual(res[0].request.request.url, calls[3].request.request.url)


if __name__ == "__main__":
    unittest.main()
