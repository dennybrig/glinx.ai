"""Read bounded, operator-registered export directories through EDDiE's SafeRoot."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from .safefile import SafeAccessError, SafeRoot

MAX_FILES = 32
MAX_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class ExportFile:
    name: str
    digest: str
    data: bytes


def discover(root: Path, directory: str):
    """The local export connector reads direct children of one authorized directory."""
    coverage = {"discovered_files": 0, "readable_files": 0, "bytes": 0}
    files = []
    rel = Path(directory)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise ValueError("invalid registered directory")
    path = root / rel
    if path.resolve() != root.resolve() / rel:
        return files, coverage, "inaccessible"
    try:
        safe = SafeRoot(root)
        with os.scandir(path) as entries:
            for entry in entries:
                coverage["discovered_files"] += 1
                if coverage["discovered_files"] > MAX_FILES:
                    return files, coverage, "partial"
                if not entry.is_file(follow_symlinks=False):
                    return files, coverage, "partial"
                st = entry.stat(follow_symlinks=False)
                expected = dict(dev=st.st_dev, ino=st.st_ino, size=st.st_size,
                                mtime_ns=st.st_mtime_ns)
                remaining = MAX_BYTES - coverage["bytes"]
                if st.st_size > remaining:
                    return files, coverage, "partial"
                stream, _ = safe.open(rel / entry.name, expected=expected, max_bytes=remaining)
                with stream:
                    data = stream.read(remaining + 1)
                    after = os.fstat(stream.fileno())
                if len(data) != st.st_size or after.st_mtime_ns != st.st_mtime_ns:
                    return files, coverage, "partial"
                files.append(ExportFile(entry.name, hashlib.sha256(data).hexdigest(), data))
                coverage["bytes"] += len(data)
                coverage["readable_files"] += 1
    except (OSError, SafeAccessError):
        return files, coverage, "inaccessible"
    return sorted(files, key=lambda item: item.name), coverage, "ready"
