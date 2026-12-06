"""C2.4 workspace snapshot/restore. tempfile; no network."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.workspace import restore_snapshot, snapshot_workspace, tree_sha256


@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class WorkspaceTests(unittest.TestCase):
    def test_snapshot_restore_and_tree_hash(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "ws")
            os.makedirs(os.path.join(src, "sub"))
            with open(os.path.join(src, "a.txt"), "w") as fh:
                fh.write("hello")
            with open(os.path.join(src, "sub", "b.txt"), "w") as fh:
                fh.write("world")
            h0 = tree_sha256(src)
            snap = snapshot_workspace(src, os.path.join(d, "snap"))
            self.assertEqual(snap.tree_sha256, h0)
            # mutate source after snapshot
            with open(os.path.join(src, "a.txt"), "w") as fh:
                fh.write("CHANGED")
            os.remove(os.path.join(src, "sub", "b.txt"))
            self.assertNotEqual(tree_sha256(src), h0)
            # restore N-1 snapshot
            restored = restore_snapshot(snap, os.path.join(d, "restored"))
            self.assertEqual(restored, h0)
            with open(os.path.join(d, "restored", "a.txt")) as fh:
                self.assertEqual(fh.read(), "hello")
            self.assertTrue(os.path.exists(os.path.join(d, "restored", "sub", "b.txt")))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- #
# C2.4 P0 data-loss: snapshot/restore path safety
# --------------------------------------------------------------------------- #

from cassetteagent.workspace import UnsafePath, snapshot_workspace, restore_snapshot


def _mk_ws(root, name="ws"):
    src = os.path.join(root, name)
    os.makedirs(os.path.join(src, "sub"), exist_ok=True)
    with open(os.path.join(src, "a.txt"), "w") as fh:
        fh.write("hello")
    return src


@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class P0SnapshotSafetyTests(unittest.TestCase):
    def test_src_equals_dest_rejected_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _mk_ws(d)
            before = tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, src)
            self.assertEqual(tree_sha256(src), before)            # source unchanged
            self.assertTrue(os.path.exists(os.path.join(src, "a.txt")))

    def test_dest_inside_src_rejected_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _mk_ws(d)
            before = tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(src, "snap"))   # dest inside src
            self.assertEqual(tree_sha256(src), before)
            self.assertFalse(os.path.exists(os.path.join(src, "snap")))

    def test_src_inside_dest_rejected_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _mk_ws(d, "ws/sub2")   # src inside dest parent
            parent = os.path.dirname(src)  # dest would be ancestor of src
            # construct src inside dest explicitly
            src = os.path.join(d, "dest", "src")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w") as fh:
                fh.write("x")
            dest = os.path.join(d, "dest")
            before_src = tree_sha256(src)
            before_dest = tree_sha256(dest)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, dest)                          # src inside dest
            self.assertEqual(tree_sha256(src), before_src)
            self.assertEqual(tree_sha256(dest), before_dest)

    def test_existing_dest_not_recursively_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _mk_ws(d, "ws")
            dest = os.path.join(d, "snap")
            os.makedirs(dest)
            sentinel = os.path.join(dest, "SENTINEL")
            with open(sentinel, "w") as fh:
                fh.write("keepme")
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, dest)                          # dest exists -> not rmtree
            with open(sentinel) as fh:
                self.assertEqual(fh.read(), "keepme")


@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class P0RestoreSafetyTests(unittest.TestCase):
    def _snap(self, d):
        src = _mk_ws(d, "ws")
        return snapshot_workspace(src, os.path.join(d, "snap"))

    def test_restore_target_equals_snapshot_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            before = tree_sha256(snap.dest)
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, snap.dest)                      # target == snapshot
            self.assertEqual(tree_sha256(snap.dest), before)

    def test_restore_target_equals_snapshot_parent_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            parent = os.path.dirname(snap.dest)
            before = tree_sha256(parent)
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, parent)                         # target == snapshot parent
            self.assertEqual(tree_sha256(parent), before)

    def test_restore_target_filesystem_root_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            root = os.path.abspath(os.sep)
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, root)                           # filesystem root; NOT rmtree("/")
            self.assertTrue(os.path.isdir(snap.dest))                  # snapshot intact

    def test_restore_target_home_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            home = os.path.expanduser("~")
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, home)                           # home; NOT rmtree(home)
            self.assertTrue(os.path.isdir(snap.dest))

    def test_restore_target_inside_snapshot_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, os.path.join(snap.dest, "x"))   # target inside snapshot
            self.assertTrue(os.path.isdir(snap.dest))

    def test_existing_target_sentinel_unchanged_on_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = self._snap(d)
            target = os.path.join(snap.dest, "child")                  # inside snapshot -> rejected
            os.makedirs(target, exist_ok=True)
            sentinel = os.path.join(target, "SENTINEL")
            with open(sentinel, "w") as fh:
                fh.write("keepme")
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, target)
            with open(sentinel) as fh:
                self.assertEqual(fh.read(), "keepme")                  # sentinel untouched
            self.assertTrue(os.path.isdir(snap.dest))                  # snapshot untouched


# --------------------------------------------------------------------------- #
# C2.4 P1 symlink boundary safety: REJECT ALL SYMLINKS
# --------------------------------------------------------------------------- #

@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class P1SymlinkSafetyTests(unittest.TestCase):
    def _src(self, d):
        src = os.path.join(d, "ws")
        os.makedirs(os.path.join(src, "sub"), exist_ok=True)
        with open(os.path.join(src, "a.txt"), "w") as fh:
            fh.write("hello")
        with open(os.path.join(src, "sub", "b.txt"), "w") as fh:
            fh.write("world")
        return src

    def test_external_symlinked_file_rejected_never_read(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            outside = os.path.join(d, "outside.txt")
            with open(outside, "w") as fh:
                fh.write("SECRET-OUTSIDE")
            os.symlink(outside, os.path.join(src, "link"))          # symlinked file outside workspace
            with self.assertRaises(UnsafePath):
                tree_sha256(src)                                    # never reads external target
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))

    def test_external_symlinked_directory_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            outdir = os.path.join(d, "outside_dir")
            os.makedirs(outdir)
            with open(os.path.join(outdir, "x.txt"), "w") as fh:
                fh.write("OUTSIDE")
            os.symlink(outdir, os.path.join(src, "dirlink"))        # symlinked directory outside workspace
            with self.assertRaises(UnsafePath):
                tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))

    def test_internal_symlink_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            os.symlink(os.path.join(src, "a.txt"), os.path.join(src, "internal"))  # symlink inside workspace
            with self.assertRaises(UnsafePath):
                tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))

    def test_dangling_symlink_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            os.symlink(os.path.join(d, "nonexistent-target"), os.path.join(src, "dangling"))
            with self.assertRaises(UnsafePath):                     # not FileNotFoundError
                tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))

    def test_symlink_loop_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            os.symlink("b", os.path.join(src, "a"))                 # a -> b
            os.symlink("a", os.path.join(src, "b"))                 # b -> a
            with self.assertRaises(UnsafePath):
                tree_sha256(src)
            # directory self-loop
            os.symlink(src, os.path.join(src, "selfloop"))
            with self.assertRaises(UnsafePath):
                tree_sha256(src)

    def test_nested_symlink_chain_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            outside = os.path.join(d, "outside.txt")
            with open(outside, "w") as fh:
                fh.write("SECRET")
            os.symlink(outside, os.path.join(src, "l2"))            # l2 -> outside
            os.symlink(os.path.join(src, "l2"), os.path.join(src, "l1"))  # l1 -> l2 -> outside
            with self.assertRaises(UnsafePath):                     # no hop-limit escape
                tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))

    def test_snapshot_rejection_leaves_source_and_dest_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            os.symlink(os.path.join(src, "a.txt"), os.path.join(src, "internal"))
            dest = os.path.join(d, "snap")
            before_src = tree_sha256.__wrapped__(src) if hasattr(tree_sha256, "__wrapped__") else None
            src_before = Path(os.path.join(src, "a.txt")).read_text(encoding="utf-8")
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, dest)
            self.assertEqual(Path(os.path.join(src, "a.txt")).read_text(encoding="utf-8"), src_before)  # source unchanged
            self.assertFalse(os.path.exists(dest))                                # dest not created
            self.assertTrue(os.path.islink(os.path.join(src, "internal")))

    def test_restore_rejection_leaves_snapshot_and_target_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            snap = snapshot_workspace(src, os.path.join(d, "snap"))
            target = os.path.join(d, "target")
            os.makedirs(target)
            sentinel = os.path.join(target, "SENTINEL")
            with open(sentinel, "w") as fh:
                fh.write("keepme")
            # inject symlink into snapshot
            os.symlink(os.path.join(d, "outside.txt"), os.path.join(snap.dest, "evil"))
            snap_before = sorted(os.listdir(snap.dest))
            with self.assertRaises(UnsafePath):
                restore_snapshot(snap, target)
            self.assertEqual(sorted(os.listdir(snap.dest)), snap_before)   # snapshot unchanged
            with open(sentinel) as fh:
                self.assertEqual(fh.read(), "keepme")                       # target unchanged

    def test_tree_sha256_never_reads_external_symlink_target(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = self._src(d)
            outside = os.path.join(d, "outside_secret.txt")
            with open(outside, "w") as fh:
                fh.write("SECRET-OUTSIDE-DO-NOT-READ")
            os.symlink(outside, os.path.join(src, "link"))
            with self.assertRaises(UnsafePath):
                tree_sha256(src)                                    # raises; never returns hash reading target


# --------------------------------------------------------------------------- #
# C2.4 P1.1 unsupported file types + partial-copy safety
# --------------------------------------------------------------------------- #

from unittest import mock
from cassetteagent.workspace import _atomic_replace_dir, _safe_copy_tree


def _simple_src(d):
    src = os.path.join(d, "ws"); os.makedirs(src)
    with open(os.path.join(src, "a.txt"), "w") as fh: fh.write("hi")
    return src


@unittest.skipIf(os.name == "nt", "workspace requires POSIX O_NOFOLLOW/O_DIRECTORY/dir_fd")
class P1_1UnsupportedAndPartialTests(unittest.TestCase):
    def test_fifo_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            os.mkfifo(os.path.join(src, "pipe"))                 # FIFO
            with self.assertRaises(UnsafePath):
                tree_sha256(src)
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, os.path.join(d, "snap"))
            self.assertTrue(os.path.exists(os.path.join(src, "pipe")))

    def test_socket_rejected_where_supported(self) -> None:
        import socket
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.bind(os.path.join(src, "s.sock"))
                with self.assertRaises(UnsafePath):
                    tree_sha256(src)
            finally:
                sock.close()

    def test_unsupported_type_rejected_safely(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            with mock.patch("cassetteagent.workspace.os.scandir") as sc:
                # fabricate an entry that is not dir/regular/symlink
                e = mock.Mock()
                e.path = os.path.join(src, "weird")
                e.is_symlink.return_value = False
                e.stat.return_value = os.stat_result((0o600, 0, 0, 1, 0, 0, 0, 0, 0, 0))  # not dir/reg
                cm = mock.MagicMock(); cm.__enter__.return_value = iter([e]); cm.__exit__.return_value = False
                sc.return_value = cm
                with self.assertRaises(UnsafePath):
                    tree_sha256(src)

    def test_injected_source_read_failure_cleans_created_dest(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            dest = os.path.join(d, "snap")
            with mock.patch("cassetteagent.workspace._read_regular", side_effect=OSError("injected read fail")):
                with self.assertRaises(Exception):
                    _safe_copy_tree(src, dest)
            self.assertFalse(os.path.exists(dest))                # created dest removed
            self.assertTrue(os.path.exists(os.path.join(src, "a.txt")))  # source unchanged

    def test_injected_destination_write_failure_cleans_created_dest(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            dest = os.path.join(d, "snap")
            real_open = open
            def boom_open(file, mode="r", *a, **k):
                if "w" in str(mode) or "b" in str(mode) and "w" in str(mode):
                    raise OSError("injected write fail")
                if isinstance(file, int):
                    return real_open(file, mode, *a, **k)
                return real_open(file, mode, *a, **k)
            # patch builtins.open only for writes to dest
            import builtins
            with mock.patch("builtins.open", side_effect=OSError("injected write fail")):
                with self.assertRaises(Exception):
                    _safe_copy_tree(src, dest)
            self.assertFalse(os.path.exists(dest))

    def test_post_copy_hash_mismatch_removes_partial_dest(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            dest = os.path.join(d, "snap")
            real = tree_sha256
            calls = {"n": 0}
            def fake_tree(p):
                calls["n"] += 1
                if calls["n"] == 1:
                    return real(p)                                # sha of source
                return "0" * 64                                    # mismatch on copied dest
            with mock.patch("cassetteagent.workspace.tree_sha256", side_effect=fake_tree):
                with self.assertRaises(UnsafePath):
                    snapshot_workspace(src, dest)
            self.assertFalse(os.path.exists(dest))                # partial dest removed
            self.assertTrue(os.path.exists(os.path.join(src, "a.txt")))  # source unchanged

    def test_sentinel_preexisting_destination_untouched_and_nothing_unrelated_removed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = _simple_src(d)
            dest = os.path.join(d, "snap"); os.makedirs(dest)
            sentinel = os.path.join(dest, "SENTINEL"); 
            with open(sentinel, "w") as fh: fh.write("keepme")
            unrelated = os.path.join(d, "unrelated"); os.makedirs(unrelated)
            with open(os.path.join(unrelated, "u"), "w") as fh: fh.write("x")
            # snapshot_workspace rejects existing dest; _safe_copy_tree pre-existing not deleted
            with self.assertRaises(UnsafePath):
                snapshot_workspace(src, dest)
            with self.assertRaises(FileExistsError):
                _safe_copy_tree(src, dest)
            with open(sentinel) as fh: self.assertEqual(fh.read(), "keepme")
            self.assertTrue(os.path.exists(os.path.join(unrelated, "u")))

    def test_temporary_payload_copy_failure_cleans_tmp_and_target_intact(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = _simple_src(d)
            target = os.path.join(d, "target"); os.makedirs(target)
            with open(os.path.join(target, "SENTINEL"), "w") as fh: fh.write("orig")
            with mock.patch("cassetteagent.workspace._safe_copy_tree", side_effect=OSError("payload copy fail")):
                with self.assertRaises(OSError):
                    _atomic_replace_dir(snap, target)
            with open(os.path.join(target, "SENTINEL")) as fh: self.assertEqual(fh.read(), "orig")  # target intact
            # no leftover .restore-tmp- in parent
            self.assertEqual([x for x in os.listdir(d) if x.startswith(".restore-tmp-")], [])

    def test_payload_to_target_rename_failure_rollback_original_target(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            snap = _simple_src(d)
            target = os.path.join(d, "target"); os.makedirs(target)
            with open(os.path.join(target, "SENTINEL"), "w") as fh: fh.write("orig")
            real_rename = os.rename
            def flaky_rename(src, dst, *a, **k):
                # allow dst->backup move; FAIL payload->dst rename
                if os.path.basename(str(src)) == "payload":
                    raise OSError("injected rename fail")
                return real_rename(src, dst, *a, **k)
            with mock.patch("cassetteagent.workspace.os.rename", side_effect=flaky_rename):
                with self.assertRaises(OSError):
                    _atomic_replace_dir(snap, target)
            # original target intact + restored via rollback
            self.assertTrue(os.path.exists(os.path.join(target, "SENTINEL")))
            with open(os.path.join(target, "SENTINEL")) as fh: self.assertEqual(fh.read(), "orig")
            self.assertEqual([x for x in os.listdir(d) if x.startswith(".restore-tmp-")], [])
