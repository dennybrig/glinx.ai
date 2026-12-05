"""File type identification by content signature, with extension fallback.

Returns (type_id, declared_mime, method).  method is one of
signature | extension | heuristic.  Signature wins over extension.
"""
from __future__ import annotations

import re
from pathlib import Path

# (offset, magic bytes, type_id, mime)
_MAGIC: list[tuple[int, bytes, str, str]] = [
    (0, b"%PDF-", "pdf", "application/pdf"),
    (0, b"PK\x03\x04", "zip", "application/zip"),
    (0, b"\x1f\x8b", "gzip", "application/gzip"),
    (0, b"BZh", "bzip2", "application/x-bzip2"),
    (0, b"7z\xbc\xaf\x27\x1c", "7z", "application/x-7z-compressed"),
    (0, b"Rar!\x1a\x07", "rar", "application/vnd.rar"),
    (0, b"SQLite format 3\x00", "sqlite", "application/x-sqlite3"),
    (0, b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (0, b"\xff\xd8\xff", "jpeg", "image/jpeg"),
    (0, b"GIF87a", "gif", "image/gif"),
    (0, b"GIF89a", "gif", "image/gif"),
    (0, b"\x00\x01\x00\x00", "ttf", "font/ttf"),
    (0, b"RIFF", "riff", "application/octet-stream"),
    (0, b"%u", "uuencode", "text/plain"),
    (0, b"!BDN", "pst", "application/vnd.ms-outlook"),
    (0, b"PAR1", "parquet", "application/vnd.apache.parquet"),
    (0, b"OggS", "ogg", "audio/ogg"),
    (0, b"\x04\x22\x4d\x18", "lz4", "application/x-lz4"),
]

# OLE Compound File (doc/xls/pst/msg ambiguity resolved by extension)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_EXT_MAP: dict[str, tuple[str, str]] = {
    ".csv": ("csv", "text/csv"),
    ".tsv": ("tsv", "text/tab-separated-values"),
    ".txt": ("text", "text/plain"),
    ".md": ("markdown", "text/markdown"),
    ".rtf": ("rtf", "application/rtf"),
    ".html": ("html", "text/html"),
    ".htm": ("html", "text/html"),
    ".xhtml": ("html", "text/html"),
    ".xml": ("xml", "application/xml"),
    ".json": ("json", "application/json"),
    ".jsonl": ("jsonl", "application/x-ndjson"),
    ".sql": ("sql_dump", "application/sql"),
    ".db": ("sqlite", "application/x-sqlite3"),
    ".db3": ("sqlite", "application/x-sqlite3"),
    ".sqlite": ("sqlite", "application/x-sqlite3"),
    ".sqlite3": ("sqlite", "application/x-sqlite3"),
    ".xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".xlsm": ("xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12"),
    ".xls": ("xls", "application/vnd.ms-excel"),
    ".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".docm": ("docm", "application/vnd.ms-word.document.macroEnabled.12"),
    ".doc": ("doc", "application/msword"),
    ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".ppt": ("ppt", "application/vnd.ms-powerpoint"),
    ".pdf": ("pdf", "application/pdf"),
    ".eml": ("eml", "message/rfc822"),
    ".mbox": ("mbox", "application/mbox"),
    ".msg": ("msg", "application/vnd.ms-outlook"),
    ".pst": ("pst", "application/vnd.ms-outlook"),
    ".zip": ("zip", "application/zip"),
    ".tar": ("tar", "application/x-tar"),
    ".gz": ("gzip", "application/gzip"),
    ".tgz": ("tar", "application/x-tar"),
    ".7z": ("7z", "application/x-7z-compressed"),
    ".rar": ("rar", "application/vnd.rar"),
    ".bak": ("backup", "application/octet-stream"),
    ".dump": ("backup", "application/octet-stream"),
    ".png": ("png", "image/png"),
    ".jpg": ("jpeg", "image/jpeg"),
    ".jpeg": ("jpeg", "image/jpeg"),
    ".gif": ("gif", "image/gif"),
    ".tif": ("tiff", "image/tiff"),
    ".tiff": ("tiff", "image/tiff"),
    ".bmp": ("bmp", "image/bmp"),
    ".svg": ("svg", "image/svg+xml"),
    ".dwg": ("dwg", "application/acad"),
    ".dxf": ("dxf", "application/dxf"),
    ".step": ("step", "model/step"),
    ".stp": ("step", "model/step"),
    ".parquet": ("parquet", "application/vnd.apache.parquet"),
    ".log": ("text", "text/plain"),
    ".ini": ("ini", "text/plain"),
    ".cfg": ("text", "text/plain"),
    ".bak_7z": ("backup", "application/octet-stream"),
}

