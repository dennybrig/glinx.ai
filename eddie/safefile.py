"""Centralized, hardened source-file access (EDD-016).

Every read of a *discovered* source file goes through SafeRoot so that
all of the following are enforced at the syscall level, at open time —
not by a path check performed earlier and raced against:

  * path traversal outside the authorized root is impossible: components
    are opened relative to a directory descriptor (openat semantics),
    '..' and absolute paths are rejected;
  * symlinks are never followed, for the file itself OR for any parent
    directory (O_NOFOLLOW at every step);
  * the opened descriptor is validated: it must be a regular file
    (devices, FIFOs and sockets are rejected) — via fstat on the fd we
    actually hold, not a separate stat() on a path;
  * when a discovery record exists, (dev, ino, size, mtime_ns) captured
    at discovery time are compared against the opened descriptor: a file
    replaced between discovery and inspection is refused as changed;
  * reads are bounded by max_bytes at the caller.

Residual risk (documented, defense-in-depth): between our validated
open() and a library that re-opens by path (legacy adapters), a
determined local attacker on the source host can still race the
filesystem. EDDiE is designed to run against read-only-mounted sources
inside the OS boundary of SECURITY.md; these checks harden the
application layer but are NOT a substitute for OS isolation.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path


class SafeAccessError(Exception):
    """Base: refused to open a source file."""
    kind = "safe_access_error"


class PathEscapeError(SafeAccessError):
    kind = "path_escape"


class SymlinkError(SafeAccessError):
    kind = "symlink_escape"


class SpecialFileError(SafeAccessError):
    kind = "special_file"


class SourceChangedError(SafeAccessError):
    kind = "source_changed"


_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def relpath_under(root: str | Path, target: str | Path) -> str:
    """Normalize *target* to a root-relative path or refuse it."""
    root = Path(root).resolve()
    t = Path(target)
    if not t.is_absolute():
        t = root / t
    # normpath WITHOUT touching the filesystem (no resolve(): resolve()
    # follows symlinks; containment must be decided lexically first).
    import posixpath
    tp = posixpath.normpath(str(t))
    rp = posixpath.normpath(str(root))
    if tp == rp:
        raise PathEscapeError("cannot scan the source root itself as a file")
    if not tp.startswith(rp + os.sep):
        raise PathEscapeError(f"path escapes source root: {target}")
    rel = tp[len(rp) + 1:]
    parts = rel.split(os.sep)
    if any(p in ("", ".", "..") for p in parts):
        raise PathEscapeError(f"path traversal rejected: {target}")
    return rel


class SafeRoot:
    """Descriptor-relative, no-follow view of an authorized source root."""

    def __init__(self, root: str | Path):
        self.root = str(Path(root).resolve())
        if not os.path.isdir(self.root):
            raise PathEscapeError(f"source root is not a directory: {root}")

    # ------------------------------------------------------------------ open
    def open(self, rel_or_abs: str | Path, *,
             expected: dict | None = None,
             max_bytes: int | None = None):
        """Open a discovered file safely. Returns (fileobj, os.stat_result).

        expected: {'dev','ino','size','mtime_ns'} from the discovery
        record; mismatch -> SourceChangedError (never silently scanned).
        """
        rel = relpath_under(self.root, rel_or_abs)
        parts = rel.split("/")
        fd = os.open(self.root,
                     os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            for part in parts[:-1]:
                try:
                    nfd = os.open(part,
                                  os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW |
                                  _O_CLOEXEC, dir_fd=fd)
                except OSError as e:
                    if e.errno == getattr(os, "ELOOP", 40):
                        raise SymlinkError(
                            f"refused symlinked directory in path: "
                            f"{rel}") from None
                    if e.errno == getattr(os, "ENOTDIR", 20):
                        # kernel reports ENOTDIR (not ELOOP) for a
                        # symlink component when O_DIRECTORY is set; a
                        # regular file in the middle also means escape
                        # is not allowed
                        raise PathEscapeError(
                            f"non-directory component in path: {rel}"
                        ) from None
                    raise
                os.close(fd)
                fd = nfd
            try:
                # O_NONBLOCK: opening a FIFO O_RDONLY would otherwise
                # BLOCK until a writer appears (denial of service). For
                # regular files the flag is ignored; FIFOs/FDOs are
                # rejected below via the S_ISREG check.
                ffd = os.open(parts[-1],
                              os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC |
                              getattr(os, "O_NONBLOCK", 0),
                              dir_fd=fd)
            except OSError as e:
                # ELOOP: final component is a symlink -> refuse (never
                # follow into or out of the tree).
                if e.errno in (getattr(os, "ELOOP", 40),):
                    raise SymlinkError(
                        f"refused symlink in path: {rel}") from None
                raise
            st = os.fstat(ffd)
            if not stat.S_ISREG(st.st_mode):
                os.close(ffd)
                raise SpecialFileError(
                    f"refused non-regular file: {rel} "
                    f"(mode {oct(st.st_mode)})")
            if expected is not None:
                self._check_identity(st, expected, rel)
            f = os.fdopen(ffd, "rb", closefd=True)
        finally:
            os.close(fd)
        if max_bytes is not None and st.st_size > max_bytes:
            f.close()
            raise SafeAccessError(
                f"file larger than read bound ({st.st_size} > "
                f"{max_bytes}): {rel}")
        return f, st

    @staticmethod
    def _check_identity(st, expected: dict, rel: str) -> None:
        dev_e, ino_e = expected.get("dev"), expected.get("ino")
        if dev_e is not None and ino_e is not None:
            if (st.st_dev, st.st_ino) != (dev_e, ino_e):
                raise SourceChangedError(
                    f"file identity changed since discovery "
                    f"(replaced or swapped inode): {rel}")
        mtime_e = expected.get("mtime_ns")
        size_e = expected.get("size")
        if mtime_e is not None and st.st_mtime_ns != int(mtime_e):
            raise SourceChangedError(
                f"file modified since discovery (mtime): {rel}")
        if size_e is not None and st.st_size != int(size_e):
            raise SourceChangedError(
                f"file size changed since discovery: {rel}")

    # ------------------------------------------------------------ validation
    def validate_row(self, row) -> dict | None:
        """Build the expected-identity dict from a files-table row."""
        def g(k):
            try:
                v = row[k] if not isinstance(row, dict) else row.get(k)
            except (KeyError, IndexError):
                v = None
            return v
        exp: dict = {}
        for k in ("dev", "ino", "size", "mtime_ns"):
            v = g(k)
            if v is not None:
                exp[k] = int(v)
        return exp or None
