"""Workspace snapshot / restore for forking (C2.4). No network; no original-WAL write.

- per-step snapshot: tree hash + copy (`shutil`); restore **N-1** for fork reproducibility.
- honest: proxy sees HTTP only; local shell/file tools invisible; `http-only` vs `full`;
  **no "zero duplicate side-effects" claim.** idempotency/resume or tool-event capture still needed.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import tempfile
import uuid
from dataclasses import dataclass


class UnsafePath(Exception):
    """Unsafe snapshot/restore path (overlap, root/home, existing, traversal). NOT a silent delete."""


class UnsupportedPlatform(UnsafePath):
    """Required POSIX descriptor-relative primitives are unavailable. Never runs unsafely."""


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
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_OPEN_DIR_FD = os.open in os.supports_dir_fd
# Python 3.11 omits os.lstat from supports_dir_fd even though lstat(dir_fd=...) works
# (it is os.stat with follow_symlinks=False), so accept os.stat's capability too.
_LSTAT_DIR_FD = os.lstat in os.supports_dir_fd or os.stat in os.supports_dir_fd
_RENAME_DIR_FD = os.rename in os.supports_dir_fd


def _require_dir_fd_caps() -> None:
    """Fail closed unless no-follow descriptor-relative directory traversal is available."""
    if not _O_NOFOLLOW or not _O_DIRECTORY:
        raise UnsupportedPlatform("platform lacks O_NOFOLLOW/O_DIRECTORY; refusing unsafe traversal")
    if not _OPEN_DIR_FD:
        raise UnsupportedPlatform("platform lacks dir_fd-safe open; refusing unsafe traversal")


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


def _safe_remove_created(path: str, expected: os.stat_result | None = None) -> None:
    """Remove a path created by this invocation; never follow symlinks; never raise.

    If `expected` is given, remove only when `lstat(path)` still identifies the same
    inode. A path swapped by another process is left untouched.
    """
    try:
        if expected is not None:
            try:
                if not os.path.samestat(os.lstat(path), expected):
                    return
            except OSError:
                return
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


def _open_dir_pinned(path: str) -> int:
    """Open directory `path` by walking from `/` with `dir_fd` + `O_NOFOLLOW|O_DIRECTORY` per component.

    Every component is resolved relative to an already-open fd, so a component replaced by a
    symlink after it was opened cannot redirect the walk. Returns the pinned directory fd.
    Callers must have checked the platform capabilities (`_read_regular`).
    """
    path = os.path.abspath(path)
    _require_dir_fd_caps()
    cur = os.open(os.sep, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
    try:
        rel = os.path.normpath(os.path.relpath(path, os.sep))
        parts = [] if rel in (".", "") else rel.split(os.sep)
        for comp in parts:
            if comp in ("", ".", ".."):
                raise UnsafePath(f"unsafe path component {comp!r} in {path}")
            try:
                nxt = os.open(
                    comp,
                    os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
                    dir_fd=cur,
                )
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(f"symlink/non-directory in path: {path}") from exc
                raise
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        try:
            os.close(cur)
        except OSError:
            pass
        raise


def _open_parent_dir_pinned(full: str) -> int:
    """Open `dirname(full)` with no symlink following on any component."""
    return _open_dir_pinned(os.path.dirname(os.path.abspath(full)) or os.sep)


def _read_regular(full: str) -> bytes:
    """Read a regular file `O_NOFOLLOW`; parent pinned by descriptor-relative traversal from `/`.

    Every directory component is opened with `dir_fd` + `O_NOFOLLOW|O_DIRECTORY`, so an
    intermediate directory swapped for a symlink cannot redirect the read. The file is then
    opened `O_NOFOLLOW` and verified with `fstat`; identity/metadata are re-checked around the
    read (double read + content compare). Rejects symlink / non-regular / directory replacement.
    Fails closed when the platform lacks the required primitives. Never reads a symlink target.
    """
    full = os.path.abspath(full)
    name = os.path.basename(full)
    # FAIL CLOSED: full descriptor-relative no-follow traversal requires these primitives.
    _require_dir_fd_caps()
    if not _LSTAT_DIR_FD:
        raise UnsupportedPlatform("platform lacks dir_fd-safe lstat; refusing unsafe traversal")
    dir_fd = _open_parent_dir_pinned(full)
    try:
        lst_before = os.lstat(name, dir_fd=dir_fd)
        if stat.S_ISLNK(lst_before.st_mode) or not stat.S_ISREG(lst_before.st_mode):
            raise UnsafePath(f"not a regular file / symlink: {full}")
        fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=dir_fd)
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


def _open_rel_dir(root_fd: int, rel: str) -> int:
    """Open directory `rel` under `root_fd`, rejecting symlinks at every component."""
    fd = os.dup(root_fd)
    try:
        for comp in [p for p in rel.split(os.sep) if p]:
            if comp in (".", ".."):
                raise UnsafePath(f"unsafe relative component {comp!r}")
            try:
                nxt = os.open(comp, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(f"symlink/non-directory in destination path: {rel}") from exc
                raise
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _ensure_rel_dir(root_fd: int, rel: str) -> None:
    """Create `rel` under `root_fd`; every component must be a real directory (no symlinks)."""
    rel = os.path.normpath(rel)
    if rel in (".", ""):
        return
    fd = os.dup(root_fd)
    try:
        for comp in rel.split(os.sep):
            if comp in ("", ".", ".."):
                raise UnsafePath(f"unsafe relative component {comp!r}")
            try:
                os.mkdir(comp, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                nxt = os.open(comp, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(f"symlink/non-directory in destination path: {rel}") from exc
                raise
            os.close(fd)
            fd = nxt
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _safe_copy_tree(src: str, dst: str) -> os.stat_result:
    """Copy tree with NO symlink following/creating; pinned destination; re-scan; preserve dirs/perms.

    Source reads use `_read_regular` (descriptor-relative from `/`). Destination directories and
    files are created relative to a pinned destination fd with `O_NOFOLLOW`/`O_EXCL`, so swapping
    a destination component for a symlink cannot redirect writes. On failure remove only the
    destination created by THIS invocation, and only if the path still identifies that inode.
    A pre-existing destination is never deleted; the original exception is re-raised.
    Returns the created destination's `stat_result` so callers can do identity-checked cleanup.
    """
    src = _canonical(src)
    dst = _canonical(dst)
    src_sha_before = tree_sha256(src)                      # TF-07: verify source unchanged across copy
    entries = _scan_tree(src)                              # validate source (no symlinks/unsupported)
    created_dest = False
    dst_fd: int | None = None
    parent_fd: int | None = None
    dst_stat: os.stat_result | None = None
    try:
        parent = os.path.dirname(dst) or os.sep
        os.makedirs(parent, exist_ok=True)
        parent_fd = _open_dir_pinned(parent)
        dst_name = os.path.basename(dst)
        if not dst_name:
            raise UnsafePath(f"invalid destination: {dst!r}")
        os.mkdir(dst_name, dir_fd=parent_fd)               # pre-existing dst -> FileExistsError; not touched
        created_dest = True
        dst_fd = os.open(dst_name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=parent_fd)
        dst_stat = os.fstat(dst_fd)
        # create directories first (incl. empty), pinned component by component
        dir_modes: list[tuple[str, int]] = []
        for rel, full, is_dir in sorted(entries, key=lambda t: (t[0].count(os.sep), t[0])):
            if is_dir:
                st_dir = os.stat(full, follow_symlinks=False)
                if not stat.S_ISDIR(st_dir.st_mode):
                    raise UnsafePath(f"source directory changed during copy: {full}")
                _ensure_rel_dir(dst_fd, rel)
                dir_modes.append((rel, stat.S_IMODE(st_dir.st_mode)))
        # copy regular files with O_NOFOLLOW; re-check not symlink
        for rel, full, is_dir in entries:
            if is_dir:
                continue
            if os.path.islink(full):                       # introduced after scan?
                raise UnsafePath(f"symlink introduced before copy: {full}")
            data = _read_regular(full)                     # O_NOFOLLOW + pinned traversal + fstat
            parent_rel, name = os.path.split(rel)
            pfd = _open_rel_dir(dst_fd, parent_rel)
            try:
                fd = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC,
                    0o600,
                    dir_fd=pfd,
                )
                try:
                    out = open(fd, "wb")
                except BaseException:
                    os.close(fd)
                    raise
                with out:
                    out.write(data)
                    out.flush()
                    try:                                  # metadata via fd, not target path
                        st_src = os.stat(full, follow_symlinks=False)
                        os.fchmod(out.fileno(), stat.S_IMODE(st_src.st_mode))
                        os.utime(out.fileno(), ns=(st_src.st_atime_ns, st_src.st_mtime_ns))
                    except OSError:
                        pass
            finally:
                os.close(pfd)
        # Apply directory modes AFTER all files exist (deepest first), so a read-only
        # source directory does not block writing its own children.
        for rel, mode in sorted(dir_modes, key=lambda t: t[0].count(os.sep), reverse=True):
            dfd = _open_rel_dir(dst_fd, rel)
            try:
                os.fchmod(dfd, mode)
            finally:
                os.close(dfd)
        # TF-07: detect concurrent source mutation / inconsistent copy.
        if tree_sha256(src) != src_sha_before:
            raise UnsafePath("source changed during copy")
        # re-scan output: no symlinks/unsupported introduced + copied tree hash matches source
        _scan_tree(dst)
        if tree_sha256(dst) != src_sha_before:
            raise UnsafePath("copied tree hash mismatch")
    except Exception:
        if created_dest:
            _safe_remove_created(dst, expected=dst_stat)   # only cleanup what we created
        raise
    finally:
        if dst_fd is not None:
            try:
                os.close(dst_fd)
            except OSError:
                pass
        if parent_fd is not None:
            try:
                os.close(parent_fd)
            except OSError:
                pass
    return dst_stat


def _tree_files(root: str) -> list[tuple[str, str]]:
    """Regular files (no symlinks) as (rel, full). Uses `_scan_tree`."""
    return [(rel, full) for (rel, full, is_dir) in _scan_tree(root) if not is_dir]


def tree_sha256(root: str) -> str:
    """Ordered tree hash over relpath + file bytes. **No symlinks (UnsafePath); never reads target.**"""
    h = hashlib.sha256()
    root = _canonical(root)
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
    dest_stat = _safe_copy_tree(src, dest)          # no symlink follow/create; O_NOFOLLOW; re-scan
    try:
        copied = tree_sha256(dest)
        if copied != sha:                          # verify copied snapshot hash == source hash
            raise UnsafePath(f"snapshot hash mismatch: {sha} != {copied}")
    except Exception:
        _safe_remove_created(dest, expected=dest_stat)  # remove only partial dest created by this invocation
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
    expected = tree_sha256(snap_dir)                # hash verified snapshot, not a post-rename path
    _atomic_replace_dir(snap_dir, target, expected_sha256=expected)
    return expected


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


def _lexists_at(dir_fd: int, name: str) -> bool:
    """`lexists(name)` relative to a pinned directory fd; unknown errors count as existing."""
    try:
        os.lstat(name, dir_fd=dir_fd)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _atomic_replace_dir(src: str, dst: str, *, expected_sha256: str | None = None) -> None:
    """Copy `src` to temp, atomic rename into `dst`, backup existing `dst`, rollback on failure.

    The final rename and rollback are descriptor-relative against a pinned parent directory
    (requires `os.rename` dir_fd support; fails closed otherwise). Temporary and backup
    directories are removed only when their path still identifies the inode we created.
    If `expected_sha256` is given, the copied payload is hashed before any rename and must
    match it (detects a snapshot changed between verification and copy). No blind rmtree.
    """
    src = _canonical(src)
    dst = _canonical(dst)
    parent = os.path.dirname(dst) or os.sep
    os.makedirs(parent, exist_ok=True)
    if not _RENAME_DIR_FD:
        raise UnsupportedPlatform("platform lacks dir_fd-safe rename; refusing unsafe restore")
    parent_fd = _open_dir_pinned(parent)
    tmp = tempfile.mkdtemp(prefix=".restore-tmp-", dir=parent)
    tmp_stat = os.lstat(tmp)
    payload = os.path.join(tmp, "payload")
    dst_name = os.path.basename(dst)
    backup_name: str | None = None
    backup_path: str | None = None
    backup_stat: os.stat_result | None = None
    target_moved = False
    tmp_fd: int | None = None
    try:
        _safe_copy_tree(src, payload)            # payload tmp; _safe_copy_tree cleans payload on copy failure
        if expected_sha256 is not None:
            copied_sha = tree_sha256(payload)
            if copied_sha != expected_sha256:    # snapshot changed between verification and copy
                raise UnsafePath(f"snapshot changed during restore: {expected_sha256} != {copied_sha}")
        tmp_fd = _open_dir_pinned(tmp)
        if _lexists_at(parent_fd, dst_name):
            backup_name = ".restore-bak-" + uuid.uuid4().hex
            backup_path = os.path.join(parent, backup_name)
            os.mkdir(backup_name, dir_fd=parent_fd)
            backup_stat = os.lstat(backup_name, dir_fd=parent_fd)
            try:
                os.rename(dst_name, backup_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            except BaseException:
                _safe_remove_created(backup_path, expected=backup_stat)
                backup_name = backup_path = None
                backup_stat = None
                raise
            target_moved = True                  # move existing aside, don't delete
        os.rename("payload", dst_name, src_dir_fd=tmp_fd, dst_dir_fd=parent_fd)  # atomic, pinned
    except Exception:
        # payload-to-target rename failure etc.: rollback against the pinned parent; re-raise
        if target_moved and backup_name is not None and not _lexists_at(parent_fd, dst_name):
            try:
                os.rename(backup_name, dst_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            except OSError:
                pass
        raise
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        try:
            os.close(parent_fd)
        except OSError:
            pass
        _safe_remove_created(tmp, expected=tmp_stat)   # always clean temp; identity-verified
    if backup_path is not None:
        _safe_remove_created(backup_path, expected=backup_stat)  # old target after success
