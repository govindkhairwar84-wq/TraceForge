"""C2.5 end-to-end Live Fork Integration (offline; local fake upstream; no external services)."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.fork import ConnectionReset
from cassetteagent.live_fork import LiveResponse, live_fork
from cassetteagent.wal import WalWriter
from cassetteagent.workspace import snapshot_workspace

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
        self.src_bytes = Path(self.src).read_bytes()

    @unittest.skipIf(os.name == "nt", "workspace snapshot/restore requires POSIX O_NOFOLLOW/O_DIRECTORY")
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
        self.assertEqual(Path(self.src).read_bytes(), self.src_bytes)
        # child WAL has in-band forked_from on first request + sidecar
        lines = [json.loads(l) for l in Path(child).read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertIn("forked_from", lines[0])
        self.assertEqual(lines[0]["forked_from"]["wal_sha256"], res.forked_from["wal_sha256"])
        self.assertTrue(os.path.exists(res.sidecar))

    def test_live_post_gets_deterministic_idempotency_key(self) -> None:
        # side-effect-capable live POST gets a stable Idempotency-Key so a
        # re-run of the same fork can be deduplicated by an upstream that
        # honours it; safe GETs are left untouched; caller keys preserved.
        def build(path, post_headers=None):
            with WalWriter(path, run_id="r") as w:
                s1 = w.write_request(kind="http", method="GET", url=URL1, body=None, step=1)
                w.write_response(parent_seq=s1, kind="http", status=200, body=b"a1", step=1)
                s2 = w.write_request(kind="http", method="POST", url=URL2, body=b"pay", step=2, headers=post_headers or {})
                w.write_response(parent_seq=s2, kind="http", status=200, body=b"a2", step=2)
                s3 = w.write_request(kind="http", method="GET", url=URL3, body=None, step=3)
                w.write_response(parent_seq=s3, kind="http", status=200, body=b"a3", step=3)

        def run(src, child):
            seen = []
            def upstream(method, url, headers, body):
                seen.append((method, url, dict(headers)))
                return LiveResponse(status=200, headers={}, body=b"live")
            live_fork(src, at=1, upstream=upstream, child_wal=child)
            return seen

        src = os.path.join(self.tmp, "idem_src.wal"); build(src)
        seen = run(src, os.path.join(self.tmp, "idem_child1.wal"))
        post = next(h for m, _u, h in seen if m == "POST")
        get = next(h for m, _u, h in seen if m == "GET" and isinstance(h, dict))
        self.assertTrue(post.get("Idempotency-Key"))
        self.assertNotIn("Idempotency-Key", get)
        # deterministic: same fork re-run reuses the same key
        seen2 = run(src, os.path.join(self.tmp, "idem_child2.wal"))
        self.assertEqual(next(h for m, _u, h in seen2 if m == "POST")["Idempotency-Key"], post["Idempotency-Key"])
        # caller-supplied key is never overwritten
        src2 = os.path.join(self.tmp, "idem_src2.wal"); build(src2, {"Idempotency-Key": "caller-key"})
        seen3 = run(src2, os.path.join(self.tmp, "idem_child3.wal"))
        self.assertEqual(next(h for m, _u, h in seen3 if m == "POST")["Idempotency-Key"], "caller-key")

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

    def test_binary_step_n_body_preserved_in_child_wal(self) -> None:
        import base64
        from cassetteagent.wal import read_records
        p = os.path.join(self.tmp, "bin.wal"); raw = b"\xff\x00\xfeBINARY"
        with WalWriter(p, run_id="r") as w:
            s = w.write_request(kind="http", method="POST", url=URL1, body=raw, step=1)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"ok", step=1)
        child = os.path.join(self.tmp, "bin-child.wal")
        live_fork(p, at=1, upstream=lambda *a: LiveResponse(200, {}, b"live"), child_wal=child)
        req = next(r for r in read_records(child) if r.phase == "request")
        self.assertEqual(req.request.body_encoding, "base64")
        self.assertEqual(base64.b64decode(req.request.body), raw)

    @unittest.skipIf(os.name == "nt", "workspace snapshot/restore requires POSIX O_NOFOLLOW/O_DIRECTORY")
    def test_workspace_not_restored_when_prefix_replay_fails(self) -> None:
        ws_src = os.path.join(self.tmp, "ws_snap_src"); os.makedirs(ws_src)
        with open(os.path.join(ws_src, "f.txt"), "w") as fh:
            fh.write("SNAPSHOT")
        snap = snapshot_workspace(ws_src, os.path.join(self.tmp, "ws_snap"))
        target = os.path.join(self.tmp, "ws_target"); os.makedirs(target)
        with open(os.path.join(target, "f.txt"), "w") as fh:
            fh.write("KEEP")

        p = os.path.join(self.tmp, "err-prefix.wal")
        with WalWriter(p, run_id="r") as w:
            s1 = w.write_request(kind="http", method="GET", url=URL1, body=None, step=1)
            w.write_response(parent_seq=s1, kind="http", response=None,
                             error={"type": "timeout", "message": "boom"}, step=1)
            s2 = w.write_request(kind="http", method="GET", url=URL2, body=None, step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"a2", step=2)

        child = os.path.join(self.tmp, "err-child.wal")
        with self.assertRaises(ConnectionReset):
            live_fork(p, at=2, upstream=lambda *a: LiveResponse(200, {}, b"x"), child_wal=child,
                      workspace_snapshot=snap, workspace_target=target)
        with open(os.path.join(target, "f.txt")) as fh:
            self.assertEqual(fh.read(), "KEEP")          # no workspace mutation before validation
        self.assertFalse(os.path.lexists(child))

    def test_sidecar_failure_removes_child_created_by_this_call(self) -> None:
        from unittest import mock
        import cassetteagent.live_fork as lf
        child = os.path.join(self.tmp, "sidecar-fail.wal")
        with mock.patch.object(lf, "write_forked_from", side_effect=RuntimeError("sidecar boom")):
            with self.assertRaises(RuntimeError):
                live_fork(self.src, at=1, upstream=lambda *a: LiveResponse(200, {}, b"x"), child_wal=child)
        self.assertFalse(os.path.lexists(child))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "fork.wal.forked_from.json")))

    def test_failure_recovery_original_unchanged_child_removed(self) -> None:
        child = os.path.join(self.tmp, "fail.wal")
        def boom(method, url, headers, body):
            raise RuntimeError("upstream boom")
        with self.assertRaises(RuntimeError):
            live_fork(self.src, at=1, upstream=boom, child_wal=child)
        self.assertFalse(os.path.lexists(child))
        self.assertEqual(Path(self.src).read_bytes(), self.src_bytes)  # original unchanged




class OExclHardeningTests(unittest.TestCase):
    def test_existing_destination_not_overwritten(self) -> None:
        tmp = tempfile.mkdtemp(); src = os.path.join(tmp, "s.wal"); _build_source(src)
        child = os.path.join(tmp, "child.wal")
        with open(child, "wb") as fh:
            fh.write(b"PREEXISTING")
        before_src = Path(src).read_bytes()
        with self.assertRaises(Exception):
            live_fork(src, at=1, upstream=lambda *x: LiveResponse(200, {}, b"x"), child_wal=child)
        self.assertEqual(Path(child).read_bytes(), b"PREEXISTING")   # not overwritten/truncated
        self.assertEqual(Path(src).read_bytes(), before_src)         # original unchanged
        self.assertFalse(os.path.lexists(os.path.join(tmp, "fork.wal.forked_from.json")))  # no orphan sidecar

    def test_concurrent_creation_does_not_clobber_and_cleans_own_tmp(self) -> None:
        from cassetteagent.live_fork import _atomic_create_no_overwrite
        tmp = tempfile.mkdtemp()
        t = os.path.join(tmp, "tmp.wal"); dst = os.path.join(tmp, "dst.wal")
        with open(t, "wb") as fh: fh.write(b"NEW")
        with open(dst, "wb") as fh: fh.write(b"KEEP")   # concurrent creation before atomic create
        with self.assertRaises(Exception):
            _atomic_create_no_overwrite(t, dst)
        self.assertEqual(Path(dst).read_bytes(), b"KEEP")  # no clobber
        self.assertFalse(os.path.lexists(t))                # only our tmp removed

    def test_real_concurrent_creation_one_winner_no_clobber(self) -> None:
        import threading
        from cassetteagent.live_fork import _atomic_create_no_overwrite
        tmp = tempfile.mkdtemp(); dst = os.path.join(tmp, "dst.wal")
        t1 = os.path.join(tmp, "t1"); t2 = os.path.join(tmp, "t2")
        Path(t1).write_bytes(b"A"); Path(t2).write_bytes(b"B")
        results = []; barrier = threading.Barrier(2)
        def worker(t, payload):
            barrier.wait()                              # synchronize simultaneous competing creation
            try:
                _atomic_create_no_overwrite(t, dst); results.append("ok")
            except Exception:
                results.append("fail")
        th = [threading.Thread(target=worker, args=(t1, b"A")), threading.Thread(target=worker, args=(t2, b"B"))]
        [x.start() for x in th]; [x.join() for x in th]
        self.assertEqual(sorted(results), ["fail", "ok"])          # exactly one success, one failure
        payload = Path(dst).read_bytes()
        self.assertIn(payload, (b"A", b"B"))                      # complete winning payload, no clobber
        self.assertNotEqual(payload, b"")

    def test_failed_fallback_cannot_delete_another_writer(self) -> None:
        from unittest import mock
        from cassetteagent.live_fork import _atomic_create_no_overwrite
        tmp = tempfile.mkdtemp(); t = os.path.join(tmp, "t"); dst = os.path.join(tmp, "dst")
        Path(t).write_bytes(b"NEW"); Path(dst).write_bytes(b"OTHER-WINNER")   # another writer owns dst
        with mock.patch.object(os, "link", side_effect=NotImplementedError("unsupported")):
            with self.assertRaises(Exception):
                _atomic_create_no_overwrite(t, dst)               # recognized hard-link-unsupported -> O_EXCL fallback
        self.assertEqual(Path(dst).read_bytes(), b"OTHER-WINNER")  # NOT unlinked/deleted
        self.assertFalse(os.path.lexists(t))                       # own tmp cleaned

    def test_fallback_fdopen_failure_cleans_only_own_destination(self) -> None:
        from unittest import mock
        from cassetteagent.live_fork import _atomic_create_no_overwrite
        tmp = tempfile.mkdtemp(); t = os.path.join(tmp, "t"); dst = os.path.join(tmp, "dst")
        with open(t, "wb") as fh:
            fh.write(b"NEW")
        with mock.patch.object(os, "link", side_effect=NotImplementedError("unsupported")), \
             mock.patch("cassetteagent.live_fork.os.fdopen", side_effect=OSError("fdopen boom")):
            with self.assertRaises(OSError):
                _atomic_create_no_overwrite(t, dst)
        self.assertFalse(os.path.lexists(dst))              # own O_EXCL destination removed
        self.assertFalse(os.path.lexists(t))                # own temp removed

    def test_failure_cleanup_does_not_delete_preexisting(self) -> None:
        tmp = tempfile.mkdtemp(); src = os.path.join(tmp, "s.wal"); _build_source(src)
        child = os.path.join(tmp, "child.wal"); Path(child).write_bytes(b"KEEP")
        def boom(*x): raise RuntimeError("upstream boom")
        with self.assertRaises(Exception):
            live_fork(src, at=1, upstream=boom, child_wal=child)
        self.assertEqual(Path(child).read_bytes(), b"KEEP")  # pre-existing preserved on failure

if __name__ == "__main__":
    unittest.main()
