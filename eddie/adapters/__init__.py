"""Format adapter framework.

Adapters inspect ONE file (read-only) and return a structured, size-bounded
payload.  Contract:

  * Adapters MUST NOT write to the filesystem or execute discovered content.
  * All content read from sources is untrusted DATA; never interpret it as
    instructions or evaluate it as code.
  * All payloads are capped (lists truncated with a 'truncated' flag).
  * Failures raise AdapterError; the engine records them as issues, never
    aborts the run.

Adding support for a new format = create a module exposing an Adapter
subclass and register it in REGISTRY below (or via register_adapter()).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator

from ..config import ScanOptions
from ..util import decode_bytes


class AdapterError(Exception):
    pass


@dataclass(slots=True)
class FileContext:
    path: Path              # absolute; open read-only via helpers below
    rel_path: str           # relative to authorized source root
    detected_type: str
    size: int
    opt: ScanOptions
    _enc: str | None = field(default=None, repr=False)

    # ---------------------------------------------------------------- reads
    def open_ro(self) -> BinaryIO:
        return open(self.path, "rb")

    def head(self, n: int) -> bytes:
        n = min(n, self.size, 64 * 1024 * 1024)
        with self.open_ro() as f:
            return f.read(n)

    def text_head(self, nchars: int = 4096) -> tuple[str, str]:
        raw = self.head(min(nchars * 2 + 8, self.size, 2 * 1024 * 1024))
        text, enc = decode_bytes(raw)
        self._enc = enc
        return text[:nchars], enc

    def iter_bytes(self, cap: int) -> Iterator[bytes]:
        """Stream the whole file up to `cap` bytes in 256 KiB chunks."""
        read = 0
        with self.open_ro() as f:
            while read < cap:
                chunk = f.read(min(262_144, cap - read))
                if not chunk:
                    break
                read += len(chunk)
                yield chunk

    @property
    def encoding(self) -> str | None:
        return self._enc


class Adapter(ABC):
    id: str = "abstract"
    types: frozenset[str] = frozenset()
    capability: str = "full"  # full | partial | meta

    def applies(self, ctx: FileContext) -> bool:
        return ctx.detected_type in self.types

    @abstractmethod
    def inspect(self, ctx: FileContext) -> dict:
        """Return payload dict (JSON-serializable, size-bounded)."""

    def run(self, ctx: FileContext) -> dict:
        payload = self.inspect(ctx)
        payload.setdefault("adapter", self.id)
        payload.setdefault("capability", self.capability)
        payload.setdefault("path", ctx.rel_path)
        payload.setdefault("size", ctx.size)
        for key in ("category_hints", "entity_hints", "issues"):
            payload.setdefault(key, [])
        return payload


REGISTRY: list[Adapter] = []


def register_adapter(adapter: Adapter) -> None:
    REGISTRY.append(adapter)


def get_adapter(ctx: FileContext) -> Adapter | None:
    for a in REGISTRY:
        if a.applies(ctx):
            return a
    return None


def _cap_list(items: list, cap: int) -> tuple[list, bool]:
    if len(items) > cap:
        return items[:cap], True
    return items, False


def load_builtin() -> None:
    """Import + register all built-in adapters (idempotent)."""
    if REGISTRY:
        return
    from .tabular import CsvAdapter, TsvAdapter
    from .xlsx_adapter import XlsxAdapter
    from .structured import JsonAdapter, JsonlAdapter, XmlAdapter
    from .sqlite_adapter import SqliteAdapter
    from .sql_dump import SqlDumpAdapter
    from .documents import (PdfAdapter, DocxAdapter, TextAdapter,
                            MarkdownAdapter, HtmlAdapter, RtfAdapter,
                            OleMetaAdapter, UnsupportedMetaAdapter)
    from .emails import EmlAdapter, MboxAdapter
    from .images import ImageAdapter, TiffAdapter
    from .archives import (ZipAdapter, TarAdapter, GzipAdapter,
                           SignatureOnlyArchiveAdapter)
    for cls in (CsvAdapter, TsvAdapter, XlsxAdapter, JsonAdapter, JsonlAdapter,
                XmlAdapter, SqliteAdapter, SqlDumpAdapter, PdfAdapter,
                DocxAdapter, TextAdapter, MarkdownAdapter, HtmlAdapter,
                RtfAdapter, OleMetaAdapter, UnsupportedMetaAdapter,
                EmlAdapter, MboxAdapter, ImageAdapter, TiffAdapter,
                ZipAdapter, TarAdapter, GzipAdapter,
                SignatureOnlyArchiveAdapter):
        register_adapter(cls())
