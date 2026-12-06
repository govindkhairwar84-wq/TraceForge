"""Root-path symlink resolution vs strict in-tree symlink rejection. Temp dirs only."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from cassetteagent.workspace import UnsafePath, snapshot_workspace, restore_snapshot


@unittest.skipIf(os.name == "nt", "Windows does not provide the required dir_fd/O_NOFOLLOW traversal")
class SymlinkedRootTests(unittest.TestCase):
    def _tmp(self) -> str:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_root_path_inside_symlinked_folder_snapshot_and_restore(self) -> None:
        tmp = self._tmp()
        real = os.path.join(tmp, "real")
        os.makedirs(os.path.join(real, "src", "sub"))
        with open(os.path.join(real, "src", "sub", "f"), "wb") as fh:
            fh.write(b"ROOT-SYMLINK-OK")
        alias = os.path.join(tmp, "alias")
        os.symlink(real, alias)                       # macOS-like /var -> /private/var
        snap = snapshot_workspace(os.path.join(alias, "src"), os.path.join(alias, "snap"))
        target = os.path.join(alias, "target")
        self.assertEqual(restore_snapshot(snap, target), snap.tree_sha256)
        with open(os.path.join(target, "sub", "f"), "rb") as fh:
            self.assertEqual(fh.read(), b"ROOT-SYMLINK-OK")

    def test_symlink_inside_tree_still_rejected(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "sub"))
        with open(os.path.join(src, "sub", "f"), "wb") as fh:
            fh.write(b"x")
        os.symlink(os.path.join(src, "sub", "f"), os.path.join(src, "sub", "link"))
        with self.assertRaises(UnsafePath):
            snapshot_workspace(src, os.path.join(tmp, "snap"))

    def test_symlink_inside_tree_pointing_outside_rejected(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "sub"))
        outside = os.path.join(tmp, "outside")
        with open(outside, "wb") as fh:
            fh.write(b"OUTSIDE-SENTINEL")
        os.symlink(outside, os.path.join(src, "sub", "out"))
        with self.assertRaises(UnsafePath):
            snapshot_workspace(src, os.path.join(tmp, "snap"))
        with open(outside, "rb") as fh:
            self.assertEqual(fh.read(), b"OUTSIDE-SENTINEL")

    def test_dest_symlink_alias_of_src_still_rejected(self) -> None:
        tmp = self._tmp()
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        with open(os.path.join(src, "f"), "wb") as fh:
            fh.write(b"x")
        alias = os.path.join(tmp, "alias")
        os.symlink(src, alias)
        with self.assertRaises(UnsafePath):
            snapshot_workspace(src, alias)
        with open(os.path.join(src, "f"), "rb") as fh:
            self.assertEqual(fh.read(), b"x")


if __name__ == "__main__":
    unittest.main()
