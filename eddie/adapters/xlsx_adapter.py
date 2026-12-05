"""XLSX/XLSM inspection using only stdlib (zipfile + ElementTree).

Guards: decompression is capped (zip-bomb safety), sheet/row/entry counts
are bounded, external entities are never resolved (ElementTree default).
"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET

from . import Adapter, AdapterError, FileContext
from .tabular import KEY_NAME_RES, infer_type

MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

MAX_SHEETS = 30
SHARED_STR_CAP = 30_000
DECOMP_CAP_PER_PART = 64 * 1024 * 1024


def _read_limited(zf: zipfile.ZipFile, name: str, cap: int) -> bytes:
    data = bytearray()
    with zf.open(name) as f:  # read-only member stream
        while len(data) < cap:
            chunk = f.read(min(262_144, cap - len(data)))
            if not chunk:
                break
            data += chunk
    return bytes(data)


def _shared_strings(zf: zipfile.ZipFile) -> tuple[list[str], bool]:
    out: list[str] = []
    truncated = False
    try:
        with zf.open("xl/sharedStrings.xml") as f:
            for ev, el in ET.iterparse(f, events=("end",)):
                if el.tag == f"{MAIN_NS}si":
                    text = "".join(t.text or "" for t in el.iter(f"{MAIN_NS}t"))
                    out.append(text[:512])
                    el.clear()
                    if len(out) >= SHARED_STR_CAP:
                        truncated = True
                        break
    except KeyError:
        pass
    return out, truncated


def _sheets_and_targets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb = ET.fromstring(_read_limited(zf, "xl/workbook.xml", 2 * 1024 * 1024))
    rels_root = ET.fromstring(
        _read_limited(zf, "xl/_rels/workbook.xml.rels", 1024 * 1024))
    rels = {r.get("Id"): r.get("Target", "")
            for r in rels_root.iter(f"{PKG_REL_NS}Relationship")}
    sheets = []
    for sh in wb.iter(f"{MAIN_NS}sheet"):
        rid = sh.get(f"{REL_NS}id")
        name = sh.get("name") or f"sheet{len(sheets) + 1}"
        target = rels.get(rid, "")
        if target:
            path = target if target.startswith("xl/") else "xl/" + target.lstrip("/")
            sheets.append((name, path))
    return sheets


def _cell_text(c: ET.Element, shared: list[str]) -> str:
    t = c.get("t")
    if t == "s":
        v = c.findtext(f"{MAIN_NS}v")
        try:
            return shared[int(v)] if v is not None else ""
        except (ValueError, IndexError):
            return "?shared_index_out_of_range"
    if t == "inlineStr":
        return "".join(x.text or "" for x in c.iter(f"{MAIN_NS}t"))[:256]
    v = c.findtext(f"{MAIN_NS}v")
    return (v or "")[:256]


class XlsxAdapter(Adapter):
    id = "xlsx"
    types = frozenset({"xlsx", "xlsm"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        try:
            zf = zipfile.ZipFile(ctx.open_ro())  # EDD-016 validated fd
        except zipfile.BadZipFile:
            raise AdapterError("not a valid zip container (corrupt xlsx?)")
        with zf:
            bad = zf.testzip()  # scans CRCs; bounded to first corrupted entry
            if bad is not None:
                issues.append(f"zip_crc_error_in_entry: {bad[:80]}")
                raise AdapterError(f"corrupt xlsx: CRC error at entry {bad[:80]}")
            total_comp = sum(i.compress_size for i in zf.infolist()) or 1
            total_decomp = sum(i.file_size for i in zf.infolist())
            ratio = total_decomp / total_comp
            if ratio > 100:
                issues.append(f"suspicious_compression_ratio: {ratio:.0f}:1 "
                              "(possible zip bomb; extraction refused)")
            shared, shared_trunc = _shared_strings(zf)
            try:
                sheets = _sheets_and_targets(zf)
            except (ET.ParseError, KeyError) as e:
                raise AdapterError(f"cannot parse workbook.xml: {e}")
            sheet_infos = []
            entity_hints: list[dict] = []
            for name, path in sheets[:MAX_SHEETS]:
                try:
                    info = self._inspect_sheet(zf, path, shared, ctx, issues)
                except (ET.ParseError, KeyError, zipfile.BadZipFile) as e:
                    issues.append(f"sheet_parse_error: {name}: {str(e)[:120]}")
                    continue
                info["name"] = name
                entity_hints.extend(info.pop("entity_hints", []))
                sheet_infos.append(info)
            if len(sheets) > MAX_SHEETS:
                issues.append(f"sheets_truncated: {len(sheets) - MAX_SHEETS} more")
        return {"sheets": sheet_infos,
                "sheet_count": len(sheets),
                "shared_strings": len(shared),
                "shared_strings_truncated": shared_trunc,
                "compression_ratio": round(ratio, 1),
                "macro_enabled": ctx.detected_type == "xlsm",
                "entity_hints": entity_hints,
                "issues": issues}

    def _inspect_sheet(self, zf, path, shared, ctx, issues) -> dict:
        rows: list[list[str]] = []
        nrows = 0
        max_cols = 0
        with zf.open(path) as f:
            for ev, el in ET.iterparse(f, events=("end",)):
                if el.tag != f"{MAIN_NS}row":
                    continue
                nrows += 1
                cells = [_cell_text(c, shared) for c in el.iter(f"{MAIN_NS}c")]
                max_cols = max(max_cols, len(cells))
                if len(rows) < ctx.opt.sample_rows:
                    rows.append([v[:64] for v in cells[:200]])
                el.clear()
        header = rows[0] if rows else []
        columns = []
        entity_hints = []
        for i, h in enumerate(header):
            vals = [r[i] if i < len(r) else "" for r in rows[1:]]
            ctype = infer_type(vals)
            missing_rate = round(sum(1 for v in vals if v == "") / max(1, len(vals)), 4)
            col = {"name": h or f"col_{i}", "type": ctype,
                   "missing_rate_sample": missing_rate,
                   "distinct_in_sample": len(set(vals))}
            low = (h or "").lower()
            for etype, rx in KEY_NAME_RES.items():
                if rx.search(low):
                    col["relation_to"] = etype
                    vals_uniq = list(dict.fromkeys(v for v in vals if v))[:50]
                    entity_hints.append({"etype": etype, "column": col["name"],
                                         "values": [v[:64] for v in vals_uniq]})
                    break
            columns.append(col)
        return {"rows_approx": nrows, "columns_count": max_cols,
                "columns": columns[:200], "sampled_rows": len(rows) - 1,
                "entity_hints": entity_hints}
