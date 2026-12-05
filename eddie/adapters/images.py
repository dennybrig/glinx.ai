"""Image adapters: dimensions and basic structure via stdlib only.

Detects likely scans (TIFF/multi-page) and engineering-drawing hints.
No pixel decoding beyond headers; no external imaging library needed.
"""
from __future__ import annotations

import struct

from . import Adapter, AdapterError, FileContext
from ..util import decode_bytes


def _png(path, ctx) -> dict:
    head = ctx.head(33)
    if len(head) < 29:
        raise AdapterError("truncated png header")
    w, h, depth, ctype, _comp, _filt, interlace = struct.unpack(
        ">IIBBBBB", head[16:29])
    apng = b"acTL" in ctx.head(min(ctx.size, 65536))
    text_chunks = [name for name in (b"tEXt", b"iTXt")
                   if name in ctx.head(min(ctx.size, 262144))]
    return {"width": w, "height": h, "bit_depth": depth,
            "color_type": ctype, "interlaced": bool(interlace),
            "animated": apng, "has_text_chunks": bool(text_chunks)}


def _jpeg(ctx) -> dict:
    data = ctx.head(min(ctx.size, 4 * 1024 * 1024))
    i = 2
    w = h = None
    marker = None
    compressed = False
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xDA:  # start of scan; header section done
            compressed = True
            break
        seglen = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            break
        i += 2 + seglen
    exif = b"Exif\x00\x00" in data[:65536]
    thumb = b"Thumbnail" in data[:262144]
    return {"width": w, "height": h, "has_exif": exif,
            "progressive_or_arithmetic": (marker == 0xC2) if w else None,
            "scan_reached_without_sof": compressed and w is None}


def _tiff(ctx) -> dict:
    head = ctx.head(min(ctx.size, 256 * 1024))
    if len(head) < 8:
        raise AdapterError("truncated tiff header")
    endian = "<" if head[:2] == b"II" else ">"
    ifd_off = struct.unpack(endian + "I", head[4:8])[0]
    tags = {}

    def read_ifd(off, depth=0):
        if off == 0 or off + 2 > len(head) or depth > 10:
            return
        try:
            n = struct.unpack(endian + "H", head[off:off + 2])[0]
        except struct.error:
            return
        for i in range(n):
            p = off + 2 + i * 12
            if p + 12 > len(head):
                return
            tag, ftype, count = struct.unpack(endian + "HHI", head[p:p + 8])
            val = struct.unpack(endian + "I", head[p + 8:p + 12])[0]
            if ftype == 3:  # SHORT
                val = val & 0xFFFF
            if tag in (256, 257, 258, 259, 262, 277, 282, 283, 296):
                tags[tag] = val
            if tag == 259 and val == 1:
                pass
        nxt_off = off + 2 + n * 12
        if nxt_off + 4 <= len(head):
            nxt = struct.unpack(endian + "I", head[nxt_off:nxt_off + 4])[0]
            if nxt:
                tags["pages"] = tags.get("pages", 1) + 1
                read_ifd(nxt, depth + 1)

    read_ifd(ifd_off)
    return {"width": tags.get(256), "height": tags.get(257),
            "pages_estimate": tags.get("pages", 1),
            "resolution_unit": tags.get(296),
            "likely_scan": tags.get("pages", 1) >= 1}


def _gif(ctx) -> dict:
    head = ctx.head(10)
    w, h = struct.unpack("<HH", head[6:10])
    return {"width": w, "height": h}


def _bmp(ctx) -> dict:
    head = ctx.head(26)
    if len(head) < 26:
        raise AdapterError("truncated bmp header")
    w, h = struct.unpack("<ii", head[18:26])
    return {"width": w, "height": abs(h)}


class ImageAdapter(Adapter):
    id = "image"
    types = frozenset({"png", "jpeg", "gif", "bmp"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        t = ctx.detected_type
        info: dict = {"entity_hints": []}
        try:
            if t == "png":
                info.update(_png(None, ctx))
            elif t == "jpeg":
                info.update(_jpeg(ctx))
            elif t == "gif":
                info.update(_gif(ctx))
            elif t == "bmp":
                info.update(_bmp(ctx))
        except (struct.error, IndexError) as e:
            raise AdapterError(f"malformed image header: {e}")
        info.setdefault("issues", [])
        if info.get("scan_reached_without_sof"):
            info["issues"].append("jpeg_sof_not_found_in_first_4MB")
        return info


class TiffAdapter(ImageAdapter):
    id = "tiff"
    types = frozenset({"tiff"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        info = {"entity_hints": [], "issues": []}
        try:
            info.update(_tiff(ctx))
        except (struct.error, IndexError) as e:
            raise AdapterError(f"malformed tiff: {e}")
        if info.get("pages_estimate", 1) > 1:
            info["issues"].append("multipage_tiff (common for fax/scan archives)")
        return info
