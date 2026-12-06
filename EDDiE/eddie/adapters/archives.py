"""Archive adapters: LISTING ONLY. Never extract, never follow members.

ZIP / TAR / GZIP get structural inspection; 7Z / RAR are recorded as
signature-detected with planned support (no stdlib reader available).
"""
from __future__ import annotations

import gzip
import tarfile

from . import Adapter, AdapterError, FileContext


def _gzip_fname(path) -> str | None:
    """Parse the original filename from the gzip FNAME header field."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(64 * 1024)
        if len(hdr) < 10 or hdr[:2] != b"\x1f\x8b" or not (hdr[3] & 0x08):
            return None
        end = hdr.find(b"\x00", 10)
        if end == -1:
            return None
        return hdr[10:end].decode("latin-1", "replace")[:255] or None
    except OSError:
        return None


class ZipAdapter(Adapter):
    id = "zip"
    types = frozenset({"zip"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        import zipfile
        issues: list[str] = []
        try:
            zf = zipfile.ZipFile(ctx.open_ro())  # EDD-016 validated fd
        except zipfile.BadZipFile:
            raise AdapterError("corrupt zip container")
        with zf:
            infos = []
            for i, zi in enumerate(zf.infolist()):
                if i >= ctx.opt.zip_entry_cap:
                    issues.append(f"entries_truncated_at_{ctx.opt.zip_entry_cap}")
                    break
                infos.append(zi)
            total_decomp = sum(zi.file_size for zi in infos)
            total_comp = sum(zi.compress_size for zi in infos) or 1
            encrypted = [zi.filename for zi in infos if zi.flag_bits & 0x1]
            names = [zi.filename for zi in infos[:100]]
            # detect nested enterprise formats by entry-name patterns
            nested = sorted({n.rsplit(".", 1)[-1].lower()
                             for n in names if "." in n})[:30]
            ratio = total_decomp / total_comp
            if ratio > 100 and total_decomp > 10 * 1024 * 1024:
                issues.append(f"zip_bomb_heuristic: ratio {ratio:.0f}:1; "
                              "extraction refused regardless")
        return {"entry_count": len(infos),
                "entries_truncated": any('entries_truncated' in i for i in issues),
                "total_uncompressed_size": total_decomp,
                "compression_ratio": round(ratio, 1),
                "encrypted_entry_count": len(encrypted),
                "encrypted": bool(encrypted),
                "sample_entries": [n[:200] for n in names],
                "nested_extensions": nested,
                "extracted": False,
                "entity_hints": [], "issues": issues}


class TarAdapter(Adapter):
    id = "tar"
    types = frozenset({"tar"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        n_files = n_dirs = n_other = 0
        total_size = 0
        names: list[str] = []
        try:
            with tarfile.open(fileobj=ctx.open_ro(), mode="r:*") as tf:
                for i, m in enumerate(tf):
                    if i >= ctx.opt.zip_entry_cap:
                        issues.append(f"entries_truncated_at_{ctx.opt.zip_entry_cap}")
                        break
                    if m.isfile():
                        n_files += 1
                        total_size += m.size
                    elif m.isdir():
                        n_dirs += 1
                    else:
                        n_other += 1  # links/devices recorded, never followed
                    if len(names) < 100:
                        names.append(m.name[:200])
        except tarfile.ReadError:
            raise AdapterError("unreadable tar archive")
        except tarfile.TarError as e:
            issues.append(f"tar_error_midstream: {str(e)[:120]}")
        return {"file_count": n_files, "dir_count": n_dirs,
                "other_member_count": n_other,
                "total_uncompressed_size": total_size,
                "sample_entries": names, "extracted": False,
                "entity_hints": [], "issues": issues}


class GzipAdapter(Adapter):
    id = "gzip"
    types = frozenset({"gzip"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        inner_name = _gzip_fname(ctx.path)
        first_magic = b""
        decompressed = 0
        cap = min(ctx.opt.zip_decompress_cap, 32 * 1024 * 1024)
        try:
            with gzip.open(ctx.open_ro(), mode="rb") as f:
                read = 0
                while read < cap:
                    chunk = f.read(min(262_144, cap - read))
                    if not chunk:
                        break
                    if not first_magic:
                        first_magic = chunk[:16]
                    decompressed += len(chunk)
                    read += len(chunk)
        except (EOFError, gzip.BadGzipFile, OSError) as e:
            raise AdapterError(f"corrupt gzip stream: {str(e)[:120]}")
        from ..identify import identify
        from pathlib import Path
        inner_type = None
        if first_magic:
            inner_type, _, _ = identify(
                Path(inner_name or "inner.bin"), first_magic)
        if decompressed >= cap:
            issues.append("decompressed_size_truncated_at_cap")
        return {"inner_name": inner_name,
                "decompressed_bytes_read": decompressed,
                "inner_detected_type": inner_type,
                "extracted": False,
                "entity_hints": [], "issues": issues}


class SignatureOnlyArchiveAdapter(Adapter):
    id = "archive_signature_only"
    types = frozenset({"7z", "rar", "bzip2"})
    capability = "meta"

    def inspect(self, ctx: FileContext) -> dict:
        return {"note": f"'{ctx.detected_type}' detected by signature; "
                        "no stdlib reader - requires optional libarchive "
                        "(planned support)",
                "extracted": False,
                "entity_hints": [],
                "issues": ["unsupported_archive_format"]}
