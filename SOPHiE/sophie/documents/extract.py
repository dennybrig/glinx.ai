"""Document extraction (CD2-02): structure-aware passage extraction.

Supported synthetic formats: .txt, .md, .html/.htm, .eml, .json.
Binary office/PDF formats are NOT extracted here: EDDiE already owns
those adapters; the docs stage records them as a documented limitation
rather than duplicating extractors or adding dependencies (stdlib only).

Security stance: document content is UNTRUSTED DATA. Nothing here
interprets instructions found in text; HTML <script>/<style> are dropped;
no markup is ever re-emitted for execution. Extractors never touch the
filesystem beyond the file they were handed.
"""
from __future__ import annotations

import hashlib
import html as htmllib
import io
import json as jsonlib
import re
from dataclasses import dataclass, field
from email import message_from_binary_file, policy
from html.parser import HTMLParser

MAX_DOC_BYTES = 8_000_000
MAX_PASSAGES = 5_000

DOC_TYPES = {".txt": "txt", ".md": "md", ".markdown": "md",
             ".html": "html", ".htm": "html", ".eml": "eml",
             ".json": "json"}
UNSUPPORTED_HINTS = (".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".zip",
                     ".tar", ".gz", ".sqlite", ".db")


@dataclass
class Passage:
    ordinal: int
    kind: str                 # header|paragraph|email_header|email_body|json_node
    text: str
    section_path: str | None = None
    start_char: int | None = None
    end_char: int | None = None


