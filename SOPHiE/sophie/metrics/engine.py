"""CD3-006: deterministic governed-metric engine.

All arithmetic is Decimal (never float). Aggregation is always over
DISTINCT entity ids so fan-out joins (CONTAINS_LINE, traversal
repeats) can never inflate a total. Filters that a metric's governed
definition does not support are REFUSED with the registry's reason —
never silently ignored. Every result carries the metric definition
name+version, formula, scope, completeness report, evidence ids
(bounded) and the standing limitations.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date as _date
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from .registry import METRICS, MetricDef

MAX_EVIDENCE_IDS = 100
MAX_LIST_ITEMS = 20
TWO_DP = Decimal("0.01")


class MetricError(ValueError):
    """Raised for metric misuse (unknown name, unsupported filter)."""


def _iso_or_none(s: str | None, label: str) -> str | None:
    if s in (None, ""):
        return None
    try:
        _date.fromisoformat(s)
    except ValueError:
        raise MetricError(f"{label} must be ISO YYYY-MM-DD, got {s!r}")
    return s


def _dec(raw) -> Decimal | None:
    if raw is None:
        return None
    try:
        v = json.loads(raw)
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None


_GROUP_REL = {
    # metric entity -> (rel_type, direction, group etype)
    ("SalesOrder", "customer"): ("PLACED", "dst", "Customer"),
    ("Invoice", "customer"): ("INVOICE_TO_CUSTOMER", "dst", "Customer"),
    ("PurchaseOrder", "supplier"): ("PO_PLACED_WITH", "dst", "Supplier"),
    ("SalesOrder", "product"): ("REFERENCES_PRODUCT", "dst", "Product"),
    ("InventoryRecord", "product"): ("INVENTORY_OF", "dst", "Product"),
}

# CD5-002: entity types that may be scoped to a customer via a verified
# single-hop relationship (the ONLY governed customer scoping).
_CUSTOMER_REL = {"SalesOrder": "PLACED",
                 "Invoice": "INVOICE_TO_CUSTOMER"}


def _resolve_party(con, ent: str, etype: str, ident: str):
    """Resolve a party (customer/supplier) by display name or by a live
    source identifier alias. Returns entity id or None. Display-name and
    alias lookups are exact; nothing is guessed."""
    row = con.execute(
        "SELECT e.id FROM entity e WHERE e.enterprise_id=? AND e.etype=?"
        " AND e.status != 'merged_into' AND (e.display_name=? OR EXISTS"
        "  (SELECT 1 FROM entity_alias a WHERE a.entity_id=e.id"
        "    AND a.raw_value=? AND a.revoked_at IS NULL))"
        " ORDER BY e.id LIMIT 1", (ent, etype, ident, ident)).fetchone()
    return row["id"] if row else None


def _enrich_groups(con, ent: str, items: list[dict]) -> None:
    """Attach entity_id / display label / source identifier to group
    rows (in place). Deterministic pick where an entity has several
    confirmed aliases: ORDER BY (source_system, raw_value), first one.
    Chunked to stay under SQLite's variable limit."""
    keys = [it["group"] for it in items if it.get("group")]
    if not keys:
        return
    info: dict[str, sqlite3.Row] = {}
    for i in range(0, len(keys), 400):
        chunk = keys[i:i + 400]
        qm = ",".join("?" * len(chunk))
        for r in con.execute(
                f"SELECT e.canonical_key AS k, e.id AS eid,"
                f" e.display_name AS dname,"
                f" (SELECT ea.raw_value FROM entity_alias ea"
                f"   WHERE ea.entity_id = e.id"
                f"     AND ea.enterprise_id = e.enterprise_id"
                f"     AND ea.revoked_at IS NULL"
                f"   ORDER BY ea.source_system, ea.raw_value"
                f"   LIMIT 1) AS src_id"
                f" FROM entity e"
                f" WHERE e.enterprise_id=? AND e.canonical_key IN ({qm})",
                [ent] + chunk).fetchall():
            info[r["k"]] = r
    for it in items:
        r = info.get(str(it.get("group") or ""))
        if r:
            it["entity_id"] = r["eid"]
            it["group_label"] = r["dname"]
            it["group_source_id"] = r["src_id"]


