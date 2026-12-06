"""TF-07 deterministic TOCTOU regression tests (no real user data; no symlink-follow; no original delete)."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

import agentcassette.workspace as ws
from agentcassette.workspace import (
    UnsafePath,
    _atomic_replace_dir,
    _read_regular,
    _safe_copy_tree,
    restore_snapshot,
    snapshot_workspace,
)


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _write(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)


def _src(tmp: str, name="f", content=b"original-content"):
    src = os.path.join(tmp, "src")
    os.makedirs(src, exist_ok=True)
    p = os.path.join(src, name)
    _write(p, content)
    return src, p


@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class TOCTOURegressionTests(unittest.TestCase):
    def _tmp(self) -> str:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_source_mutation_after_scanning_detected(self) -> None:
        tmp = self._tmp(); src, victim = _src(tmp); dst = os.path.join(tmp, "dst")
        real = ws._scan_tree; calls = {"n": 0}
        def racing(root, *a, **k):
            e = real(root, *a, **k)
            if os.path.realpath(root) == os.path.realpath(src):
                calls["n"] += 1
                if calls["n"] == 2:           # after src_sha_before + `_scan_tree(src)`, before copy
                    _write(victim, b"MUTATED")
            return e
        with mock.patch.object(ws, "_scan_tree", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)
        self.assertFalse(os.path.lexists(dst))           # own temp cleaned; no inconsistent dst

    def test_source_mutation_during_reading_detected(self) -> None:
        tmp = self._tmp(); src, victim = _src(tmp)
        real_read = ws.os.read; fired = {"done": False}
        def racing_read(fd, n):
            chunk = real_read(fd, n)
            if chunk and not fired["done"]:
                fired["done"] = True
                _write(victim, b"MUTATED-DURING-READ")
            return chunk
        with mock.patch.object(ws.os, "read", racing_read):
            with self.assertRaises(UnsafePath):
                _read_regular(os.path.realpath(victim))

    def test_same_owner_mutation_with_restored_mtime_still_detected(self) -> None:
        tmp = self._tmp(); src, victim = _src(tmp, content=b"AAAAAAAA")
        st = os.stat(victim)
        real_read = ws.os.read; fired = {"done": False}
        def racing_read(fd, n):
            chunk = real_read(fd, n)
            if chunk and not fired["done"]:
                fired["done"] = True
                with open(victim, "r+b") as fh:      # same length, in-place
                    fh.write(b"BBBBBBBB")
                os.utime(victim, ns=(st.st_atime_ns, st.st_mtime_ns))  # restore mtime
            return chunk
        with mock.patch.object(ws.os, "read", racing_read):
            with self.assertRaises(UnsafePath):
                _read_regular(os.path.realpath(victim))

    def test_symlink_replacement_attempt_rejected(self) -> None:
        tmp = self._tmp(); src, victim = _src(tmp); dst = os.path.join(tmp, "dst")
        secret = os.path.join(tmp, "secret"); _write(secret, b"SECRET")
        real = ws._scan_tree
        def racing(root, *a, **k):
            e = real(root, *a, **k)
            if os.path.realpath(root) == os.path.realpath(src) and os.path.lexists(victim) and not os.path.islink(victim):
                os.unlink(victim); os.symlink(secret, victim)
            return e
        with mock.patch.object(ws, "_scan_tree", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual(_read(secret), b"SECRET")   # target never read/deleted
        self.assertFalse(os.path.lexists(os.path.join(dst, "f")))

    def test_directory_replacement_attempt_rejected(self) -> None:
        tmp = self._tmp(); src, victim = _src(tmp, content=b"x"); dst = os.path.join(tmp, "dst")
        real_scan = ws._scan_tree
        def racing(root, *a, **k):
            e = real_scan(root, *a, **k)
            if os.path.realpath(root) == os.path.realpath(src):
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
        tmp = self._tmp(); src, victim = _src(tmp); before = _read(victim)
        snap = os.path.join(tmp, "snap")
        with mock.patch.object(ws, "tree_sha256", side_effect=[b"x", ws.tree_sha256(src), RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                snapshot_workspace(src, snap)
        self.assertEqual(_read(victim), before)   # source unchanged
        self.assertFalse(os.path.lexists(snap))   # own partial destination cleaned

    def test_failure_during_restore_rolls_back_and_preserves(self) -> None:
        tmp = self._tmp(); src, _ = _src(tmp, content=b"snap"); snap = os.path.join(tmp, "snap")
        snapshot_workspace(src, snap)
        target = os.path.join(tmp, "target"); os.makedirs(target); _write(os.path.join(target, "old"), b"OLD")
        before_old = _read(os.path.join(target, "old"))
        # force `os.rename(payload, dst)` to fail after backup moved aside
        real_rename = ws.os.rename
        def rename_fail(a, b, *args, **kw):
            if os.path.basename(str(b)) == "target" and "payload" in str(a):
                raise OSError("forced restore failure")
            return real_rename(a, b, *args, **kw)
        with mock.patch.object(ws.os, "rename", rename_fail):
            with self.assertRaises(OSError):
                restore_snapshot(snap, target)
        self.assertTrue(os.path.lexists(os.path.join(target, "old")))   # rollback restored target
        self.assertEqual(_read(os.path.join(target, "old")), before_old)   # pre-existing data preserved
        # snapshot source untouched
        self.assertEqual(_read(os.path.join(snap, "f")), b"snap")

    def test_restore_rejects_payload_changed_between_hash_and_copy(self) -> None:
        tmp = self._tmp(); src, _ = _src(tmp, content=b"SNAP"); snap = os.path.join(tmp, "snap")
        snapshot_workspace(src, snap)
        target = os.path.join(tmp, "target"); os.makedirs(target); _write(os.path.join(target, "keep"), b"KEEP")
        real = ws._safe_copy_tree
        def tampering(src_arg, dst_arg):
            st = real(src_arg, dst_arg)
            _write(os.path.join(dst_arg, "f"), b"TAMPERED")   # snapshot changed after expected hash
            return st
        with mock.patch.object(ws, "_safe_copy_tree", tampering):
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, target)
        self.assertEqual(_read(os.path.join(target, "keep")), b"KEEP")   # no rename happened
        self.assertEqual(_read(os.path.join(snap, "f")), b"SNAP")        # snapshot source intact

    def test_existing_destination_preserved_on_failure(self) -> None:
        tmp = self._tmp(); src, _ = _src(tmp); snap = os.path.join(tmp, "snap")
        snapshot_workspace(src, snap)
        target = os.path.join(tmp, "target"); os.makedirs(target); _write(os.path.join(target, "keep"), b"KEEP")
        before = _read(os.path.join(target, "keep"))
        with mock.patch.object(ws, "_safe_copy_tree", side_effect=RuntimeError("copy fail")):
            with self.assertRaises(RuntimeError):
                restore_snapshot(snap, target)
        self.assertTrue(os.path.lexists(os.path.join(target, "keep")))
        self.assertEqual(_read(os.path.join(target, "keep")), before)   # pre-existing not deleted

    def test_intermediate_directory_replaced_by_symlink_rejected_without_outside_read(self) -> None:
        tmp = self._tmp()
        root = os.path.join(tmp, "root"); sub = os.path.join(root, "sub"); final = os.path.join(sub, "final")
        os.makedirs(final); _write(os.path.join(final, "f"), b"INSIDE")
        outside = os.path.join(tmp, "outside"); outfinal = os.path.join(outside, "final")
        os.makedirs(outfinal); sentinel = os.path.join(outfinal, "f"); _write(sentinel, b"OUTSIDE-SENTINEL")
        os.rename(sub, sub + ".orig"); os.symlink(outside, sub)
        chunks: list[bytes] = []; real_read = ws.os.read
        def recording_read(fd, n):
            chunk = real_read(fd, n); chunks.append(chunk); return chunk
        with mock.patch.object(ws.os, "read", recording_read):
            with self.assertRaises(UnsafePath):
                _read_regular(os.path.join(final, "f"))
        self.assertNotIn(b"OUTSIDE-SENTINEL", b"".join(chunks))   # outside never read
        self.assertEqual(_read(sentinel), b"OUTSIDE-SENTINEL")    # sentinel intact

    def test_root_sub_final_f_snapshot_race_never_copies_outside_sentinel(self) -> None:
        tmp = self._tmp()
        root = os.path.join(tmp, "root"); sub = os.path.join(root, "sub"); final = os.path.join(sub, "final")
        os.makedirs(final); _write(os.path.join(final, "f"), b"INSIDE")
        outside = os.path.join(tmp, "outside"); outfinal = os.path.join(outside, "final")
        os.makedirs(outfinal); sentinel = os.path.join(outfinal, "f"); _write(sentinel, b"OUTSIDE-SENTINEL")
        dst = os.path.join(tmp, "snapshot")
        real_read_regular = ws._read_regular; swapped = {"done": False}
        chunks: list[bytes] = []; real_read = ws.os.read
        def recording_read(fd, n):
            chunk = real_read(fd, n); chunks.append(chunk); return chunk
        def racing_read_regular(full):
            # only after dst exists => during the copy phase (not the pre-copy hashes)
            if os.path.isdir(dst) and not swapped["done"]:
                os.rename(sub, sub + ".orig"); os.symlink(outside, sub); swapped["done"] = True
            return real_read_regular(full)
        with mock.patch.object(ws.os, "read", recording_read), \
             mock.patch.object(ws, "_read_regular", racing_read_regular):
            with self.assertRaises(UnsafePath):
                snapshot_workspace(root, dst)
        self.assertTrue(swapped["done"])
        self.assertNotIn(b"OUTSIDE-SENTINEL", b"".join(chunks))   # outside never read
        self.assertFalse(os.path.lexists(dst))                     # own partial destination cleaned
        self.assertEqual(_read(os.path.join(sub + ".orig", "final", "f")), b"INSIDE")   # source preserved
        self.assertEqual(_read(sentinel), b"OUTSIDE-SENTINEL")     # sentinel intact / never copied

    def test_snapshot_failure_cleans_only_own_partial_destination(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src)
        _write(os.path.join(src, "a"), b"A"); _write(os.path.join(src, "b"), b"B")
        dst = os.path.join(tmp, "snap")
        unrelated = os.path.join(tmp, "unrelated"); os.makedirs(unrelated)
        _write(os.path.join(unrelated, "keep"), b"KEEP")
        real = ws._read_regular
        def failing(full):
            if os.path.isdir(dst) and os.path.lexists(os.path.join(dst, "a")):
                raise RuntimeError("forced copy failure")
            return real(full)
        with mock.patch.object(ws, "_read_regular", failing):
            with self.assertRaises(RuntimeError):
                snapshot_workspace(src, dst)
        self.assertFalse(os.path.lexists(dst))                     # own partial destination removed
        self.assertEqual(_read(os.path.join(unrelated, "keep")), b"KEEP")   # unrelated data untouched
        self.assertEqual(_read(os.path.join(src, "a")), b"A")     # source untouched

    def test_normal_nested_file_snapshot_and_restore_succeeds(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "a", "b", "c")); os.makedirs(os.path.join(src, "a", "empty"))
        os.makedirs(os.path.join(src, "a", "readonly"))
        os.chmod(os.path.join(src, "a", "empty"), 0o700)
        _write(os.path.join(src, "a", "readonly", "inside"), b"RO")
        os.chmod(os.path.join(src, "a", "readonly"), 0o500)   # must not block copying its child
        _write(os.path.join(src, "a", "b", "c", "f"), b"NESTED")
        _write(os.path.join(src, "top"), b"TOP")
        dst = os.path.join(tmp, "snap")
        snap = snapshot_workspace(src, dst)
        self.assertEqual(snap.tree_sha256, ws.tree_sha256(src))
        self.assertEqual(_read(os.path.join(dst, "a", "b", "c", "f")), b"NESTED")
        self.assertTrue(os.path.isdir(os.path.join(dst, "a", "empty")))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dst, "a", "empty")).st_mode), 0o700)
        self.assertEqual(_read(os.path.join(dst, "a", "readonly", "inside")), b"RO")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dst, "a", "readonly")).st_mode), 0o500)
        target = os.path.join(tmp, "restored")
        self.assertEqual(restore_snapshot(snap, target), snap.tree_sha256)
        self.assertEqual(_read(os.path.join(target, "a", "b", "c", "f")), b"NESTED")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(target, "a", "empty")).st_mode), 0o700)
        self.assertEqual(_read(os.path.join(target, "a", "readonly", "inside")), b"RO")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(target, "a", "readonly")).st_mode), 0o500)


    def test_real_directory_replacement_detected_and_partial_dest_cleaned(self) -> None:
        tmp = self._tmp()
        root = os.path.join(tmp, "root"); sub = os.path.join(root, "sub"); final = os.path.join(sub, "final")
        os.makedirs(final); _write(os.path.join(final, "f"), b"INSIDE")
        outside = os.path.join(tmp, "outside"); outfinal = os.path.join(outside, "final")
        os.makedirs(outfinal); sentinel = os.path.join(outfinal, "f"); _write(sentinel, b"OUTSIDE-SENTINEL")
        dst = os.path.join(tmp, "snapshot")
        real_read_regular = ws._read_regular; swapped = {"done": False}
        def racing_read_regular(full):
            if os.path.isdir(dst) and not swapped["done"]:
                os.rename(sub, sub + ".orig")
                os.rename(outside, sub)          # real directory, NOT a symlink
                swapped["done"] = True
            return real_read_regular(full)
        with mock.patch.object(ws, "_read_regular", racing_read_regular):
            with self.assertRaises(UnsafePath):
                snapshot_workspace(root, dst)
        self.assertTrue(swapped["done"])
        self.assertFalse(os.path.lexists(dst))                       # partial destination cleaned
        self.assertEqual(_read(os.path.join(sub + ".orig", "final", "f")), b"INSIDE")  # source preserved
        self.assertEqual(_read(os.path.join(sub, "final", "f")), b"OUTSIDE-SENTINEL")  # outside data not modified

    def test_destination_directory_replacement_cannot_redirect_write(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(os.path.join(src, "sub"))
        _write(os.path.join(src, "sub", "f"), b"INSIDE")
        dst = os.path.join(tmp, "snap")
        outside = os.path.join(tmp, "outside"); os.makedirs(outside)
        sentinel = os.path.join(outside, "f"); _write(sentinel, b"OUTSIDE-SENTINEL")
        real = ws._read_regular; swapped = {"done": False}
        def racing(full):
            if os.path.isdir(os.path.join(dst, "sub")) and not swapped["done"]:
                os.rename(os.path.join(dst, "sub"), os.path.join(dst, "sub.orig"))
                os.symlink(outside, os.path.join(dst, "sub"))
                swapped["done"] = True
            return real(full)
        with mock.patch.object(ws, "_read_regular", racing):
            with self.assertRaises(UnsafePath):
                _safe_copy_tree(src, dst)
        self.assertTrue(swapped["done"])
        self.assertFalse(os.path.lexists(dst))                       # own destination cleaned
        self.assertEqual(_read(sentinel), b"OUTSIDE-SENTINEL")       # no write through symlink

    def test_destination_root_replacement_not_deleted_on_failure(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src)
        _write(os.path.join(src, "a"), b"A"); _write(os.path.join(src, "b"), b"B")
        dst = os.path.join(tmp, "snap")
        real = ws._read_regular; swapped = {"done": False}
        def racing(full):
            if os.path.isdir(dst) and not swapped["done"]:
                os.rename(dst, dst + ".orig")
                os.makedirs(dst)
                _write(os.path.join(dst, "REPLACEMENT"), b"KEEP")
                swapped["done"] = True
                raise RuntimeError("forced failure after destination replacement")
            return real(full)
        with mock.patch.object(ws, "_read_regular", racing):
            with self.assertRaises(RuntimeError):
                snapshot_workspace(src, dst)
        self.assertTrue(swapped["done"])
        self.assertEqual(_read(os.path.join(dst, "REPLACEMENT")), b"KEEP")  # not deleted by cleanup

    def test_snapshot_post_copy_failure_preserves_replacement_destination(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src); _write(os.path.join(src, "a"), b"A")
        dst = os.path.join(tmp, "snap")
        real = ws._safe_copy_tree
        def racing(src_arg, dst_arg):
            st = real(src_arg, dst_arg)
            os.rename(dst_arg, dst_arg + ".orig")
            os.makedirs(dst_arg); _write(os.path.join(dst_arg, "REPLACEMENT"), b"KEEP")
            return st
        with mock.patch.object(ws, "_safe_copy_tree", racing):
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, dst)
        self.assertEqual(_read(os.path.join(dst, "REPLACEMENT")), b"KEEP")

    def test_restore_parent_replacement_cannot_touch_outside_target(self) -> None:
        tmp = self._tmp()
        snap_src = os.path.join(tmp, "snap_src"); os.makedirs(snap_src)
        _write(os.path.join(snap_src, "f"), b"SNAP")
        snap = snapshot_workspace(snap_src, os.path.join(tmp, "snap"))
        parent = os.path.join(tmp, "parent"); target = os.path.join(parent, "target")
        os.makedirs(target); _write(os.path.join(target, "old"), b"OLD")
        outside = os.path.join(tmp, "outside"); os.makedirs(os.path.join(outside, "target"))
        sentinel = os.path.join(outside, "target", "OUTSIDE-SENTINEL"); _write(sentinel, b"OUTSIDE")
        real_rename = ws.os.rename; swapped = {"done": False}
        def racing_rename(a, b, *args, **kw):
            if not swapped["done"]:
                swapped["done"] = True
                real_rename(parent, parent + ".orig")     # real rename, not the patched one
                os.symlink(outside, parent)
            if "payload" in str(a) and os.path.isabs(str(a)):
                # old path-based code would resolve this through the swapped parent
                fake = os.path.join(outside, os.path.relpath(str(a), parent))
                os.makedirs(fake, exist_ok=True); _write(os.path.join(fake, "fake"), b"FAKE")
            return real_rename(a, b, *args, **kw)
        with mock.patch.object(ws.os, "rename", racing_rename):
            restore_snapshot(snap, target)                # final rename/rollback use pinned parent
        self.assertTrue(swapped["done"])
        self.assertEqual(_read(sentinel), b"OUTSIDE")     # outside target untouched
        self.assertEqual(_read(os.path.join(parent + ".orig", "target", "f")), b"SNAP")  # restored in real parent

    def test_restore_fails_closed_without_dir_fd_rename(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src); _write(os.path.join(src, "f"), b"SNAP")
        snap = snapshot_workspace(src, os.path.join(tmp, "snap"))
        target = os.path.join(tmp, "target"); os.makedirs(target)
        sentinel = os.path.join(target, "SENTINEL"); _write(sentinel, b"KEEP")
        with mock.patch.object(ws, "_RENAME_DIR_FD", False):
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, target)
        self.assertEqual(_read(sentinel), b"KEEP")

    def test_hardlink_policy_copies_content_and_never_writes_outside_inode(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src)
        outside = os.path.join(tmp, "outside"); _write(outside, b"OUTSIDE-INODE")
        os.link(outside, os.path.join(src, "linked"))
        self.assertEqual(os.stat(outside).st_nlink, 2)
        snap = snapshot_workspace(src, os.path.join(tmp, "snap"))
        self.assertEqual(_read(os.path.join(snap.dest, "linked")), b"OUTSIDE-INODE")  # content copied
        target = os.path.join(tmp, "target"); os.makedirs(target)
        os.link(outside, os.path.join(target, "oldlink"))
        restore_snapshot(snap, target)
        self.assertEqual(_read(outside), b"OUTSIDE-INODE")            # outside inode not modified
        self.assertGreaterEqual(os.stat(outside).st_nlink, 2)         # source link preserved
        self.assertEqual(_read(os.path.join(target, "linked")), b"OUTSIDE-INODE")

    def test_mount_point_policy_traversed_where_bind_mount_supported(self) -> None:
        if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
            self.skipTest("bind-mount test requires POSIX root")
        import subprocess
        tmp = tempfile.mkdtemp()
        mounted = False
        mnt = os.path.join(tmp, "src", "mnt")
        try:
            src = os.path.join(tmp, "src"); os.makedirs(mnt)
            outside = os.path.join(tmp, "outside"); os.makedirs(outside)
            _write(os.path.join(outside, "f"), b"MOUNTED")
            r = subprocess.run(["mount", "--bind", outside, mnt],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if r.returncode != 0:
                self.skipTest("bind mount not permitted on this platform")
            mounted = True
            snapshot_workspace(src, os.path.join(tmp, "snap"))
            self.assertEqual(_read(os.path.join(tmp, "snap", "mnt", "f")), b"MOUNTED")
            self.assertEqual(_read(os.path.join(outside, "f")), b"MOUNTED")
        finally:
            if mounted:
                subprocess.run(["umount", mnt], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not mounted or not os.path.ismount(mnt):
                shutil.rmtree(tmp, ignore_errors=True)

    def test_read_regular_closes_all_descriptors_on_success_and_failure(self) -> None:
        tmp = self._tmp()
        root = os.path.join(tmp, "root"); os.makedirs(os.path.join(root, "sub", "final"))
        good = os.path.join(root, "sub", "final", "f"); _write(good, b"OK")
        outside = os.path.join(tmp, "outside"); os.makedirs(outside)
        os.symlink(outside, os.path.join(root, "link"))
        for path, raises, resolve in ((good, False, True), (os.path.join(root, "missing"), True, True),
                             (os.path.join(root, "link", "x"), True, False)):
            read_path = os.path.realpath(path) if resolve else path
            opened: list[int] = []; closed: list[int] = []
            real_open = ws.os.open; real_close = ws.os.close
            def track_open(*a, **k):
                fd = real_open(*a, **k); opened.append(fd); return fd
            def track_close(fd):
                closed.append(fd); return real_close(fd)
            with mock.patch.object(ws.os, "open", track_open), mock.patch.object(ws.os, "close", track_close):
                if raises:
                    with self.assertRaises(Exception):
                        _read_regular(read_path)
                else:
                    self.assertEqual(_read_regular(read_path), b"OK")
            self.assertTrue(opened)
            self.assertEqual(sorted(opened), sorted(closed), f"descriptor leak for {path!r}")

    def test_copy_tree_closes_all_descriptors_on_injected_destination_failure(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src"); os.makedirs(src); _write(os.path.join(src, "a"), b"A")
        dst = os.path.join(tmp, "snap")
        real_read = ws._read_regular
        def failing(full):
            if os.path.isdir(dst):
                raise OSError("injected destination failure")
            return real_read(full)
        opened: list[int] = []; closed: list[int] = []
        real_open = ws.os.open; real_close = ws.os.close
        def track_open(*a, **k):
            fd = real_open(*a, **k); opened.append(fd); return fd
        def track_close(fd):
            closed.append(fd); return real_close(fd)
        with mock.patch.object(ws, "_read_regular", failing), \
             mock.patch.object(ws.os, "open", track_open), mock.patch.object(ws.os, "close", track_close):
            with self.assertRaises(OSError):
                _safe_copy_tree(src, dst)
        self.assertFalse(os.path.lexists(dst))
        self.assertTrue(opened)
        self.assertEqual(sorted(opened), sorted(closed))

    def test_fail_closed_when_required_capabilities_unavailable(self) -> None:
        tmp = self._tmp()
        f = os.path.join(tmp, "f"); _write(f, b"X")
        for attr, value in (("_O_NOFOLLOW", 0), ("_O_DIRECTORY", 0),
                            ("_OPEN_DIR_FD", False), ("_LSTAT_DIR_FD", False)):
            with mock.patch.object(ws, attr, value):
                with self.assertRaises(UnsafePath):
                    _read_regular(f)

    def test_lstat_dir_fd_capability_detected_when_stat_supported(self) -> None:
        # Python 3.11 omits os.lstat from supports_dir_fd although lstat(dir_fd=...) works.
        if os.stat in os.supports_dir_fd:
            self.assertTrue(ws._LSTAT_DIR_FD)


if __name__ == "__main__":
    unittest.main()