@dataclass
class ExtractedDoc:
    doc_type: str
    title: str | None
    passages: list[Passage] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _decode(raw: bytes, lim: list[str]) -> str:
    for enc in ("utf-8", "utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    lim.append("content not valid UTF-8/cp1252; decoded latin-1 lossily")
    return raw.decode("latin-1", "replace")


def _paras(text: str, kind: str, section: str | None = None) -> list[Passage]:
    out = []
    for m in re.finditer(r"\S(?:.|\n)*?\S|(?<=\S)\S", text, re.S):
        chunk = m.group(0)
        # paragraph separator: one or more blank lines
        pass
    # split on blank lines, keep offsets
    pos = 0
    for block in re.split(r"\n\s*\n", text):
        start = text.find(block, pos)
        pos = start + len(block) if start >= 0 else pos
        stripped = block.strip()
        if stripped:
            out.append(Passage(0, kind, re.sub(r"[ \t]+", " ", stripped),
                               section, start if start >= 0 else None,
                               (start + len(block)) if start >= 0 else None))
    return out


def extract_txt(raw: bytes) -> ExtractedDoc:
    lim: list[str] = []
    text = _decode(raw, lim)
    ps = _paras(text, "paragraph")
    return ExtractedDoc("txt", None, ps, {}, lim)


def extract_md(raw: bytes) -> ExtractedDoc:
    lim: list[str] = []
    text = _decode(raw, lim)
    passages: list[Passage] = []
    section: list[str] = []
    title = None
    in_fence = False
    fence_open = None
    for m in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+?)\s*#*\s*$", text):
        pass  # headings handled in the line walk below
    # line walk (offsets matter for provenance)
    lines = text.split("\n")
    off = 0
    buf_start: int | None = None
    buf: list[str] = []
    for ln in lines:
        lstart, lend = off, off + len(ln) + 1
        off = lend
        stripped = ln.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            if not in_fence:
                in_fence, fence_open = True, stripped[:3]
            elif fence_open and stripped.startswith(fence_open):
                in_fence = False
        if not in_fence and re.match(r"#{1,6}[ \t]+", stripped):
            if buf:
                passages.append(Passage(0, "paragraph",
                                        re.sub(r"[ \t]+", " ", " ".join(buf)),
                                        " > ".join(section) or None,
                                        buf_start, lstart))
                buf, buf_start = [], None
            hashes, htext = stripped.split(" ", 1)
            lvl = len(hashes)
            section = section[: lvl - 1] + [htext]
            if lvl == 1 and title is None:
                title = htext
            passages.append(Passage(0, "header", htext,
                                    " > ".join(section), lstart, lend - 1))
            continue
        if stripped:
            if not buf:
                buf_start = lstart
            buf.append(stripped)
        elif buf:
            passages.append(Passage(0, "paragraph",
                                    re.sub(r"[ \t]+", " ", " ".join(buf)),
                                    " > ".join(section) or None,
                                    buf_start, lstart))
            buf, buf_start = [], None
    if buf:
        passages.append(Passage(0, "paragraph",
                                re.sub(r"[ \t]+", " ", " ".join(buf)),
                                " > ".join(section) or None, buf_start,
                                len(text)))
    return ExtractedDoc("md", title, passages, {}, lim)


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "li", "blockquote", "pre", "div", "tr", "h1", "h2", "h3",
             "h4", "h5", "h6"}
    SKIP = {"script", "style", "noscript", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks: list[tuple[str, str | None, str]] = []  # text, section, tag
        self.section: list[str] = []
        self._skip_depth = 0
        self._buf: list[str] = []
        self._in_block: str | None = None
        self.title: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in self.BLOCK:
            self._in_block = tag
            self._buf = []
        elif tag == "title" and self.title is None:
            self._buf = []
            self._in_block = "title"

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif self._in_block == tag:
            text = htmllib.unescape(" ".join(self._buf))
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                if tag == "title":
                    self.title = text
                else:
                    self.chunks.append((text, " > ".join(self.section) or None,
                                        tag))
                self._buf, self._in_block = [], None
            else:
                self._buf, self._in_block = [], None
            if tag.startswith("h") and tag != "title" and text:
                lvl = int(tag[1])
                self.section = self.section[: lvl - 1] + [text]

    def handle_data(self, data):
        if not self._skip_depth and self._in_block:
            self._buf.append(data)


def extract_html(raw: bytes) -> ExtractedDoc:
    lim: list[str] = []
    text = _decode(raw, lim)
    p = _TextExtractor()
    p.feed(text)
    passages = []
    for i, (t, sec, tag) in enumerate(p.chunks):
        kind = "header" if re.match(r"^h[1-6]$", tag) else "paragraph"
        passages.append(Passage(0, kind, t, sec))
    if not passages:
        lim.append("no text extracted from HTML structure")
    return ExtractedDoc("html", p.title, passages,
                        {"dropped_tags": "script,style,noscript"}, lim)


def extract_eml(raw: bytes) -> ExtractedDoc:
    lim: list[str] = []
    msg = message_from_binary_file(io.BytesIO(raw),
                                   policy=policy.default)
    hdr_lines = []
    meta = {}
    for h in ("From", "To", "Cc", "Date", "Subject", "Message-ID",
              "In-Reply-To", "References"):
        v = msg.get(h)
        if v:
            v = str(v).strip()
            hdr_lines.append(f"{h}: {v}")
            meta[h.lower().replace("-", "_")] = v
    body_text = None
    if msg.is_multipart():
        parts = [mp.get_content_type() for mp in msg.walk()
                 if not mp.is_multipart()]
        plain = [mp for mp in msg.walk()
                 if mp.get_content_type() == "text/plain"]
        if plain:
            body_text = plain[0].get_content()
        else:
            htmlp = [mp for mp in msg.walk()
                     if mp.get_content_type() == "text/html"]
            if htmlp:
                sub = extract_html(htmlp[0].get_content().encode())
                body_text = "\n\n".join(x.text for x in sub.passages)
            lim.append("multipart email without text/plain part; "
                       f"html-only parts {[c for c in parts if c][:3]}")
    else:
        try:
            body_text = msg.get_content()
        except Exception as e:  # malformed MIME
            body_text = raw.decode("utf-8", "replace")
            lim.append(f"MIME parse failed ({e}); raw body used")
    passages: list[Passage] = []
    if hdr_lines:
        passages.append(Passage(0, "email_header", "\n".join(hdr_lines),
                                "headers"))
    body_text = body_text or ""
    body_ps = _paras(body_text, "email_body", "body")
    if not body_ps and body_text.strip():
        body_ps = [Passage(0, "email_body", body_text.strip(), "body")]
    passages.extend(body_ps)
    if meta.get("content_type") == "text/html":
        pass
    return ExtractedDoc("eml", meta.get("subject"), passages,
                        {"message_id": meta.get("message_id"),
                         "in_reply_to": meta.get("in_reply_to"),
                         "references": meta.get("references")},
                        lim)


def extract_json(raw: bytes) -> ExtractedDoc:
    lim: list[str] = []
    text = _decode(raw, lim)
    try:
        data = jsonlib.loads(text)
    except jsonlib.JSONDecodeError as e:
        return ExtractedDoc("json", None, [], {},
                            [f"invalid JSON ({e}); no passages"])
    passages: list[Passage] = []

    def walk(node, path):
        if len(passages) >= MAX_PASSAGES:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        else:
            passages.append(Passage(0, "json_node", str(node), path or "$"))

    walk(data, "")
    title = None
    if isinstance(data, dict):
        for k in ("title", "subject", "name", "doc_title"):
            if isinstance(data.get(k), str):
                title = data[k]
                break
    return ExtractedDoc("json", title, passages, {}, lim)


EXTRACTORS = {
    "txt": extract_txt, "md": extract_md, "html": extract_html,
    "eml": extract_eml, "json": extract_json,
}


def extract(doc_type: str, raw: bytes) -> ExtractedDoc:
    if doc_type not in EXTRACTORS:
        raise ValueError(f"unsupported doc type {doc_type!r}")
    ed = EXTRACTORS[doc_type](raw)
    if len(ed.passages) > MAX_PASSAGES:
        ed.limitations.append(
            f"passages truncated to {MAX_PASSAGES}")
        ed.passages = ed.passages[:MAX_PASSAGES]
    for i, p in enumerate(ed.passages):
        p.ordinal = i
    return ed
