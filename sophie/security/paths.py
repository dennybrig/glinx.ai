"""Read-only source access with containment (GLINX pattern: SafeRoot).

Defense in depth on top of the OS boundary (which remains the real control;
see SECURITY.md). Opens are O_RDONLY | O_NOFOLLOW | O_NONBLOCK; a FIFO
opened blocking would hang before any check runs.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path


class SecurityError(Exception):
    """Refusal that must never disclose source contents."""


def safe_resolve(root: Path, rel_path: str) -> Path:
    """Resolve rel_path under root; refuse escapes and symlink traversal.

    Uses /proc/self/fd descriptor-walk when available so a symlink swapped
    mid-resolution cannot win: we resolve one component at a time with
    O_NOFOLLOW opens.
    """
    root = Path(root).resolve()
    if os.path.isabs(rel_path):
        raise SecurityError("absolute path not permitted")
    p = rel_path.replace("\\", "/")
    if p == "" or ".." in Path(p).parts:
        raise SecurityError("path traversal refused")
    if os.path.exists("/proc/self/fd"):
        # descriptor walk: component-wise open with O_NOFOLLOW
        try:
            rfd = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY)
        except OSError as e:
            raise SecurityError(f"root not accessible: {e.errno}") from e
        fd = rfd
        final_fd = rfd
        opened: list[int] = []
        try:
            parts = [x for x in p.split("/") if x not in ("", ".")]
            try:
                for i, part in enumerate(parts):
                    if part == "..":
                        raise SecurityError("path traversal refused")
                    last = i == len(parts) - 1
                    flags = os.O_RDONLY | os.O_NOFOLLOW
                    if not last:
                        flags |= os.O_DIRECTORY
                    else:
                        # never block on FIFOs during containment check
                        flags |= os.O_NONBLOCK
                    try:
                        fd = os.open(part, flags, dir_fd=fd)
                    except OSError as e:
                        if e.errno in (errno.ELOOP, errno.ENOTDIR):
                            raise SecurityError("symlink/traversal refused") from e
                        raise SecurityError(f"path not accessible: {e.errno}") from e
                    opened.append(fd)
                final_fd = fd
                return Path(f"/proc/self/fd/{fd}")
            finally:
                # keep only final fd; closing parents is safe on Linux (child fd holds ref)
                for ofd in opened[:-1]:
                    try:
                        os.close(ofd)
                    except OSError:
                        pass
        finally:
            if final_fd != rfd:
                os.close(rfd)
    # non-Linux fallback: lexical + realpath containment
    cand = (root / p).resolve()
    if not str(cand).startswith(str(root) + os.sep) and cand != root:
        raise SecurityError("path escapes root")
    return cand


def open_readonly(path: Path):
    """Open a verified path read-only, refusing FIFOs/devices via O_NONBLOCK.

    Accepts the /proc/self/fd/N handle returned by safe_resolve: that fd was
    already opened through the O_NOFOLLOW containment walk, so the magic
    symlink itself is trusted (procfd is private to this process); the
    regular-file requirement is enforced by fstat below either way.
    """
    sp = str(path)
    flags = os.O_RDONLY | os.O_NONBLOCK
    if not sp.startswith("/proc/self/fd/"):
        flags |= os.O_NOFOLLOW
    fd = os.open(sp, flags)
    st = os.fstat(fd)
    import stat as _s
    if not _s.S_ISREG(st.st_mode):
        os.close(fd)
        raise SecurityError("not a regular file")
    return os.fdopen(fd, "rb")
