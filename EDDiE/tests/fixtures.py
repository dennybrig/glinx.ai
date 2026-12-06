"""Shared test fixtures: build the synthetic corpus once per process."""
from __future__ import annotations

import atexit
import hashlib
import tempfile
from pathlib import Path

from scripts.generate_synthetic import generate

_TMP_DIRS: list[tempfile.TemporaryDirectory] = []


def corpus_dir() -> Path:
    for d in _TMP_DIRS:
        p = Path(d.name) / "corpus"
        if p.exists():
            return p
    tmp = tempfile.TemporaryDirectory(prefix="eddie-test-")
    _TMP_DIRS.append(tmp)
    atexit.register(tmp.cleanup)
    out = Path(tmp.name) / "corpus"
    generate(out, seed=1234)
    return out


def tree_fingerprint(root: Path) -> dict[str, str]:
    """sha256 of every file + symlink target, for tamper detection."""
    import os
    fp: dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                fp[rel] = "symlink:" + os.readlink(p)
            else:
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                fp[rel] = h.hexdigest()
    return fp
