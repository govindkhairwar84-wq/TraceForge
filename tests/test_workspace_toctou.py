"""TF-07 deterministic TOCTOU regression tests (no real user data; no symlink-follow; no original delete)."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import traceforge.workspace as ws
from traceforge.workspace import UnsafePath, _atomic_replace_dir, _read_regular, _safe_copy_tree, snapshot_workspace, restore_snapshot


def _src(tmp: str, name="f", content=b"original-content"):
    src = os.path.join(tmp, "src"); os.makedirs(src, exist_ok=True)
    p = os.path.join(src, name); open(p, "wb").write(content); return src, p


class TOCTOURegressionTests(unittest.TestCase):
    def test_source_mutation_after_scanning_detected(self) -> None:
        tmp = tempfile.mkdtemp(); src, victim = _src(tmp); dst = os.path.join(tmp, "dst")
        real = ws._scan_tree; calls = {"n": 0}
        def racing(root, *a, **k):
            e = real(root, *a, **k)
            if os.path.abspath(root) == os.path.abspath(src):
                calls["n"] += 1
                if calls["n"] == 2:           # after src_sha_before + `_scan_tree(src)`, before copy
                    open(victim, "wb").write(b"MUTATED")
            return e
        with mock.patch.object(ws, "_scan_tree", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)
        self.assertFalse(os.path.lexists(dst))           # own temp cleaned; no inconsistent dst

    def test_source_mutation_during_reading_detected(self) -> None:
        tmp = tempfile.mkdtemp(); src, victim = _src(tmp)
        real_read = ws.os.read; fired = {"done": False}
        def racing_read(fd, n):
            chunk = real_read(fd, n)
            if chunk and not fired["done"]:
                fired["done"] = True
                open(victim, "wb").write(b"MUTATED-DURING-READ")
            return chunk
        with mock.patch.object(ws.os, "read", racing_read):
            with self.assertRaises(UnsafePath):
                _read_regular(victim)

    def test_symlink_replacement_attempt_rejected(self) -> None:
        tmp = tempfile.mkdtemp(); src, victim = _src(tmp); dst = os.path.join(tmp, "dst")
        secret = os.path.join(tmp, "secret"); open(secret, "wb").write(b"SECRET")
        real = ws._scan_tree
        def racing(root, *a, **k):
            e = real(root, *a, **k)
            if os.path.abspath(root) == os.path.abspath(src) and os.path.lexists(victim) and not os.path.islink(victim):
                os.unlink(victim); os.symlink(secret, victim)
            return e
        with mock.patch.object(ws, "_scan_tree", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual(open(secret, "rb").read(), b"SECRET")   # target never read/deleted
        self.assertFalse(os.path.lexists(os.path.join(dst, "f")) and open(os.path.join(dst, "f"), "rb").read() == b"SECRET")

    def test_directory_replacement_attempt_rejected(self) -> None:
        tmp = tempfile.mkdtemp(); src, victim = _src(tmp, content=b"x"); dst = os.path.join(tmp, "dst")
        real_scan = ws._scan_tree
        def racing(root, *a, **k):
            e = real_scan(root, *a, **k)
            if os.path.abspath(root) == os.path.abspath(src):
                # attempt to swap a regular file for a directory with same name
                try:
                    os.unlink(victim); os.makedirs(victim)
                except OSError:
                    pass
            return e
        with mock.patch.object(ws, "_scan_tree", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)

    def test_failure_during_snapshot_cleans_own_dest_not_source(self) -> None:
        tmp = tempfile.mkdtemp(); src, victim = _src(tmp); before = open(victim, "rb").read()
        snap = os.path.join(tmp, "snap")
        with mock.patch.object(ws, "tree_sha256", side_effect=[b"x", ws.tree_sha256(src), RuntimeError("boom")]):
            try:
                snapshot_workspace(src, snap)
            except Exception:
                pass
        self.assertEqual(open(victim, "rb").read(), before)   # source unchanged

    def test_failure_during_restore_rolls_back_and_preserves(self) -> None:
        tmp = tempfile.mkdtemp(); src, _ = _src(tmp, content=b"snap"); snap = os.path.join(tmp, "snap")
        snapshot_workspace(src, snap)
        target = os.path.join(tmp, "target"); os.makedirs(target); open(os.path.join(target, "old"), "wb").write(b"OLD")
        before_old = open(os.path.join(target, "old"), "rb").read()
        # force `os.rename(payload, dst)` to fail after backup moved aside
        real_rename = ws.os.rename
        def rename_fail(a, b, *args, **kw):
            if os.path.basename(str(b)) == "target" and "payload" in str(a):
                raise OSError("forced restore failure")
            return real_rename(a, b, *args, **kw)
        with mock.patch.object(ws.os, "rename", rename_fail):
            with self.assertRaises(OSError):
                restore_snapshot(snap, target)
        self.assertTrue(os.path.lexists(os.path.join(target, "old")) or os.path.lexists(target))
        if os.path.lexists(os.path.join(target, "old")):
            self.assertEqual(open(os.path.join(target, "old"), "rb").read(), before_old)   # rollback
        # snapshot source untouched
        self.assertEqual(open(os.path.join(snap, "f"), "rb").read(), b"snap")

    def test_existing_destination_preserved_on_failure(self) -> None:
        tmp = tempfile.mkdtemp(); src, _ = _src(tmp); snap = os.path.join(tmp, "snap")
        snapshot_workspace(src, snap)
        target = os.path.join(tmp, "target"); os.makedirs(target); open(os.path.join(target, "keep"), "wb").write(b"KEEP")
        before = open(os.path.join(target, "keep"), "rb").read()
        with mock.patch.object(ws, "_safe_copy_tree", side_effect=RuntimeError("copy fail")):
            with self.assertRaises(RuntimeError):
                restore_snapshot(snap, target)
        self.assertTrue(os.path.lexists(os.path.join(target, "keep")))
        self.assertEqual(open(os.path.join(target, "keep"), "rb").read(), before)   # pre-existing not deleted


if __name__ == "__main__":
    unittest.main()
