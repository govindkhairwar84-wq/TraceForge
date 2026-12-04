"""Workspace snapshot / restore for forking (C2.4). No network; no original-WAL write.

- per-step snapshot: tree hash + copy (`shutil`); restore **N-1** for fork reproducibility.
- honest: proxy sees HTTP only; local shell/file tools invisible; `http-only` vs `full`;
  **no "zero duplicate side-effects" claim.** idempotency/resume or tool-event capture still needed.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass


class UnsafePath(Exception):
    """Unsafe snapshot/restore path (overlap, root/home, existing, traversal). NOT a silent delete."""


def _canonical(path: str) -> str:
    return os.path.normpath(os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def _is_relative_to(child: str, parent: str) -> bool:
    child = os.path.normpath(child)
    parent = os.path.normpath(parent)
    if child == parent:
        return True
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def _overlaps(a: str, b: str) -> bool:
    """True if a==b or one is an ancestor of the other."""
    return _is_relative_to(a, b) or _is_relative_to(b, a)


def _home() -> str:
    return _canonical(os.path.expanduser("~"))


@dataclass(frozen=True)
class WorkspaceSnapshot:
    source: str
    dest: str
    tree_sha256: str


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _scan_tree(root: str) -> list[tuple[str, str, bool]]:
    """Scan tree WITHOUT following symlinks. Returns [(rel, full, is_dir)]. Rejects ANY symlink.

    Uses `os.scandir` + `lstat`. **Never reads a symlink target.** `UnsafePath` on symlink /
    symlinked dir / dangling / loop / nested / external / internal. NOT `os.path.realpath`.
    """
    root = os.path.abspath(os.path.expanduser(root))
    if os.path.islink(root):
        raise UnsafePath(f"symlink not allowed in workspace: {root}")
    if not os.path.isdir(root):
        raise UnsafePath(f"not a directory: {root}")
    out: list[tuple[str, str, bool]] = []
    stack: list[str] = [root]
    while stack:
        d = stack.pop()
        with os.scandir(d) as it:
            for entry in it:
                full = entry.path
                rel = os.path.relpath(full, root)
                if entry.is_symlink():                     # symlink (file/dir/dangling/loop/nested)
                    raise UnsafePath(f"symlink not allowed in workspace: {full}")
                st = entry.stat(follow_symlinks=False)     # lstat
                if stat.S_ISDIR(st.st_mode):
                    out.append((rel, full, True))
                    stack.append(full)
                elif stat.S_ISREG(st.st_mode):
                    out.append((rel, full, False))
                else:
                    # reject EVERY unsupported filesystem object; do NOT open/read it
                    raise UnsafePath(f"unsupported filesystem object: {full} (mode={st.st_mode})")
    out.sort(key=lambda t: t[0])
    return out


def _safe_remove_created(path: str) -> None:
    """Remove a path created by this invocation; never follow symlinks; never raise."""
    try:
        if os.path.islink(path):
            os.unlink(path)
        elif os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)   # rmtree does not follow symlinks
        elif os.path.lexists(path):
            os.unlink(path)
    except OSError:
        pass


def _st_sig(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _read_regular(full: str) -> bytes:
    """Read a regular file `O_NOFOLLOW`; pinned parent `dir_fd`; identity/metadata re-checked around read.

    Rejects symlink / non-regular / directory replacement; `os.path.samestat` + size/mtime/ctime/ino re-check
    reduces in-place-mutation TOCTOU. NOT a proof against adversarial races (see `_safe_copy_tree` hash checks).
    Never reads a symlink target.
    """
    full = os.path.abspath(full)
    parent = os.path.dirname(full) or os.sep
    name = os.path.basename(full)
    _O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
    dir_fd = os.open(parent, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
    try:
        lst_before = os.lstat(name, dir_fd=dir_fd)
        if stat.S_ISLNK(lst_before.st_mode) or not stat.S_ISREG(lst_before.st_mode):
            raise UnsafePath(f"not a regular file / symlink: {full}")
        fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW, dir_fd=dir_fd)
        try:
            st1 = os.fstat(fd)
            if not stat.S_ISREG(st1.st_mode):
                raise UnsafePath(f"not a regular file: {full}")
            if not os.path.samestat(lst_before, st1):
                raise UnsafePath(f"file identity changed before read: {full}")
            sig1 = _st_sig(st1)
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            data = b"".join(chunks)
            st2 = os.fstat(fd)
            # re-read to detect in-place mutation during first read
            os.lseek(fd, 0, os.SEEK_SET)
            re_chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                re_chunks.append(chunk)
            st3 = os.fstat(fd)
            lst_after = os.lstat(name, dir_fd=dir_fd)
            if _st_sig(st2) != sig1 or _st_sig(st3) != sig1:
                raise UnsafePath(f"file modified during read: {full}")
            if stat.S_ISLNK(lst_after.st_mode) or not stat.S_ISREG(lst_after.st_mode):
                raise UnsafePath(f"not regular / symlink after read: {full}")
            if not os.path.samestat(st1, lst_after) or _st_sig(lst_after) != sig1:
                raise UnsafePath(f"file identity/metadata changed during read: {full}")
            if b"".join(re_chunks) != data:
                raise UnsafePath(f"file content changed during read: {full}")
            return data
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _safe_copy_tree(src: str, dst: str) -> None:
    """Copy tree with NO symlink following/creating; `O_NOFOLLOW`; re-scan; preserve dirs/perms.

    If anything fails after `dst` is created, remove **only `dst` created by THIS invocation**
    (never a pre-existing destination; `exist_ok=False`; no symlink follow). Original exception
    is re-raised. Partial-copy is not left behind.
    """
    src = os.path.abspath(src)
    src_sha_before = tree_sha256(src)                      # TF-07: verify source unchanged across copy
    entries = _scan_tree(src)                              # validate source (no symlinks/unsupported)
    created_dest = False
    try:
        os.makedirs(dst, exist_ok=False)                   # pre-existing dst -> error; not touched
        created_dest = True
        # create directories first (incl. empty)
        for rel, full, is_dir in sorted(entries, key=lambda t: (t[0].count(os.sep), t[0])):
            if is_dir:
                os.makedirs(os.path.join(dst, rel), exist_ok=True)
        # copy regular files with O_NOFOLLOW; re-check not symlink
        for rel, full, is_dir in entries:
            if is_dir:
                continue
            if os.path.islink(full):                       # introduced after scan?
                raise UnsafePath(f"symlink introduced before copy: {full}")
            data = _read_regular(full)                     # O_NOFOLLOW + fstat
            target = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as out:
                out.write(data)
            try:
                shutil.copystat(full, target, follow_symlinks=False)
            except OSError:
                pass
        # TF-07: detect concurrent source mutation / inconsistent copy (not full openat race-freedom).
        if tree_sha256(src) != src_sha_before:
            raise UnsafePath("source changed during copy")
        # re-scan output: no symlinks/unsupported introduced + copied tree hash matches source
        if _scan_tree(dst) is None:
            pass
        if tree_sha256(dst) != src_sha_before:
            raise UnsafePath("copied tree hash mismatch")
    except Exception:
        if created_dest:
            _safe_remove_created(dst)                      # only cleanup what we created
        raise


def _tree_files(root: str) -> list[tuple[str, str]]:
    """Regular files (no symlinks) as (rel, full). Uses `_scan_tree`."""
    return [(rel, full) for (rel, full, is_dir) in _scan_tree(root) if not is_dir]


def tree_sha256(root: str) -> str:
    """Ordered tree hash over relpath + file bytes. **No symlinks (UnsafePath); never reads target.**"""
    h = hashlib.sha256()
    root = os.path.abspath(os.path.expanduser(root))
    for rel, full in _tree_files(root):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(_read_regular(full))                      # O_NOFOLLOW; not a symlink
        h.update(b"\0")
    return h.hexdigest()


def snapshot_workspace(src: str, dest: str) -> WorkspaceSnapshot:
    """Snapshot `src` to a **new** `dest`. Returns tree hash.

    P0 safety:
    - canonical `src`/`dest`.
    - `src == dest` -> `UnsafePath`.
    - **ancestor/descendant overlap** (`dest` inside `src`, `src` inside `dest`) -> `UnsafePath`.
    - **existing `dest` is NOT recursively deleted/replaced** (`UnsafePath`; use a non-existent path).
    - invalid input -> `src` and `dest` unchanged (no mutation before checks).
    """
    src = _canonical(src)
    dest = _canonical(dest)
    if not os.path.isdir(src):
        raise UnsafePath(f"src is not a directory: {src}")
    if src == dest:
        raise UnsafePath(f"src == dest: {src}")
    if _overlaps(src, dest):
        raise UnsafePath(f"src/dest overlap (ancestor-descendant): {src} <-> {dest}")
    if os.path.lexists(dest):
        raise UnsafePath(f"dest already exists; not recursively deleting/replacing: {dest}")
    _scan_tree(src)                                # reject symlinks in source BEFORE touching dest
    sha = tree_sha256(src)
    _safe_copy_tree(src, dest)                     # no symlink follow/create; O_NOFOLLOW; re-scan
    try:
        copied = tree_sha256(dest)
        if copied != sha:                          # verify copied snapshot hash == source hash
            raise UnsafePath(f"snapshot hash mismatch: {sha} != {copied}")
    except Exception:
        _safe_remove_created(dest)                 # remove only partial dest created by this invocation
        raise                                      # source unchanged; existing dest not touched
    return WorkspaceSnapshot(source=src, dest=dest, tree_sha256=sha)


def restore_snapshot(snapshot: WorkspaceSnapshot | str, target: str) -> str:
    """Restore snapshot dir to `target`. Returns tree hash.

    P0 safety:
    - canonical `snap_dir`/`target`.
    - `target == snapshot dir` -> `UnsafePath`.
    - `target` **inside** snapshot -> `UnsafePath`.
    - `target == snapshot parent`, or any **unsafe ancestor/descendant** -> `UnsafePath`.
    - **filesystem root**, **home**, **source snapshot**, unsafe ancestors/descendants -> `UnsafePath`.
    - **no blind `rmtree(target)`**; restore to temp + atomic rename + **backup + rollback**.
    - invalid input -> snapshot and `target` unchanged.
    """
    snap_dir = _canonical(snapshot.dest if isinstance(snapshot, WorkspaceSnapshot) else snapshot)
    target = _canonical(target)
    if not os.path.isdir(snap_dir):
        raise UnsafePath(f"snapshot dir not found: {snap_dir}")
    _scan_tree(snap_dir)                           # reject symlinks in snapshot BEFORE touching target
    _validate_restore_target(target, snap_dir)
    _atomic_replace_dir(snap_dir, target)
    return tree_sha256(target)


def _validate_restore_target(target: str, snap_dir: str) -> None:
    fs_root = os.path.normpath(os.path.abspath(os.sep))
    if target == fs_root or os.path.dirname(target) == target:
        raise UnsafePath(f"restore target is filesystem root: {target}")
    if target == _home():
        raise UnsafePath(f"restore target is home: {target}")
    if target == snap_dir:
        raise UnsafePath(f"restore target == snapshot dir: {target}")
    # target inside snapshot, or target == snapshot parent, or any ancestor/descendant overlap
    if _is_relative_to(target, snap_dir):
        raise UnsafePath(f"restore target inside snapshot: {target} in {snap_dir}")
    if target == os.path.dirname(snap_dir):
        raise UnsafePath(f"restore target == snapshot parent: {target}")
    if _overlaps(target, snap_dir):
        raise UnsafePath(f"restore target overlaps snapshot: {target} <-> {snap_dir}")


def _atomic_replace_dir(src: str, dst: str) -> None:
    """Copy `src` to temp, atomic rename into `dst`, backup existing `dst`, rollback on failure. No blind rmtree."""
    parent = os.path.dirname(dst) or os.sep
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".restore-tmp-", dir=parent)
    payload = os.path.join(tmp, "payload")
    backup = None
    try:
        _safe_copy_tree(src, payload)            # payload tmp; _safe_copy_tree cleans payload on copy failure
        if os.path.lexists(dst):
            backup = tempfile.mkdtemp(prefix=".restore-bak-", dir=parent)
            os.rmdir(backup)                      # need non-existent path for rename
            os.rename(dst, backup)                # move existing aside, don't delete
        os.rename(payload, dst)                   # atomic within same filesystem
    except Exception:
        # payload-to-target rename failure etc.: original target intact + rollback; re-raise
        if backup is not None and not os.path.lexists(dst) and os.path.lexists(backup):
            try:
                os.rename(backup, dst)           # rollback
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)   # always clean temp payload/tmp; no symlink follow
    if backup is not None and os.path.lexists(backup):
        shutil.rmtree(backup, ignore_errors=True)  # remove moved-aside old target after success
