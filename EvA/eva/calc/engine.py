"""Deterministic calculation engine (EVA-008).

Decimal-only monetary math. Every result carries its calculation method
string. Currency discipline: sums refuse mixed currency tags; values with
NO recorded currency are summed as a single-currency group and the result
carries that limitation explicitly (never silently assumed).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


class CalcError(ValueError):
    pass


def _dec(v, ctx: str) -> Decimal:
    if v is None:
        raise CalcError(f"{ctx}: missing value")
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v))
    except InvalidOperation as e:
        raise CalcError(f"{ctx}: not a decimal number: {v!r}") from e


def count(items: list, **_) -> dict:
    n = len(items or [])
    return {"value": n, "method": f"count(items) = {n}"}


def distinct_products(orders: list, **_) -> dict:
    products: set[str] = set()
    for o in orders or []:
        for ln in o.get("lines") or []:
            p = ln.get("product")
            if p:
                products.add(str(p))
    return {"value": sorted(products),
            "method": f"distinct(product) over lines of "
                      f"{len(orders or [])} orders"}


def sum_order_totals(orders: list, currency: str | None = None, **_) -> dict:
    """Sum DISTINCT sales orders' amount_total.

    Deduplicates by sales_order_no before summing so a relationship
    traversal that repeats an order cannot inflate the total.
    """
    seen: dict[str, Decimal] = {}
    skipped: list[str] = []
    anon = 0
    currencies = set()
    total = Decimal("0")
    for o in orders or []:
        if not (o.get("sales_order_no") or o.get("id")):
            anon += 1
        key = str(o.get("sales_order_no") or o.get("id") or len(seen))
        raw = o.get("amount_total")
        cur = o.get("currency") or currency
        if cur:
            currencies.add(str(cur))
        if key in seen:
            continue
        try:
            val = _dec(raw, f"order {key} amount_total")
        except CalcError:
            skipped.append(key)
            continue
        seen[key] = val
        total += val
    if len(currencies) > 1:
        raise CalcError(
            "cannot sum amounts with different currencies "
            f"{sorted(currencies)} without an authorized conversion rule")
    limitations = []
    if not currencies:
        limitations.append(
            "amounts carry NO recorded currency in the source; summed as "
            "a single-currency group; do not treat as multi-currency safe")
    if skipped:
        limitations.append(
            f"{len(skipped)} orders skipped: amount not usable decimal "
            f"({skipped[:5]})")
    if anon:
        limitations.append(
            f"{anon} orders carry no sales_order_no/id and could not be "
            "deduplicated; if the input repeats such orders the total is "
            "inflated")
    return {"value": f"{total}", "order_count": len(seen),
            "currency": (sorted(currencies)[0] if currencies else None),
            "method": (f"sum of DISTINCT sales_order_no amount_total "
                       f"(Decimal) over {len(seen)} orders"),
            "limitations": limitations}


def order_value_total_from_lines(order: dict, **_) -> dict:
    """Order value from line amounts (NOT the header total)."""
    total = Decimal("0")
    n = 0
    for ln in order.get("lines") or []:
        try:
            total += _dec(ln.get("amount_total") or ln.get("amount"),
                          f"line {ln}")
            n += 1
        except CalcError:
            pass
    return {"value": f"{total}",
            "method": f"sum of {n} line amounts (Decimal)"}


def average(values: list, **_) -> dict:
    vals = [_dec(v, "avg") for v in (values or [])]
    if not vals:
        raise CalcError("average of empty list")
    avg = sum(vals) / Decimal(len(vals))
    return {"value": f"{avg}", "method": f"mean of {len(vals)} values"}


def min_max(values: list, **_) -> dict:
    vals = [_dec(v, "min_max") for v in (values or [])]
    if not vals:
        raise CalcError("min_max of empty list")
    return {"min": f"{min(vals)}", "max": f"{max(vals)}",
            "method": f"min/max over {len(vals)} values"}


def percent_change(before, after, **_) -> dict:
    b, a = _dec(before, "percent_change before"), _dec(after, "after")
    if b == 0:
        raise CalcError("percent_change: baseline is zero "
                        "(would be division by zero; not reported as 0%)")
    pct = (a - b) / b * Decimal("100")
    return {"value": f"{pct}",
            "method": f"(after-before)/before*100 = ({a}-{b})/{b}*100"}


def rank(items: list, key: str = "value", n: int | None = None,
         descending: bool = True, numeric: bool = True, **_) -> dict:
    """Order rows by one field and keep the top n.

    Sorting is total and deterministic: ties are broken by the row's
    other identifying fields, so the same rows always rank the same way.
    ``numeric`` forces Decimal comparison (monetary/quantity fields);
    with numeric=False the field is compared as text.
    """
    if n is not None and int(n) < 1:
        raise CalcError("rank: n must be >= 1")
    rows = list(items or [])
    if numeric:
        def sortval(r):
            return _dec(r.get(key), f"rank[{key}]")
    else:
        def sortval_text(r):
            return str(r.get(key) or "")
        sortval = sortval_text  # type: ignore[assignment]
    try:
        ordered = sorted(rows, key=lambda r: (
            sortval(r),
            str(r.get("group_label") or r.get("group") or ""),
            str(r.get("group") or "")),
            reverse=bool(descending))
    except (CalcError, TypeError) as e:
        raise CalcError(f"rank: cannot order rows by {key!r}: {e}") from e
    total_before = len(ordered)
    if n is not None:
        ordered = ordered[:int(n)]
    return {"value": ordered, "count": len(ordered),
            "count_before_limit": total_before,
            "truncated": total_before > len(ordered),
            "method": f"sort rows by {key} "
                      f"{'desc' if descending else 'asc'}"
                      f"{f', top {int(n)}' if n else ''}"}


def group_by_key(items: list, key: str, **_) -> dict:
    """Partition rows by the literal value of one field."""
    rows = list(items or [])
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(str(r.get(key)), []).append(r)
    return {"value": out, "groups": len(out),
            "method": f"group {len(rows)} rows by {key}"}


def extract_ids(texts: list, kind: str = "part", **_) -> dict:
    """Harvest business identifiers of one closed kind out of document
    passages (or plain strings). Deterministic regexes — the SAME
    patterns the interpreter uses on questions. Absence is a real
    answer: value stays an empty list, never a guess.
    """
    from ..interpretation.rules import ID_PATTERNS
    want = {"part": "part_no", "customer": "customer_id",
            "supplier": "supplier_id", "order": "sales_order_no",
            "invoice": "invoice_no",
            "purchase_order": "purchase_order_no"}.get(kind)
    if want is None:
        raise CalcError(f"extract_ids: unknown kind {kind!r}")
    pat = next(p for k, p in ID_PATTERNS if k == want)
    found: set[str] = set()
    scanned = 0
    for t in texts or []:
        text = t.get("text") or t.get("snippet") or t.get("excerpt") \
            if isinstance(t, dict) else str(t)
        if text:
            scanned += 1
            found.update(m.group(0) for m in pat.finditer(text))
    return {"value": sorted(found), "count": len(found),
            "passages_scanned": scanned,
            "method": f"regex extract {kind} ids from {scanned} passages"}


def products_per_customer(items: list, **_) -> dict:
    """Per-customer product sets from a bounded-iteration step result.

    Consumes items of the shape produced by a foreach step over
    view_customer_orders: {params: {customer_id}, status, data:
    {orders: [...]}}. Non-OK iterations are skipped and counted — they
    are never presented as 'no products'.
    """
    out, skipped = [], 0
    for it in items or []:
        cid = (it.get("params") or {}).get("customer_id")
        if it.get("status") != "ok":
            skipped += 1
            continue
        orders = ((it.get("data") or {}).get("orders")) or []
        prods = distinct_products(orders=orders)["value"]
        out.append({"customer_id": cid, "order_count": len(orders),
                    "products": prods})
    return {"value": out, "iterations_skipped": skipped,
            "method": f"distinct products per customer over "
                      f"{len(out)} customer result sets "
                      f"({skipped} iterations skipped, not silent)"}


def collect_document_ids(rows: list, **_) -> dict:
    """Distinct document ids from search_documents rows (CD3-09).

    Mentions live on the DOCUMENT, not only on the matched passage:
    continuing an investigation requires document-level links. Order of
    first appearance is preserved; only positive integer ids pass."""
    ids, seen = [], set()
    for r in rows or []:
        if isinstance(r, dict):
            d = r.get("document_id")
            if isinstance(d, int) and d > 0 and d not in seen:
                seen.add(d)
                ids.append(d)
    return {"value": ids, "count": len(ids), "documents": len(ids)}


def mentioned_parts(items: list, **_) -> dict:
    """Product SOURCE identifiers from view_document batch items
    (CD3-09). Consumes document-level DOC_MENTIONS links — candidate
    links surfaced at documentary level, never as verified edges.
    Non-OK iterations are skipped and counted, never silently absent."""
    parts, seen, skipped = [], set(), 0
    for it in items or []:
        if not isinstance(it, dict) or it.get("status") != "ok":
            skipped += 1
            continue
        for m in ((it.get("data") or {}).get("mentions")) or []:
            sid = m.get("source_id")
            if m.get("etype") == "Product" and sid and sid not in seen:
                seen.add(sid)
                parts.append(sid)
    return {"value": parts, "count": len(parts),
            "iterations_skipped": skipped,
            "method": "document-level product identifier links "
                      f"({skipped} document reads skipped, not silent)"}


CALC_OPS = {
    "count": count,
    "distinct_products": distinct_products,
    "sum_order_totals": sum_order_totals,
    "order_value_from_lines": order_value_total_from_lines,
    "average": average,
    "min_max": min_max,
    "percent_change": percent_change,
    "rank": rank,
    "group_by_key": group_by_key,
    "extract_ids": extract_ids,
    "products_per_customer": products_per_customer,
    "collect_document_ids": collect_document_ids,
    "mentioned_parts": mentioned_parts,
}
