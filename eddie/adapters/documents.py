"""Document adapters: PDF, DOCX, TXT, Markdown, HTML, RTF, OLE, fallback.

All extracted text is stored truncated; it is untrusted content and is
recorded for classification only. No active content is ever executed.
"""
from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from . import Adapter, AdapterError, FileContext
from ..util import decode_bytes

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CP_NS = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}"
DC_NS = "http://purl.org/dc/elements/1.1/"


class PdfAdapter(Adapter):
    id = "pdf"
    types = frozenset({"pdf"})
    capability = "meta"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        head = ctx.head(min(ctx.size, 256 * 1024))
        tail = b""
        if ctx.size > 512 * 1024:
            with ctx.open_ro() as f:
                f.seek(max(0, ctx.size - 256 * 1024))
                tail = f.read()
        window = head + tail
        version = ""
        m = re.match(rb"%PDF-(\d\.\d)", head)
        if m:
            version = m.group(1).decode()
        encrypted = b"/Encrypt" in window
        pages: int | None = None
        counts = [int(c) for c in re.findall(rb"/Count\s+(\d{1,7})", window)]
        if counts:
            pages = max(counts)  # best-effort page count from page tree
        info: dict[str, str] = {}
        for key in (b"Title", b"Author", b"Subject", b"Creator", b"Producer"):
            m = re.search(key + rb"\s*\(((?:[^()\\]|\\.){0,200})\)", window)
            if m:
                info[key.decode()] = m.group(1).decode("latin-1", "replace")[:200]
        if not tail and b"%%EOF" not in head and ctx.size < 1024:
            issues.append("missing_eof_marker (possibly truncated)")
        if not pages and b"/Pages" not in window:
            issues.append("page_tree_not_found_in_head_tail")
        return {"pdf_version": version or None,
                "pages_estimate": pages,
                "encrypted": encrypted,
                "info": info,
                "text_extracted": False,
                "note": "text extraction requires optional pypdf adapter "
                        "(not installed); metadata-only in v0.1",
                "issues": issues, "entity_hints": []}


