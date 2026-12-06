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


CALC_OPS = {
    "count": count,
    "distinct_products": distinct_products,
    "sum_order_totals": sum_order_totals,
    "order_value_from_lines": order_value_total_from_lines,
    "average": average,
    "min_max": min_max,
    "percent_change": percent_change,
}
