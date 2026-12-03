"""C2.5 end-to-end Live Fork Integration (offline; local fake upstream; no external services)."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest

from traceforge.live_fork import LiveResponse, live_fork
from traceforge.wal import WalWriter
from traceforge.workspace import snapshot_workspace

URL1 = "https://api.example.com/1"
URL2 = "https://api.example.com/2"
URL3 = "https://api.example.com/3"


def _build_source(path: str) -> None:
    with WalWriter(path, run_id="r") as w:
        s1 = w.write_request(kind="http", method="GET", url=URL1, body=None, step=1)
        w.write_response(parent_seq=s1, kind="http", status=200, body=b"a1", step=1)
        s2 = w.write_request(kind="http", method="GET", url=URL2, body=None, step=2)
        w.write_response(parent_seq=s2, kind="http", status=200, body=b"a2", step=2)
        s3 = w.write_request(kind="http", method="GET", url=URL3, body=None, step=3)
        w.write_response(parent_seq=s3, kind="http", status=200, body=b"a3", step=3)


class LiveForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "src.wal")
        _build_source(self.src)
        self.src_bytes = open(self.src, "rb").read()

    def test_boundary_live_request_workspace_metadata_original_unchanged(self) -> None:
        # workspace snapshot restored before live execution
        ws_src = os.path.join(self.tmp, "ws_src"); os.makedirs(ws_src)
        with open(os.path.join(ws_src, "f.txt"), "w") as fh:
            fh.write("hello")
        snap_dest = os.path.join(self.tmp, "snap")
        snap = snapshot_workspace(ws_src, snap_dest)
        ws_target = os.path.join(self.tmp, "ws_live")
        # mutate source after snapshot; restore should bring back snapshot content
        with open(os.path.join(ws_src, "f.txt"), "w") as fh:
            fh.write("changed")

        calls = []
        def upstream(method, url, headers, body):
            calls.append((method, url))
            return LiveResponse(status=200, headers={"x-fake": "1"}, body=b"live")

        child = os.path.join(self.tmp, "child.wal")
        res = live_fork(self.src, at=1, upstream=upstream, child_wal=child,
                        workspace_snapshot=snap, workspace_target=ws_target)

        # boundary: replayed originals through Step N; live N+1 onward to fake upstream
        self.assertEqual(res.replayed_prefix_len, 0)
        self.assertEqual(res.live_calls, 2)
        self.assertEqual(calls, [("GET", URL2), ("GET", URL3)])
        # workspace restored before live execution
        self.assertIsNotNone(res.workspace_restored)
        with open(os.path.join(ws_target, "f.txt")) as fh:
            self.assertEqual(fh.read(), "hello")
        # forked_from metadata
        self.assertEqual(res.forked_from["wal_sha256"], hashlib.sha256(self.src_bytes).hexdigest())
        self.assertEqual(res.forked_from["step"], 1)
        # original byte-for-byte unchanged
        self.assertTrue(res.original_unchanged)
        self.assertEqual(open(self.src, "rb").read(), self.src_bytes)
        # child WAL has in-band forked_from on first request + sidecar
        lines = [json.loads(l) for l in open(child) if l.strip()]
        self.assertIn("forked_from", lines[0])
        self.assertEqual(lines[0]["forked_from"]["wal_sha256"], res.forked_from["wal_sha256"])
        self.assertTrue(os.path.exists(res.sidecar))

    def test_explicit_step_boundary(self) -> None:
        calls = []
        def upstream(method, url, headers, body):
            calls.append(url)
            return LiveResponse(status=200, headers={}, body=b"x")
        child = os.path.join(self.tmp, "c2.wal")
        res = live_fork(self.src, at=2, upstream=upstream, child_wal=child, boundary="step")
        self.assertEqual(res.replayed_prefix_len, 1)
        self.assertEqual(res.live_calls, 1)
        self.assertEqual(calls, [URL3])
        self.assertEqual(res.forked_from["step"], 2)

    def test_failure_recovery_original_unchanged_child_removed(self) -> None:
        child = os.path.join(self.tmp, "fail.wal")
        def boom(method, url, headers, body):
            raise RuntimeError("upstream boom")
        with self.assertRaises(RuntimeError):
            live_fork(self.src, at=1, upstream=boom, child_wal=child)
        self.assertFalse(os.path.lexists(child))
        self.assertEqual(open(self.src, "rb").read(), self.src_bytes)  # original unchanged


if __name__ == "__main__":
    unittest.main()
