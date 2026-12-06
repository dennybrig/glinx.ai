"""Small shared helpers: encoding-tolerant reading, masking, formatting."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


def decode_bytes(data: bytes) -> tuple[str, str]:
    """Decode bytes with fallback chain. Returns (text, encoding_used)."""
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(replace)"


def head_bytes(path: Path, n: int) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


def sha256_stream(path: Path, mode: str = "full", chunk: int = 1024 * 1024,
                  limit: int = 2 * 1024**3,
                  headtail: int = 1024 * 1024) -> tuple[str | None, str]:
    """Hash a file. Returns (hexdigest_or_None, effective_mode).

    full     - whole file
    headtail - first+last `headtail` bytes and size (streaming, bounded)
    none     - no hashing
    Large files in 'full' mode degrade to headtail past `limit` bytes.
    """
    if mode == "none":
        return None, "none"
    h = hashlib.sha256()
    try:
        size = os.path.getsize(path)
    except OSError:
        return None, "error"
    if mode == "headtail" or (mode == "full" and size > limit):
        eff = "headtail" if mode == "headtail" else "headtail(degraded)"
        try:
            with open(path, "rb") as f:
                h.update(f.read(headtail))
                if size > 2 * headtail:
                    f.seek(size - headtail)
                    h.update(f.read(headtail))
            h.update(str(size).encode())
        except OSError:
            return None, "error"
        return h.hexdigest(), eff
    read = 0
    try:
        with open(path, "rb") as f:
            while True:
                buf = f.read(chunk)
                if not buf:
                    break
                h.update(buf)
                read += len(buf)
                if read > limit:  # file grew mid-scan
                    h.update(str(size).encode())
                    return h.hexdigest(), "headtail(grew)"
    except OSError:
        return None, "error"
    return h.hexdigest(), "full"


def mask(value: str, keep: int = 2) -> str:
    """Mask a sensitive-ish value for safe storage in reports/logs."""
    v = value.strip()
    if len(v) <= keep:
        return "*" * len(v)
    return v[:keep] + "*" * min(len(v) - keep, 8)


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} EB"


_IDENT_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{2,}")


def normalize_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