def _base_rows(con, ent: str, m: MetricDef, date_from: str | None,
               date_to: str | None, group_by: str | None, *,
               customer_id: str | None = None):
    """SELECT DISTINCT entity value rows (+ group key), enterprise-
    scoped, period-filtered on the metric's governed date attr, and
    optionally scoped to one customer via the governed verified
    relationship (CD5-002)."""
    sel_grp = ""
    join_grp = ""
    if group_by and group_by != "none":
        spec = _GROUP_REL.get((m.etype or "", group_by))
        if spec is None:
            raise MetricError(
                f"metric {m.name!r} does not support group_by "
                f"{group_by!r}")
        rel, direction, _ = spec
        gk = "ge.canonical_key"
        # The relationship MUST be anchored on the metric entity: the
        # group sits at `direction`, the metric entity at the opposite
        # endpoint. Without the anchor the join is Cartesian (caught by
        # the sum-of-groups == grand-total invariant test).
        anchor = ("gr.src_entity=e.id" if direction == "dst"
                  else "gr.dst_entity=e.id")
        join_grp = (f" JOIN relationship gr ON gr.rel_type='{rel}'"
                    f" AND {anchor}"
                    f" AND gr.status='verified' AND gr.enterprise_id=?"
                    f" JOIN entity ge ON ge.id="
                    + ("gr.dst_entity" if direction == "dst"
                       else "gr.src_entity")
                    + " AND ge.enterprise_id=?")
        sel_grp = f", {gk} AS gkey, gr.evidence_id AS gr_ev"
    date_join = ""
    date_where = ""
    if m.date_attr and (date_from or date_to):
        # value_json stores JSON-encoded values ('"2025-01-06"'): compare
        # the DECODED text, never the raw JSON string against a bare
        # param. Quote-stripping is used instead of json_extract because
        # this deployment's SQLite returns NULL when extracting a
        # top-level JSON scalar (verified against the fabric build);
        # ISO-8601 dates contain no embedded quotes, so stripping is
        # exact for date comparison.
        date_join = (" JOIN fact fd ON fd.entity_id=e.id"
                     " AND fd.attr=? AND fd.status='current'")
        if date_from:
            date_where += " AND REPLACE(fd.value_json, '\"', '') >= ?"
        if date_to:
            date_where += " AND REPLACE(fd.value_json, '\"', '') <= ?"
    val_join = ""
    if m.value_attr:
        val_join = (" JOIN fact fv ON fv.entity_id=e.id AND fv.attr=?"
                    " AND fv.status='current'")
    val_sel = ("fv.value_json AS val, fv.provenance_id AS val_prov,"
               " fv.currency AS val_ccy"
               if m.value_attr else
               "NULL AS val, NULL AS val_prov, NULL AS val_ccy")
    cust_where = ""
    cust_params: list = []
    if customer_id:
        rel = _CUSTOMER_REL.get(m.etype or "")
        if rel is None:
            raise MetricError(
                f"metric {m.name!r} cannot be scoped to a customer "
                f"(no governed customer relationship for {m.etype})")
        cid = _resolve_party(con, ent, "Customer", customer_id)
        if cid is None:
            raise MetricError(
                f"customer {customer_id!r} not known; nothing was assumed")
        cust_where = (f" AND EXISTS (SELECT 1 FROM relationship rc"
                      f" WHERE rc.rel_type='{rel}'"
                      f" AND rc.src_entity=e.id AND rc.status='verified'"
                      f" AND rc.enterprise_id=? AND rc.dst_entity=?)")
        cust_params = [ent, cid]
    sql = (f"SELECT DISTINCT e.id AS eid, e.canonical_key AS ekey,"
           f" {val_sel}"
           f"{sel_grp} FROM entity e"
           f"{val_join}{date_join}{join_grp}"
           f" WHERE e.enterprise_id=? AND e.etype=? AND e.status!='merged_into'"
           f"{date_where}{cust_where}")
    params: list = []
    if m.value_attr:
        params.append(m.value_attr)
    if m.date_attr and (date_from or date_to):
        # Only the date JOIN's attr param binds here; the range bounds
        # bind LAST because date_where is appended after the WHERE
        # clause. (Binding them here shifted every later parameter by
        # the number of bounds and silently filtered all rows.)
        params.append(m.date_attr)
    if group_by and group_by != "none":
        params.extend([ent, ent])
    params.extend([ent, m.etype])
    if m.date_attr and (date_from or date_to):
        if date_from:
            params.append(date_from)
        if date_to:
            params.append(date_to)
    params.extend(cust_params)   # binds last: clause appended after dates
    return con.execute(sql, params).fetchall()