_OLE_EXT_FALLBACK = {
    ".doc": "doc", ".xls": "xls", ".ppt": "ppt", ".msg": "msg",
    ".msi": "ole", ".msp": "ole",
}

_ZIP_SUBTYPES = {
    "docx": "docx", "docm": "docm", "xlsx": "xlsx", "xlsm": "xlsm",
    "pptx": "pptx", "epub": "epub",
}

_HTML_HEAD_RE = re.compile(rb"^\s*(<(!DOCTYPE\s+)?html|<head|<body|<meta|<p[ >])", re.I)
_RTF_RE = re.compile(rb"^\s*\{\\rtf")
_EML_HEADS_RE = re.compile(
    rb"^(Return-Path|Received|Message-ID|X-[A-Za-z-]+|From|To|Date|Subject|MIME-Version):",
    re.I | re.M)


def _zip_subtype(path: Path) -> tuple[str, str]:
    """Distinguish OOXML/EPUB containers inside a zip signature."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as zf:  # read-only listing
            names = set(zf.namelist())
    except Exception:
        return "zip", "application/zip"
    if "[Content_Types].xml" in names:
        if any(n.startswith("word/") for n in names):
            return "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if any(n.startswith("xl/") for n in names):
            return "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if any(n.startswith("ppt/") for n in names):
            return "pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if "mimetype" in names:
        return "epub", "application/epub+zip"
    return "zip", "application/zip"


def _is_tar(head: bytes, path: Path) -> bool:
    if len(head) >= 262 and head[257:262] == b"ustar":
        return True
    # old GNU tar without magic at 257: check octal size fields of first header
    try:
        int(head[124:136].rstrip(b"\x00 "), 8)
        int(head[156:168].rstrip(b"\x00 "), 8)
        return head[257:263] in (b"ustar\x00", b"ustar ") or len(head) >= 512 and head[:100].rstrip(b"\x00 ").isascii()
    except (ValueError, TypeError):
        return False


def identify(path: Path, head: bytes) -> tuple[str, str, str]:
    """Identify a file from its head bytes + name. Never raises."""
    ext = path.suffix.lower()
    # signature checks
    if head.startswith(OLE_MAGIC):
        t = _OLE_EXT_FALLBACK.get(ext, "ole")
        mime = _EXT_MAP.get(ext, (None, "application/x-ole-storage"))[1]
        return t, mime, "signature"
    if _is_tar(head, path) and ext not in (".gz", ".tgz"):
        return "tar", "application/x-tar", "signature"
    for off, magic, t, mime in _MAGIC:
        if head[off:off + len(magic)] == magic:
            if t == "zip":
                # OOXML subtype only when extension agrees (cheap, no zip-open cost)
                sub = {".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                       ".docm": ("docm", "application/vnd.ms-word.document.macroEnabled.12"),
                       ".xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                       ".xlsm": ("xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12"),
                       ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation")}.get(ext)
                if sub:
                    return sub[0], sub[1], "signature"
                if ext in (".epub",):
                    return "epub", "application/epub+zip", "signature"
            return t, mime, "signature"
    if _RTF_RE.match(head):
        return "rtf", "application/rtf", "signature"
    if _HTML_HEAD_RE.match(head):
        return "html", "text/html", "signature"
    if ext in (".eml", ".mbox") or (head[:1] != b"{" and len(_EML_HEADS_RE.findall(head[:2048])) >= 3):
        if ext == ".mbox" or head.startswith(b"From "):
            return "mbox", "application/mbox", "signature" if ext == ".mbox" else "heuristic"
        if ext == ".eml":
            return "eml", "message/rfc822", "signature"
        if len(_EML_HEADS_RE.findall(head[:2048])) >= 5:
            return "eml", "message/rfc822", "heuristic"
    # extension fallback
    if ext in _EXT_MAP:
        return _EXT_MAP[ext][0], _EXT_MAP[ext][1], "extension"
    # content heuristics
    sample = head[:4096]
    if sample[:1] in (b"{", b"["):
        try:
            import json as _json
            _json.loads(sample.decode("utf-8", errors="strict").rstrip() or "null")
            return "json", "application/json", "heuristic"
        except Exception:
            pass
    if b"\x00" not in sample and sample.strip():
        try:
            txt = sample.decode("utf-8")
        except UnicodeDecodeError:
            try:
                txt = sample.decode("cp1252")
            except UnicodeDecodeError:
                return "binary", "application/octet-stream", "heuristic"
        if _EML_HEADS_RE.search(txt[:2048].encode(errors="ignore")) and len(_EML_HEADS_RE.findall(txt[:2048].encode(errors="ignore"))) >= 5:
            return "eml", "message/rfc822", "heuristic"
        return "text", "text/plain", "heuristic"
    return "binary", "application/octet-stream", "heuristic"