class DocxAdapter(Adapter):
    id = "docx"
    types = frozenset({"docx", "docm"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        try:
            zf = zipfile.ZipFile(ctx.path)
        except zipfile.BadZipFile:
            raise AdapterError("docx container is not a valid zip")
        props: dict[str, str] = {}
        text_parts: list[str] = []
        chars = 0
        paragraphs = 0
        try:
            with zf:
                if zf.testzip() is not None:
                    raise AdapterError("corrupt docx (zip CRC error)")
                try:
                    core = zf.read("docProps/core.xml")
                    root = ET.fromstring(core)
                    for tag, key in ((f"{{{CP_NS}}}title", "title"),
                                     (f"{{{CP_NS}}}lastModifiedBy", "last_modified_by"),
                                     (f"{{{CP_NS}}}revision", "revision")):
                        el = root.find(tag)
                        if el is not None and el.text:
                            props[key] = el.text[:200]
                    for tag, key in ((f"{{{DC_NS}}}creator", "author"),
                                     (f"{{{DC_NS}}}subject", "subject")):
                        el = root.find(tag)
                        if el is not None and el.text:
                            props[key] = el.text[:200]
                    for tag, key in (("dcterms:created", "created"),
                                     ("dcterms:modified", "modified")):
                        for el in root.iter():
                            if el.tag.endswith(tag) and el.text:
                                props[key] = el.text[:40]
                                break
                except KeyError:
                    issues.append("no_core_properties")
                with zf.open("word/document.xml") as f:
                    for ev, el in ET.iterparse(f, events=("end",)):
                        if el.tag == f"{W_NS}p":
                            paragraphs += 1
                            el.clear()
                        elif el.tag == f"{W_NS}t" and el.text:
                            if chars < ctx.opt.doc_text_cap:
                                t = el.text
                                text_parts.append(t)
                                chars += len(t)
                            el.text = None
        except (ET.ParseError, zipfile.BadZipFile, KeyError) as e:
            raise AdapterError(f"cannot parse docx: {str(e)[:150]}")
        text = "".join(text_parts)
        if ctx.detected_type == "docm":
            issues.append("macro_enabled_document (VBA may be present; "
                          "never executed)")
        return {"properties": props,
                "paragraph_count": paragraphs,
                "chars_extracted": chars,
                "text_truncated": chars >= ctx.opt.doc_text_cap,
                "text_excerpt": text[:500].replace("\x00", ""),
                "entity_hints": [], "issues": issues}


class _TextStatsMixin:
    def _stats(self, ctx: FileContext, cap: int) -> dict:
        buf = bytearray()
        lines = 0
        for chunk in ctx.iter_bytes(cap):
            lines += chunk.count(b"\n")
            buf += chunk
            if len(buf) >= cap:
                break
        text, enc = decode_bytes(bytes(buf))
        words = len(text.split())
        return {"encoding": enc, "chars_read": len(text),
                "lines_in_window": lines, "words_in_window": words,
                "window_bytes": len(buf),
                "window_truncated": ctx.size > len(buf)}


class TextAdapter(_TextStatsMixin, Adapter):
    id = "text"
    types = frozenset({"text", "ini"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        st = self._stats(ctx, min(ctx.opt.sample_bytes, max(ctx.size, 1)))
        st["excerpt"] = ctx.text_head(400)[0]
        st["entity_hints"] = []
        st["issues"] = []
        if st["chars_read"] and "\x00" in ctx.text_head(2000)[0]:
            st["issues"].append("null_bytes_in_text (binary contamination?)")
        return st


class MarkdownAdapter(_TextStatsMixin, Adapter):
    id = "markdown"
    types = frozenset({"markdown"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        st = self._stats(ctx, min(ctx.opt.sample_bytes, max(ctx.size, 1)))
        text, _ = ctx.text_head(min(ctx.opt.sample_bytes, max(ctx.size, 1)))
        heads = [l.strip()[:120] for l in text.splitlines()
                 if re.match(r"^#{1,4}\s+\S", l)][:50]
        st["headings"] = heads
        st["excerpt"] = text[:400]
        st["entity_hints"] = []
        st["issues"] = []
        return st


class _SafeHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.h1s: list[str] = []
        self.active = {"script": 0, "iframe": 0, "object": 0, "embed": 0,
                       "form": 0}
        self.in_title = False
        self.tags = 0

    def handle_starttag(self, tag, attrs):
        self.tags += 1
        if tag == "title":
            self.in_title = True
        if tag in self.active:
            self.active[tag] += 1
        if tag == "h1" and len(self.h1s) < 20:
            self.h1s.append("")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title = ((self.title or "") + data)[:200]
        if self.h1s and len(self.h1s[-1]) < 200:
            self.h1s[-1] += data[:200]


class HtmlAdapter(Adapter):
    id = "html"
    types = frozenset({"html", "svg"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        raw = ctx.head(min(ctx.size, 512 * 1024))
        text, enc = decode_bytes(raw)
        p = _SafeHTMLParser()
        issues: list[str] = []
        try:
            p.feed(text)
            p.close()
        except Exception as e:  # noqa: BLE001 - malformed html is common
            issues.append(f"html_parse_stopped: {str(e)[:100]}")
        active = {k: v for k, v in p.active.items() if v}
        if active:
            issues.append(f"active_content_present: {active} "
                          "(parsed inertly; never rendered/executed)")
        if ctx.detected_type == "svg":
            issues.append("svg_may_embed_scripts")
        return {"title": (p.title or "").strip() or None,
                "h1": [h.strip() for h in p.h1s if h.strip()],
                "tags_parsed": p.tags,
                "active_content": active,
                "encoding": enc,
                "window_truncated": ctx.size > len(raw),
                "entity_hints": [], "issues": issues}


class RtfAdapter(Adapter):
    id = "rtf"
    types = frozenset({"rtf"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        raw = ctx.head(min(ctx.size, 256 * 1024))
        text, enc = decode_bytes(raw)
        title = None
        m = re.search(r"\{\\title\{([^}]*)\}", text)
        if m:
            title = m.group(1)[:200]
        gen = re.search(r"\{\\\*\\generator ([^;}]+)", text)
        has_embed = "\\object" in text or "\\shppict" in text
        plain = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", text)
        return {"title": title,
                "generator": gen.group(1)[:100] if gen else None,
                "embedded_objects": bool(has_embed),
                "approx_words": len(plain.split()),
                "window_truncated": ctx.size > len(raw),
                "encoding": enc,
                "entity_hints": [], "issues": []}


class OleMetaAdapter(Adapter):
    id = "ole_meta"
    types = frozenset({"ole", "doc", "xls", "ppt", "msg"})
    capability = "meta"

    def inspect(self, ctx: FileContext) -> dict:
        raw = ctx.head(4096)
        issues = ["ole_compound_container: full parsing requires optional "
                  "libraries (planned)"]
        if ctx.detected_type == "msg":
            issues.append("suspected_outlook_message (use .eml/.mbox for "
                          "full support)")
        if ctx.detected_type in ("doc", "xls", "ppt"):
            issues.append("legacy_office_binary: metadata-only in v0.1; "
                          "macros may exist and are never executed")
        return {"ole_detected": raw[:8].hex(), "issues": issues,
                "entity_hints": []}


class UnsupportedMetaAdapter(Adapter):
    id = "unsupported_meta"
    types = frozenset({"dwg", "dxf", "step", "binary", "backup", "epub",
                       "riff", "font", "ttf", "uuencode", "lz4", "ogg"})
    capability = "meta"

    def inspect(self, ctx: FileContext) -> dict:
        return {"note": f"no content adapter for type '{ctx.detected_type}'; "
                        "metadata recorded only",
                "planned_support": True,
                "entity_hints": [], "issues": ["unsupported_format"]}
