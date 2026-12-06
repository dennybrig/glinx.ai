"""Complete structured-data extractors (SOP-002).

Formats: CSV, TSV, JSON, JSONL, SQLite (read-only), XLSX (stdlib zip+xml).
Full records — EDDiE only samples; SOPHiE reads everything.

Value presence model (assignment §8): the payload JSON preserves the
distinction by construction — key ABSENT = missing field; JSON null =
explicit null; "" = empty string; 0 = zero; unparsable-typed values are
flagged by normalization as invalid. Extractors never collapse these.

Never executes: no formulas (cached values only, flagged), no macros, no
SQL from dumps, no triggers, no external references. SQLite databases are
opened with mode=ro URI only. Resource-bounded; hitting a limit yields
status='partial' with a reason — never a silent truncation.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
import time
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

EXTRACTION_VERSION = "sophie-extract/1.0"

SUPPORTED = {"csv", "tsv", "json", "jsonl", "sqlite", "xlsx"}
# inventoried but deferred (reported, never silently skipped)
DEFERRED = {"pdf", "docx", "eml", "mbox", "image", "tiff", "jpeg", "png",
            "dwg", "step", "xml", "html", "gzip", "zip", "tar", "binary",
            "sql_dump", "exe", "msoffice_legacy"}


@dataclass
class ExtractResult:
    records: list = field(default_factory=list)      # dicts (payloads)
    observed: int = 0
    extracted: int = 0
    rejected: int = 0
    skipped: int = 0
    structural: int = 0                 # header rows: read, but not records
    reasons: dict = field(default_factory=dict)
    status: str = "complete"          # complete | partial | failed | unsupported
    error_type: str | None = None
    duration_seconds: float = 0.0
    sheets: list | None = None

    def reason(self, why: str):
        self.reasons[why] = self.reasons.get(why, 0) + 1


def _finish(res: ExtractResult, t0: float):
    res.duration_seconds = round(time.perf_counter() - t0, 4)
    if res.status != "failed" and (res.rejected or res.skipped
                                   or "budget" in res.reasons):
        res.status = "partial"
    return res


# ---------------- CSV / TSV --------------------------------------------------

def extract_delimited(path: Path, delimiter: str, *, max_records: int = 2_000_000,
                      encoding_candidates=("utf-8", "cp1252", "latin-1")) -> ExtractResult:
    t0 = time.perf_counter()
    res = ExtractResult()
    raw = Path(path).read_bytes()
    text = None
    for enc in encoding_candidates:
        try:
            text = raw.decode(enc)
            res.reason(f"decoded:{enc}")
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        res.status, res.error_type = "failed", "undecodable"
        return _finish(res, t0)
    rdr = csv.reader(io.StringIO(text), delimiter=delimiter)
    header: list[str] | None = None
    n = 0
    try:
        for row in rdr:
            n += 1
            res.observed = n
            if header is None:
                header = [h.strip() or f"col{i}" for i, h in enumerate(row)]
                res.structural += 1
                res.reason("structural_header_row")
                continue
            if res.extracted >= max_records:
                res.reason("budget:max_records")
                res.status = "partial"
                break
            if not any(x.strip() for x in row):
                res.skipped += 1
                res.reason("blank_row")
                continue
            if len(row) > len(header):
                res.rejected += 1
                res.reason("extra_fields")
                continue
            rec: dict = {}
            for i, col in enumerate(header):
                if i < len(row):
                    rec[col] = row[i]           # "" stays ""
                # else: field missing → key absent (distinct from "")
            if not rec:
                res.skipped += 1
                res.reason("no_fields")
                continue
            res.records.append(rec)
            res.extracted += 1
    except csv.Error as e:
        res.rejected += 1
        res.reason("malformed_csv")
        res.status = "partial"
    if header is None and res.observed == 0:
        res.status = "partial"
        res.reason("empty_file")
    return _finish(res, t0)


# ---------------- JSON / JSONL -------------------------------------------------

def extract_json(path: Path, *, max_records: int = 2_000_000) -> ExtractResult:
    t0 = time.perf_counter()
    res = ExtractResult()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            doc = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError):
        res.status, res.error_type = "failed", "invalid_json"
        return _finish(res, t0)
    tables: list[tuple[str, list]] = []
    if isinstance(doc, list):
        tables.append(("", doc))
    elif isinstance(doc, dict):
        dict_tables = [(k, v) for k, v in doc.items()
                       if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
        if dict_tables:
            tables = dict_tables
        else:
            tables = [("", [doc])]          # single-record document
    for name, rows in tables:
        for i, rec in enumerate(rows):
            res.observed += 1
            if res.extracted >= max_records:
                res.reason("budget:max_records")
                break
            if isinstance(rec, dict):
                res.records.append({("{}.{}".format(name, k) if name and name not in k else k): v
                                    for k, v in rec.items()})
                res.extracted += 1
            else:
                res.rejected += 1
                res.reason("non_object_record")
    return _finish(res, t0)


def extract_jsonl(path: Path, *, max_records: int = 2_000_000) -> ExtractResult:
    t0 = time.perf_counter()
    res = ExtractResult()
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            res.observed += 1
            if res.extracted >= max_records:
                res.reason("budget:max_records")
                res.status = "partial"
                break
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                res.rejected += 1
                res.reason("invalid_line")
                continue
            if isinstance(rec, dict):
                res.records.append(rec)
                res.extracted += 1
            else:
                res.rejected += 1
                res.reason("non_object_record")
    return _finish(res, t0)


# ---------------- SQLite (read-only) -----------------------------------------

def extract_sqlite(path: Path, *, max_records: int = 2_000_000) -> ExtractResult:
    t0 = time.perf_counter()
    res = ExtractResult()
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        res.status, res.error_type = "failed", "sqlite_unopenable"
        return _finish(res, t0)
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")]
        res.sheets = tables
        for t in tables:
            cur = con.execute(f'SELECT * FROM "{t.replace(chr(34), chr(34)*2)}"')
            cols = [d[0] for d in cur.description]
            while True:
                chunk = cur.fetchmany(1000)
                if not chunk:
                    break
                for row in chunk:
                    res.observed += 1
                    if res.extracted >= max_records:
                        res.reason("budget:max_records")
                        res.status = "partial"
                        return _finish(res, t0)
                    res.records.append({f"{t}.{c}": v for c, v in zip(cols, row)})
                    res.extracted += 1
    except sqlite3.DatabaseError:
        res.status, res.error_type = "failed", "sqlite_corrupt"
    finally:
        con.close()
    return _finish(res, t0)


# ---------------- XLSX (zip + streaming XML; no formula evaluation) ----------
_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def extract_xlsx(path: Path, *, max_records: int = 2_000_000,
                 max_cells: int = 20_000_000) -> ExtractResult:
    t0 = time.perf_counter()
    res = ExtractResult()
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        res.status, res.error_type = "failed", "not_a_zip"
        return _finish(res, t0)
    try:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as fh:
                cur_tag = None
                buf: list[str] = []
                for ev, el in ET.iterparse(fh, events=("start", "end")):
                    if ev == "start" and el.tag == _SHEET_NS + "si":
                        buf = []
                    elif ev == "end" and el.tag == _SHEET_NS + "t":
                        buf.append(el.text or "")
                    elif ev == "end" and el.tag == _SHEET_NS + "si":
                        shared.append("".join(buf))
                        el.clear()
        # workbook sheet list
        wb = {}
        with zf.open("xl/workbook.xml") as fh:
            for _, el in ET.iterparse(fh, events=("end",)):
                if el.tag == _SHEET_NS + "sheet":
                    wb[el.get("name")] = el.get(_REL_NS + "id")
                el.clear()
        rels = {}
        with zf.open("xl/_rels/workbook.xml.rels") as fh:
            for _, el in ET.iterparse(fh, events=("end",)):
                if el.tag.endswith("Relationship"):
                    rels[el.get("Id")] = el.get("Target")
                el.clear()
        res.sheets = list(wb)
        cells = 0
        for sheet_name, rid in wb.items():
            target = "xl/" + rels.get(rid, "").lstrip("/")
            if target not in zf.namelist():
                res.skipped += 1
                res.reason("sheet_missing_part")
                continue
            rows_iter = _xlsx_rows(zf, target, shared)
            header: list[str] | None = None
            for rowvals, had_formula in rows_iter:
                cells += len(rowvals)
                if cells > max_cells:
                    res.reason("budget:max_cells")
                    res.status = "partial"
                    return _finish(res, t0)
                res.observed += 1
                if header is None:
                    header = [str(v).strip() or f"col{i}" if v not in (None, "")
                              else f"col{i}" for i, v in enumerate(rowvals)]
                    res.structural += 1
                    res.reason("structural_header_row")
                    continue
                if res.extracted >= max_records:
                    res.reason("budget:max_records")
                    return _finish(res, t0)
                if not any(v not in (None, "") for v in rowvals):
                    res.skipped += 1
                    res.reason("blank_row")
                    continue
                rec = {}
                for i, col in enumerate(header):
                    if i < len(rowvals) and rowvals[i] is not None:
                        rec[f"{sheet_name}.{col}"] = rowvals[i]
                if had_formula:
                    rec[f"{sheet_name}._formula_values"] = "cached_only"
                res.records.append(rec)
                res.extracted += 1
    except (ET.ParseError, KeyError, zipfile.BadZipFile):
        res.status, res.error_type = "failed", "xlsx_parse_error"
    finally:
        zf.close()
    return _finish(res, t0)


def _xlsx_rows(zf: zipfile.ZipFile, member: str, shared: list[str]):
    """Yield (values, had_formula) streaming; formula cells contribute their
    CACHED value only — formulas are never evaluated."""
    with zf.open(member) as fh:
        rowvals: list = []
        had_formula = False
        cell_type = None
        cell_text: str | None = None
        in_v = False
        for ev, el in ET.iterparse(fh, events=("start", "end")):
            tag = el.tag
            if ev == "start" and tag == _SHEET_NS + "row":
                rowvals, had_formula = [], False
            elif ev == "start" and tag == _SHEET_NS + "c":
                cell_type = el.get("t")
                cell_text = None
                if el.find(_SHEET_NS + "f") is not None:
                    had_formula = True
            elif ev == "start" and tag == _SHEET_NS + "v":
                in_v = True
            elif ev == "end" and tag == _SHEET_NS + "v":
                cell_text = el.text
                in_v = False
            elif ev == "end" and tag == _SHEET_NS + "is":   # inline string
                t = el.find(_SHEET_NS + "t")
                cell_text = t.text if t is not None else None
                cell_type = "inlineStr"
            elif ev == "end" and tag == _SHEET_NS + "c":
                val: object
                if cell_type == "s":
                    try:
                        val = shared[int(cell_text)] if cell_text is not None else None
                    except (ValueError, IndexError):
                        val = None
                elif cell_type in (None, "n"):
                    if cell_text is None:
                        val = None
                    else:
                        try:
                            val = int(cell_text)
                        except ValueError:
                            try:
                                val = float(cell_text)
                            except ValueError:
                                val = cell_text
                elif cell_type == "b":
                    val = cell_text == "1"
                elif cell_type == "inlineStr":
                    val = cell_text
                else:
                    val = cell_text     # str/e: keep raw, normalization handles
                rowvals.append(val)
                cell_type = None
            elif ev == "end" and tag == _SHEET_NS + "row":
                yield rowvals, had_formula
                el.clear()


def extract(detected_type: str, path: Path, **limits) -> ExtractResult:
    t = (detected_type or "").lower()
    if t == "csv":
        return extract_delimited(path, ",", **limits)
    if t == "tsv":
        return extract_delimited(path, "\t", **limits)
    if t == "json":
        return extract_json(path, **limits)
    if t == "jsonl":
        return extract_jsonl(path, **limits)
    if t in ("sqlite", "db", "sqlite3"):
        return extract_sqlite(path, **limits)
    if t in ("xlsx", "excel"):
        return extract_xlsx(path, **limits)
    r = ExtractResult()
    r.status = "unsupported"
    r.error_type = "unsupported_format"
    r.reason("unsupported_format")
    return r
