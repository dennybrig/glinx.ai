"""CSV / TSV inspection: headers, types, missing values, keys, date ranges.

All reading is bounded: at most `opt.sample_rows` rows and
`opt.sample_bytes` bytes are examined; row/col counts are 'approximate'
for files beyond the sample unless fully countable within limits.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime

from ..util import decode_bytes
from . import Adapter, AdapterError, FileContext

CELL_TRUNC = 64
DATE_RES = [
    re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    re.compile(r"^\d{2}/\d{2}/\d{4}$"),
    re.compile(r"^\d{2}-\d{2}-\d{4}$"),
    re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?"),
]
INT_RE = re.compile(r"^-?\d{1,15}$")
FLOAT_RE = re.compile(r"^-?\d{1,15}(\.\d+)?([eE][-+]?\d+)?$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
BOOL_SET = {"true", "false", "yes", "no", "si", "sí", "n", "y"}

KEY_NAME_RES = {
    "customer": re.compile(r"(customer|client|cliente)", re.I),
    "supplier": re.compile(r"(supplier|vendor|proveedor)", re.I),
    "product": re.compile(r"(product|producto|article|articulo|part[_ ]?no|sku|modelo)", re.I),
    "purchase_order": re.compile(r"(purchase[_ ]?order|orden[_ ]?compra|^po[_ ]?no|^po_?id)", re.I),
    "sales_order": re.compile(r"(sales[_ ]?order|orden[_ ]?venta|venta[_ ]?no)", re.I),
    "invoice": re.compile(r"(invoice|factura)", re.I),
}


def infer_type(values: list[str]) -> str:
    vals = [v for v in values if v not in ("", None)]
    if not vals:
        return "empty"
    nonempty = len(vals)
    if all(INT_RE.match(v) for v in vals):
        return "integer"
    if all(FLOAT_RE.match(v) or INT_RE.match(v) for v in vals):
        return "float"
    if all(any(dr.match(v) for dr in DATE_RES) for v in vals):
        return "date"
    if all(EMAIL_RE.match(v) for v in vals):
        return "email"
    if all(v.lower() in BOOL_SET for v in vals):
        return "boolean"
    return "text"


def _parse_date(v: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v[:19], fmt).date()
        except ValueError:
            continue
    return None


class _TabularAdapter(Adapter):
    delimiter = ","
    id = "csv"
    types = frozenset({"csv"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        sample_cap = min(ctx.opt.sample_bytes * 4, max(ctx.size, 1), 4 * 1024 * 1024)
        raw = ctx.head(sample_cap)
        if not raw.strip():
            return {"rows_estimate": 0, "columns": [],
                    "issues": ["empty_file"]}
        # dialect sniff with bounded text
        text, enc = decode_bytes(raw)
        truncated = ctx.size > sample_cap
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=self.delimiter + "\t;,|")
            delim = dialect.delimiter
        except csv.Error:
            delim = self.delimiter
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        try:
            header = next(reader)
        except StopIteration:
            return {"rows_estimate": 0, "columns": [], "issues": ["no_rows"]}
        header = [h.strip()[:120] for h in header]
        ncols = len(header)
        if ncols == 0:
            return {"rows_estimate": 0, "columns": [], "issues": ["no_columns"]}
        if len(set(h.lower() for h in header)) != ncols:
            issues.append("duplicate_column_names")
        col_vals: list[list[str]] = [[] for _ in range(ncols)]
        row_tuples: set[str] = set()
        nrows_sampled = 0
        ragged = 0
        max_len_seen = 0
        for row in reader:
            nrows_sampled += 1
            if len(row) != ncols:
                ragged += 1
            max_len_seen = max(max_len_seen, len(row))
            for i, v in enumerate(row[:ncols]):
                if len(col_vals[i]) < ctx.opt.sample_rows:
                    col_vals[i].append(v.strip())
            if nrows_sampled <= ctx.opt.sample_rows:
                row_tuples.add("\x1f".join(r[:CELL_TRUNC] for r in row[:ncols]))
            if nrows_sampled >= ctx.opt.sample_rows and ragged:
                break
        # full row count if file fully read
        if not truncated or ctx.size <= sample_cap:
            remaining = 0
            try:
                for _ in reader:
                    remaining += 1
            except csv.Error as e:
                issues.append(f"csv_parse_error: {str(e)[:100]}")
            rows_estimate = nrows_sampled + remaining
        else:
            avg_line = max(8, min(ctx.size, sample_cap) // max(1, nrows_sampled + 1))
            rows_estimate = int(ctx.size / avg_line)
        if ragged:
            issues.append(f"ragged_rows_in_sample: {ragged}")
        if nrows_sampled == 0:
            issues.append("header_only")
        dup_rate = (1 - len(row_tuples) / max(1, nrows_sampled)) if nrows_sampled else 0.0

        columns = []
        entity_hints: list[dict] = []
        for i, name in enumerate(header):
            vals = col_vals[i]
            ctype = infer_type(vals)
            missing = sum(1 for v in vals if v == "")
            missing_rate = round(missing / max(1, len(vals)), 4)
            distinct = len(set(vals))
            col = {"name": name or f"col_{i}", "index": i, "type": ctype,
                   "missing_rate_sample": missing_rate,
                   "distinct_in_sample": distinct}
            if ctype == "date":
                ds = sorted(d for d in ( _parse_date(v) for v in vals if v) if d)
                if ds:
                    col["date_min"], col["date_max"] = ds[0].isoformat(), ds[-1].isoformat()
            # identifier heuristics
            if vals and distinct == len(vals) and missing == 0 and len(vals) >= 2:
                col["probable_identifier"] = True
            low = name.lower()
            if re.search(r"(_id$|^id$|_id_|^id_|clave|cve$|folio|code$|^code)", low) or \
               re.search(r"(id|clave|folio|no\.?$|numero$|n\u00famero$)", low):
                col["key_like"] = True
                for etype, rx in KEY_NAME_RES.items():
                    if rx.search(low):
                        col["relation_to"] = etype
                        sample_vals = list(dict.fromkeys(v for v in vals if v))[:50]
                        entity_hints.append({
                            "etype": etype, "column": col["name"],
                            "values": [v[:64] for v in sample_vals]})
                        break
            columns.append(col)
        sample_records = []
        return {
            "encoding": enc,
            "delimiter": delim,
            "columns": columns[:200],
            "columns_truncated": ncols > 200,
            "rows_estimate": rows_estimate,
            "rows_exact": not truncated,
            "sampled_rows": nrows_sampled,
            "max_columns_seen": max(ncols, max_len_seen),
            "sample_duplicate_rate": round(dup_rate, 4),
            "truncated_sample": truncated,
            "entity_hints": entity_hints,
            "issues": issues,
        }


class CsvAdapter(_TabularAdapter):
    id = "csv"
    types = frozenset({"csv"})
    delimiter = ","


class TsvAdapter(_TabularAdapter):
    id = "tsv"
    types = frozenset({"tsv"})
    delimiter = "\t"