def _aggregate(rows, group_field="gkey"):
    """Sum/count over DISTINCT entity ids (rows are already DISTINCT)."""
    total = Decimal("0")
    count = 0
    skipped_nonnumeric = 0
    per_group: dict[str, dict] = {}
    ev: set[int] = set()
    for r in rows:
        g = r[group_field] if group_field in r.keys() else None
        bucket = per_group.setdefault(
            g or "(unlinked)",
            {"total": Decimal("0"), "count": 0, "skipped": 0})
        if r["val"] is None:
            # pure-count metric: value is the entity itself
            total += 1
            count += 1
            bucket["total"] += 1
            bucket["count"] += 1
        else:
            v = _dec(r["val"])
            if v is None:
                skipped_nonnumeric += 1
                bucket["skipped"] += 1
                continue
            total += v
            count += 1
            bucket["total"] += v
            bucket["count"] += 1
        if isinstance(r["val_prov"], int):
            ev.add(r["val_prov"])
        if "gr_ev" in r.keys() and isinstance(r["gr_ev"], int):
            ev.add(r["gr_ev"])
    return total, count, skipped_nonnumeric, per_group, ev


def compute(con, ent: str, metric: str, *, date_from: str | None = None,
            date_to: str | None = None, group_by: str | None = None,
            top_n: int | None = None, customer_id: str | None = None,
            recon_kind: str | None = None) -> dict:
    """Compute one governed metric. Raises MetricError for misuse."""
    m = METRICS.get(metric)
    if m is None:
        raise MetricError(
            f"unknown metric {metric!r}; registered metrics: "
            f"{sorted(METRICS)}")
    date_from = _iso_or_none(date_from, "date_from")
    date_to = _iso_or_none(date_to, "date_to")
    if customer_id is not None and "customer" not in m.supported_filters:
        raise MetricError(
            f"metric {m.name!r} does not support customer scoping "
            f"(governed filters: {m.supported_filters})")
    limitations = list(m.limitations)

    # specials that are not simple entity sums
    if m.special == "avg_order_value":
        base = compute(con, ent, "sales_order_value",
                       date_from=date_from, date_to=date_to,
                       customer_id=customer_id)
        # denominator: orders THAT HAVE amount_total (consistent scope —
        # never all orders, which would silently dilute the average)
        n = base["data"]["count"]
        if n == 0:
            raise MetricError(
                "avg_order_value refused: zero-order denominator "
                "(average on empty value-scope is undefined)")
        avg = (Decimal(base["data"]["total"]) / Decimal(n)).quantize(
            TWO_DP, rounding=ROUND_HALF_UP)
        out = {"metric": m.name, "value": str(avg), "unit": m.unit,
               "numerator": base["data"]["total"],
               "denominator": n,
               "method": "Decimal division of sales_order_value by the "
                         "count of orders carrying amount_total, 2 dp "
                         "ROUND_HALF_UP"}
        lim = limitations + base["limitations"]
        return {"status": "ok", "data": out,
                "limitations": sorted(set(lim)),
                "evidence_ids": base["evidence_ids"]}
    if m.special == "order_invoice_coverage":
        so = _base_rows(con, ent, METRICS["order_count"], date_from, date_to,
                        None)
        ids = {r["eid"]: r["ekey"] for r in so}
        linked = set()
        ev: set[int] = set()
        # INVOICE_FOR_ORDER is Invoice -> SalesOrder: the covered order is
        # the DST endpoint.
        for r in con.execute(
                "SELECT r.dst_entity AS s, r.evidence_id AS ev FROM"
                " relationship r WHERE r.rel_type='INVOICE_FOR_ORDER'"
                " AND r.status='verified' AND r.enterprise_id=?",
                (ent,)):
            linked.add(r["s"])
            if isinstance(r["ev"], int):
                ev.add(r["ev"])
        covered = set(ids) & linked
        missing = sorted(ids[k] for k in ids if k not in linked)
        ratio = (Decimal(len(covered)) / Decimal(len(ids))).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP) if ids else None
        return {"status": "ok", "data": {
            "metric": m.name,
            "orders_total": len(ids), "orders_with_invoice": len(covered),
            "orders_missing_invoice": len(missing),
            "missing_sample": missing[:MAX_LIST_ITEMS],
            "missing_sample_truncated": len(missing) > MAX_LIST_ITEMS,
            "coverage_ratio": str(ratio) if ratio is not None else None,
            "method": "COUNT(orders with verified INVOICE_FOR_ORDER) / "
                      "COUNT(orders)"},
            "limitations": limitations,
            "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}
    if m.special == "orders_vs_invoiced":
        oc = compute(con, ent, "order_count", date_from=date_from,
                     date_to=date_to, customer_id=customer_id)
        sv = compute(con, ent, "sales_order_value", date_from=date_from,
                     date_to=date_to, customer_id=customer_id)
        ic = compute(con, ent, "invoice_count", date_from=date_from,
                     date_to=date_to, customer_id=customer_id)
        iv = compute(con, ent, "invoiced_value", date_from=date_from,
                     date_to=date_to, customer_id=customer_id)
        ev = set()
        for part in (oc, sv, ic, iv):
            ev.update(part["evidence_ids"])
        linked = {r["s"] for r in con.execute(
            "SELECT r.dst_entity AS s FROM relationship r WHERE"
            " r.rel_type='INVOICE_FOR_ORDER' AND r.status='verified'"
            " AND r.enterprise_id=?", (ent,))}
        order_scope_rows = _base_rows(
            con, ent, METRICS["order_count"], date_from, date_to, None,
            customer_id=customer_id)
        owi = sum(1 for r in order_scope_rows if r["eid"] not in linked)
        data: dict = {"metric": m.name, "unit": m.unit,
                      "orders": {"count": oc["data"].get("count", 0),
                                 "value": sv["data"].get("total", "0"),
                                 "without_invoice": owi},
                      "invoiced": {"count": ic["data"].get("count", 0),
                                   "value": iv["data"].get("total", "0")},
                      "period": {"from": date_from, "to": date_to,
                                 "note": ("order side filtered on"
                                          " order_date, invoice side on"
                                          " invoice_date (each side's own"
                                          " governed date)")},
                      "method": ("independent governed metrics per side;"
                                 " never netted into one exposure figure")}
        if customer_id is None:
            ocn = compute(con, ent, "order_count", date_from=date_from,
                          date_to=date_to, group_by="customer")
            og = compute(con, ent, "sales_order_value",
                         date_from=date_from, date_to=date_to,
                         group_by="customer")
            icn = compute(con, ent, "invoice_count", date_from=date_from,
                          date_to=date_to, group_by="customer")
            ig = compute(con, ent, "invoiced_value", date_from=date_from,
                         date_to=date_to, group_by="customer")
            for part in (ocn, og, icn, ig):
                ev.update(part["evidence_ids"])
            byk: dict[str, dict] = {}

            def _row(it):
                return byk.setdefault(
                    it["group"],
                    {"customer_key": it["group"],
                     "customer_id": it.get("entity_id"),
                     "customer": (it.get("group_source_id")
                                  or it.get("group_label")),
                     "orders": 0, "order_value": "0",
                     "invoices": 0, "invoiced_value": "0"})
            for it in ocn["data"].get("groups", []):
                _row(it)["orders"] = it["count"]
            for it in og["data"].get("groups", []):
                _row(it)["order_value"] = it["value"]
            for it in icn["data"].get("groups", []):
                _row(it)["invoices"] = it["count"]
            for it in ig["data"].get("groups", []):
                _row(it)["invoiced_value"] = it["value"]
            rows = sorted(byk.values(),
                          key=lambda r: (Decimal(r["invoiced_value"]),
                                         r["customer"] or ""),
                          reverse=True)
            truncated = False
            if top_n:
                if top_n < 1 or top_n > 100:
                    raise MetricError("top_n must be 1..100")
                truncated = len(rows) > top_n
                rows = rows[:top_n]
            data["per_customer"] = rows
            data["customers_total"] = len(byk)
            data["truncated"] = truncated
        status = "ok" if (data["orders"]["count"]
                          or data["invoiced"]["count"]) else "no_data"
        lim = list(limitations)
        if status == "no_data":
            lim.append("both sides are zero in scope; absence reported,"
                       " nothing assumed")
        return {"status": status, "data": data, "limitations": lim,
                "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}
    if m.special == "invoice_reconciliation":
        kind = recon_kind or "all"
        valid = {"all", "orders_without_invoices",
                 "invoices_without_orders", "multi_invoice_orders",
                 "duplicate_invoice_numbers", "value_consistency"}
        if kind not in valid:
            raise MetricError(
                f"unknown reconciliation kind {kind!r}; valid: "
                f"{sorted(valid)}")
        ev: set[int] = set()
        inv_rows = _base_rows(con, ent, METRICS["invoice_count"],
                              date_from, date_to, None,
                              customer_id=customer_id)
        inv_ids = {r["eid"] for r in inv_rows}
        order_rows = _base_rows(con, ent, METRICS["order_count"],
                                date_from, date_to, None,
                                customer_id=customer_id)
        order_ids = {r["eid"] for r in order_rows}
        name_of: dict[int, str] = {}
        for pool in (inv_ids | order_ids,):
            ids = sorted(pool)
            for i in range(0, len(ids), 400):
                ch = ids[i:i + 400]
                qm = ",".join("?" * len(ch))
                for r in con.execute(
                        f"SELECT id, display_name FROM entity WHERE"
                        f" id IN ({qm})", ch):
                    name_of[r["id"]] = r["display_name"]

        def _names(ids_):
            return sorted(name_of.get(i, str(i)) for i in ids_)
        links = con.execute(
            "SELECT r.src_entity AS inv, r.dst_entity AS ord,"
            " r.evidence_id AS ev FROM relationship r WHERE"
            " r.rel_type='INVOICE_FOR_ORDER' AND r.status='verified'"
            " AND r.enterprise_id=?", (ent,)).fetchall()
        for l in links:
            if isinstance(l["ev"], int):
                ev.add(l["ev"])
        inv_to_ords: dict[int, list[int]] = {}
        ord_to_invs: dict[int, list[int]] = {}
        for l in links:
            inv_to_ords.setdefault(l["inv"], []).append(l["ord"])
            ord_to_invs.setdefault(l["ord"], []).append(l["inv"])

        def _bucket(miss_ids, meaning):
            return {"count": len(miss_ids),
                    "sample": _names(miss_ids)[:MAX_LIST_ITEMS],
                    "truncated": len(miss_ids) > MAX_LIST_ITEMS,
                    "meaning": meaning}
        res: dict = {"metric": m.name}
        if kind in ("all", "orders_without_invoices"):
            miss = sorted(e for e in order_ids if e not in ord_to_invs)
            res["orders_without_invoices"] = _bucket(
                miss, "no verified invoice references this order in the"
                      " snapshot; it may simply not be invoiced yet —"
                      " never conclude error from absence")
        if kind in ("all", "invoices_without_orders"):
            miss = sorted(e for e in inv_ids if e not in inv_to_ords)
            res["invoices_without_orders"] = _bucket(
                miss, "invoice exists with no order reference resolvable"
                      " in the snapshot; the order may live in a system"
                      " not yet discovered")
        if kind in ("all", "multi_invoice_orders"):
            multi = sorted((o for o, v in ord_to_invs.items()
                            if len(v) > 1 and o in order_ids))
            res["multi_invoice_orders"] = {
                "count": len(multi),
                "sample": [{"sales_order_no": name_of.get(o, str(o)),
                            "invoices": _names(ord_to_invs[o])}
                           for o in multi][:MAX_LIST_ITEMS],
                "truncated": len(multi) > MAX_LIST_ITEMS,
                "meaning": "partial or split invoicing is legitimate;"
                           " listed for documentation only"}
        if kind in ("all", "duplicate_invoice_numbers"):
            dups = [r["display_name"] for r in con.execute(
                "SELECT display_name FROM entity WHERE enterprise_id=?"
                " AND etype='Invoice' AND status != 'merged_into'"
                " GROUP BY display_name HAVING COUNT(*)>1"
                " ORDER BY display_name", (ent,)).fetchall()]
            res["duplicate_invoice_numbers"] = {
                "count": len(dups), "sample": dups[:MAX_LIST_ITEMS],
                "truncated": len(dups) > MAX_LIST_ITEMS,
                "meaning": "same document number asserted by multiple"
                           " records; the fabric keeps every assertion"
                           " and its provenance — human review decides"}
        if kind in ("all", "value_consistency"):
            facts: dict[int, dict] = {}
            ids = sorted(inv_ids)
            for i in range(0, len(ids), 400):
                ch = ids[i:i + 400]
                qm = ",".join("?" * len(ch))
                for r in con.execute(
                        f"SELECT entity_id, attr, value_json,"
                        f" provenance_id FROM fact WHERE entity_id IN"
                        f" ({qm}) AND attr IN ('amount_subtotal',"
                        f" 'tax_amount', 'amount_total')"
                        f" AND status='current'", ch):
                    facts.setdefault(r["entity_id"], {})[r["attr"]] = \
                        (r["value_json"], r["provenance_id"])
            tol = Decimal("0.005")
            mism, incomplete = [], []
            for eid in ids:
                f3 = facts.get(eid, {})
                if len(f3) < 3:
                    incomplete.append(name_of.get(eid, str(eid)))
                    continue
                vals, bad = {}, False
                for a, (vj, pid) in f3.items():
                    d = _dec(vj)
                    if d is None:
                        bad = True
                    vals[a] = d
                    if isinstance(pid, int):
                        ev.add(pid)
                if bad:
                    incomplete.append(name_of.get(eid, str(eid)))
                    continue
                delta = (vals["amount_subtotal"] + vals["tax_amount"]
                         - vals["amount_total"])
                if abs(delta) > tol:
                    mism.append({
                        "invoice_no": name_of.get(eid, str(eid)),
                        "subtotal": str(vals["amount_subtotal"]),
                        "tax": str(vals["tax_amount"]),
                        "total": str(vals["amount_total"]),
                        "subtotal_plus_tax_minus_total": str(delta)})
            res["value_consistency"] = {
                "checked": len(ids), "mismatches": len(mism),
                "mismatch_sample": mism[:MAX_LIST_ITEMS],
                "truncated": len(mism) > MAX_LIST_ITEMS,
                "incomplete_amount_facts": {
                    "count": len(incomplete),
                    "sample": incomplete[:MAX_LIST_ITEMS]},
                "tolerance": "0.005",
                "meaning": "arithmetic consistency of what the invoice"
                           " document states, not a claim the invoice is"
                           " wrong (restatements may be legitimate)"}
        res["scope"] = {"customer": customer_id,
                        "period_from": date_from, "period_to": date_to,
                        "invoices_in_scope": len(inv_ids),
                        "orders_in_scope": len(order_ids)}
        res["method"] = ("set differences over verified INVOICE_FOR_ORDER"
                         " links; Decimal consistency checks")
        return {"status": "ok", "data": res, "limitations": limitations,
                "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}
    if m.special == "inventory_valuation":
        rows = con.execute(
            "SELECT p.canonical_key AS pkey, q.value_json AS qty_json,"
            " q.provenance_id AS qprov, pc.value_json AS cost,"
            " pc.provenance_id AS cost_prov"
            " FROM relationship ri"
            " JOIN entity p ON p.id=ri.dst_entity AND p.etype='Product'"
            " JOIN fact q ON q.entity_id=ri.src_entity"
            "   AND q.attr='quantity_available' AND q.status='current'"
            " LEFT JOIN fact pc ON pc.entity_id=p.id AND pc.attr='unit_cost'"
            "   AND pc.status='current'"
            " WHERE ri.rel_type='INVENTORY_OF' AND ri.status='verified'"
            " AND ri.enterprise_id=?", (ent,)).fetchall()
        per_product: dict[str, dict] = {}
        for r in rows:
            p = per_product.setdefault(
                r["pkey"], {"qty": Decimal("0"), "cost": None,
                            "ev": set()})
            q = _dec(r["qty_json"])
            if q is not None:
                p["qty"] += q
            if isinstance(r["qprov"], int):
                p["ev"].add(r["qprov"])
            if r["cost"] is not None and p["cost"] is None:
                p["cost"] = _dec(r["cost"])
                if isinstance(r["cost_prov"], int):
                    p["ev"].add(r["cost_prov"])
        total = Decimal("0")
        valued = 0
        unvalued = []
        ev = set()
        for pkey, p in per_product.items():
            if p["cost"] is None:
                unvalued.append(pkey)
                continue
            total += p["qty"] * p["cost"]
            valued += 1
            ev |= p["ev"]
        total_products = len(per_product)
        limitations.append(
            f"coverage: {valued}/{total_products} products valued; "
            "unvalued products are NOT assumed zero")
        return {"status": "ok", "data": {
            "metric": m.name, "value": str(total), "unit": m.unit,
            "products_valued": valued, "products_total": total_products,
            "unvalued_sample": sorted(unvalued)[:MAX_LIST_ITEMS],
            "method": "SUM(quantity_available * unit_cost) per product "
                      "where both known (Decimal)"},
            "limitations": limitations,
            "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}

    # generic path
    if (date_from or date_to) and not m.date_attr:
        raise MetricError(
            f"metric {m.name!r} has no governed date attribute; period "
            f"filtering REFUSED (never approximate a business period with "
            f"ingestion time). Reason: {m.limitations[0] if m.limitations else 'n/a'}")
    if group_by == "currency":
        # CD5-002: currency boundaries. Sums NEVER cross currencies; the
        # undeclared bucket is reported as-is (never assumed MXN/USD).
        if m.unit != "currency":
            raise MetricError(
                f"metric {m.name!r} is not a monetary metric;"
                " group_by='currency' refused")
        rows = _base_rows(con, ent, m, date_from, date_to, None,
                          customer_id=customer_id)
        buckets: dict[str, dict] = {}
        ev = set()
        skipped = 0
        for r in rows:
            key = r["val_ccy"] or "(currency undeclared in source)"
            b = buckets.setdefault(
                key, {"total": Decimal("0"), "count": 0, "skipped": 0})
            v = _dec(r["val"])
            if v is None:
                b["skipped"] += 1
                skipped += 1
                continue
            b["total"] += v
            b["count"] += 1
            if isinstance(r["val_prov"], int):
                ev.add(r["val_prov"])
        items = sorted(
            ({"group": k, "value": str(b["total"]), "count": b["count"],
              "skipped_nonnumeric": b["skipped"]}
             for k, b in buckets.items()),
            key=lambda x: (Decimal(x["value"]), x["group"]), reverse=True)
        truncated = False
        if top_n:
            if top_n < 1 or top_n > 100:
                raise MetricError("top_n must be 1..100")
            truncated = len(items) > top_n
            items = items[:top_n]
        grand = sum((b["total"] for b in buckets.values()), Decimal("0"))
        n = sum(b["count"] for b in buckets.values())
        data = {"metric": m.name, "unit": m.unit, "formula": m.formula,
                "method": ("per-currency Decimal bucketing over DISTINCT"
                           " entity values"),
                "groups": items,
                "groups_total_before_topn": len(buckets),
                "truncated": truncated,
                "total": str(grand), "count": n,
                "currency_policy": (
                    "each bucket sums exactly one currency (or the"
                    " explicit undeclared state); buckets are never"
                    " combined across currencies")}
        if skipped:
            data["skipped_nonnumeric"] = skipped
        if date_from or date_to:
            data["period"] = {"from": date_from, "to": date_to,
                              "date_attr_used": m.date_attr}
        lim = list(limitations)
        if any(k.startswith("(currency undeclared") for k in buckets):
            lim.append("a currency-undeclared bucket exists: it reflects "
                       "the source state (no currency tag on those facts), "
                       "not a currency claim")
        return ({"status": "ok" if n else "no_data", "data": data,
                 "limitations": lim,
                 "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]})
    rows = _base_rows(con, ent, m, date_from, date_to, group_by,
                      customer_id=customer_id)
    total, count, skipped, per_group, ev = _aggregate(
        rows, group_field="gkey" if group_by and group_by != "none"
        else "_none")
    data: dict = {"metric": m.name, "unit": m.unit,
                  "formula": m.formula}
    if group_by and group_by != "none":
        items = [{"group": k, "value": str(v["total"]), "count": v["count"],
                  "skipped_nonnumeric": v["skipped"]}
                 for k, v in per_group.items()]
        items.sort(key=lambda x: (Decimal(x["value"]), x["group"]),
                   reverse=True)
        truncated = False
        if top_n:
            if top_n < 1 or top_n > 100:
                raise MetricError("top_n must be 1..100")
            truncated = len(items) > top_n
            items = items[:top_n]
        # CD3-007: enrich surviving groups with entity identity so the
        # rows are consumable downstream (and readable by humans). A
        # canonical_key hash is an internal key; consumers of a
        # grouped metric need the entity id and the SOURCE identifier
        # to continue the investigation (bounded iteration over top-N
        # results). Additive fields; hashes unchanged.
        _enrich_groups(con, ent, items)
        data["groups"] = items
        data["groups_total_before_topn"] = len(per_group)
        data["truncated"] = truncated
        data["total"] = str(total)
        data["count"] = count
    else:
        data["total"] = str(total)
        data["count"] = count
    if skipped:
        data["skipped_nonnumeric"] = skipped
    if date_from or date_to:
        data["period"] = {"from": date_from, "to": date_to,
                          "date_attr_used": m.date_attr}
    if count == 0:
        return {"status": "no_data", "data": data,
                "limitations": limitations + [
                    "no records matched the governed scope; absence is a "
                    "complete answer, never zero"],
                "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}
    return {"status": "ok", "data": data, "limitations": limitations,
            "evidence_ids": sorted(ev)[:MAX_EVIDENCE_IDS]}


def compare(con, ent: str, metric: str, *, a_from: str, a_to: str,
            b_from: str, b_to: str) -> dict:
    """Period-over-period comparison of one comparable metric."""
    m = METRICS.get(metric)
    if m is None:
        raise MetricError(f"unknown metric {metric!r}")
    if not m.comparable:
        raise MetricError(
            f"metric {metric!r} is not comparable across periods "
            f"(no governed period semantics)")
    a = compute(con, ent, metric, date_from=a_from, date_to=a_to)
    b = compute(con, ent, metric, date_from=b_from, date_to=b_to)
    va = Decimal(a["data"].get("total", "0"))
    vb = Decimal(b["data"].get("total", "0"))
    delta = va - vb
    out = {"metric": metric, "period_a": {"from": a_from, "to": a_to},
           "period_b": {"from": b_from, "to": b_to},
           "value_a": str(va), "value_b": str(vb), "delta": str(delta),
           "direction": ("increase" if delta > 0 else
                         "decrease" if delta < 0 else "no change")}
    lim = list(a["limitations"]) + list(b["limitations"])
    if b["status"] == "no_data" or a["status"] == "no_data":
        lim.append("one period had zero matching records; delta is against "
                   "an empty base, percent not reported")
        out["percent_change"] = None
    elif vb == 0:
        lim.append("zero baseline: percent_change undefined")
        out["percent_change"] = None
    else:
        out["percent_change"] = str((delta / vb) * Decimal("100"))
    out["method"] = "Decimal difference over independently scoped periods"
    ev = sorted(set(a["evidence_ids"]) | set(b["evidence_ids"]))
    return {"status": "ok", "data": out,
            "limitations": sorted(set(lim)),
            "evidence_ids": ev[:MAX_EVIDENCE_IDS]}


# ---------------------------------------------------------------------------
# Dependency snapshot for analytical memory (CD3-003)
# ---------------------------------------------------------------------------

# Additional fact surfaces read by special metric computations beyond the
# metric's own (etype, value_attr, date_attr). Anything not listed is
# covered by the conservative whole-graph relationship digest.
_SPECIAL_READS = {
    "avg_order_value": [("SalesOrder", "amount_total")],
    "inventory_valuation": [("InventoryRecord", "quantity_available"),
                            ("Product", "unit_cost")],
    "order_invoice_coverage": [("SalesOrder", "amount_total")],
    "orders_vs_invoiced": [("SalesOrder", "amount_total"),
                           ("SalesOrder", "order_date"),
                           ("Invoice", "amount_total"),
                           ("Invoice", "invoice_date")],
    "invoice_reconciliation": [("Invoice", "amount_total"),
                               ("Invoice", "amount_subtotal"),
                               ("Invoice", "tax_amount"),
                               ("Invoice", "invoice_date"),
                               ("SalesOrder", "order_date")],
}


def _sha(rows) -> str:
    h = hashlib.sha256()
    for r in rows:
        h.update("\x1f".join("" if v is None else str(v)
                             for v in r).encode("utf-8"))
        h.update(b"\x1e")
    return h.hexdigest()


def dependency_snapshot(con, ent: str, metric: str) -> dict:
    """Conservative snapshot of everything a metric computation reads.

    An analytical artifact may be reused iff this snapshot is unchanged.
    The model is deliberately OVER-approximating (any change to a read
    fact, to the entity set, or to ANY verified relationship
    invalidates): wrong-reuse is a governance failure, over-eager
    recomputation is merely extra work. Values are canonical keys, not
    internal row ids, so equivalent rebuilds hash identically.
    """
    m = METRICS.get(metric)
    if m is None:
        raise MetricError(f"unknown metric {metric!r}")
    surface = set()
    if m.etype and m.value_attr:
        surface.add((m.etype, m.value_attr))
    if m.etype and m.date_attr:
        surface.add((m.etype, m.date_attr))
    for pair in _SPECIAL_READS.get(metric, ()):
        surface.add(pair)
    fact_digests = {}
    for etype, attr in sorted(surface):
        rows = con.execute(
            "SELECT e.canonical_key, f.value_json FROM fact f"
            " JOIN entity e ON e.id=f.entity_id"
            " WHERE e.enterprise_id=? AND e.etype=? AND f.attr=?"
            "   AND f.status='current' ORDER BY 1,2",
            (ent, etype, attr)).fetchall()
        fact_digests[f"{etype}.{attr}"] = _sha(rows)
    ent_rows = con.execute(
        "SELECT canonical_key, status FROM entity"
        " WHERE enterprise_id=? ORDER BY 1,2", (ent,)).fetchall()
    rel_rows = con.execute(
        "SELECT r.rel_type, s.canonical_key, d.canonical_key"
        " FROM relationship r"
        " JOIN entity s ON s.id=r.src_entity"
        " JOIN entity d ON d.id=r.dst_entity"
        " WHERE r.enterprise_id=? AND r.status='verified'"
        " ORDER BY 1,2,3", (ent,)).fetchall()
    gen = con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]
    return {
        "metric": metric,
        "generation": gen,
        "entity_count": len(ent_rows),
        "entities_digest": _sha(ent_rows),
        "rel_digest": _sha(rel_rows),
        "fact_digests": fact_digests,
        "read_surface": [f"{e}.{a}" for e, a in sorted(surface)],
        "model": ("conservative: current facts on the read surface + all"
                  " verified relationships + entity set; over-approximated"
                  " by design (see docstring)"),
    }


def snapshot_equal(a: dict, b: dict) -> tuple[bool, list[str]]:
    """Compare two dependency_snapshot() dicts; returns
    (equal, reasons_for_each_difference)."""
    reasons: list[str] = []
    for key in ("generation", "entity_count", "entities_digest",
                "rel_digest"):
        if a.get(key) != b.get(key):
            reasons.append(f"{key} changed "
                           f"({a.get(key)!r} -> {b.get(key)!r})")
    fa, fb = a.get("fact_digests", {}), b.get("fact_digests", {})
    for k in sorted(set(fa) | set(fb)):
        if fa.get(k) != fb.get(k):
            reasons.append(f"fact surface {k} changed")
    return (not reasons), reasons
