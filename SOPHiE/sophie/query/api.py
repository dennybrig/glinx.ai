"""Deterministic, allowlisted query interface (SOP-010).

This is the surface EvA will consume. Rules of the house:
- NO arbitrary SQL. Every statement here is a fixed, parameterized query.
- Every response is JSON-serializable and carries provenance: knowledge
  generation, snapshot identity, discovery status and explicit limitations.
- Verified relationships, candidates, gaps, conflicts and missing data are
  reported as distinct states; absence is never silently zero.
- Static exports are never presented as live enterprise state: freshness()
  always names the source snapshot and its age/limits.
"""
from __future__ import annotations

import json

MAX_LIMIT = 1000
MAX_DEPTH = 3


class QueryError(Exception):
    pass


def _j(v, default=None):
    if v is None:
        return default
    try:
        return json.loads(v)
    except Exception:
        return v


def _evid(*ids):
    """De-duplicated, sorted list of non-null evidence/provenance ids.

    Record-level traceability (continuous development CD-02): view rows
    carry the evidence ids of the facts and relationships they were built
    from, so a downstream consumer (EvA) can cite and RE-VERIFY the
    specific records supporting each row, not just the operation.
    """
    out = sorted({i for i in ids if isinstance(i, int) and i > 0})
    return out


class QueryAPI:
    def __init__(self, store, enterprise_id: str):
        self.store = store
        self.ent = enterprise_id

    # ---------- envelope --------------------------------------------------
    def _env(self, operation, data, status="ok", limitations=None):
        return {"ok": status in ("ok", "no_data", "partial"),
                "operation": operation, "status": status,
                "data": data,
                "limitations": list(limitations or []),
                "provenance": self._provenance()}

    def _provenance(self) -> dict:
        cur = self.store.con.execute(
            "SELECT generation, stats_json FROM knowledge_generation"
            " WHERE stage='build' AND status='committed'"
            " ORDER BY generation DESC LIMIT 1").fetchone()
        if cur is None:
            return {"generation": None, "snapshot": None}
        stats = _j(cur["stats_json"], {}) or {}
        snap = None
        if stats.get("snapshot_id"):
            row = self.store.con.execute(
                "SELECT * FROM source_snapshot WHERE id=?",
                (stats["snapshot_id"],)).fetchone()
            if row:
                snap = {"id": row["id"], "kind": row["kind"],
                        "eddie_scan_id": row["eddie_scan_id"],
                        "inventory_revision": row["inventory_revision"],
                        "discovery_status": row["discovery_status"],
                        "unresolved_errors": row["unresolved_errors"],
                        "taken_at": row["taken_at"],
                        "corpus_digest": row["corpus_digest"]}
        return {"generation": cur["generation"], "snapshot": snap}

    def _snapshot_limitations(self) -> list[str]:
        p = self._provenance()
        snap = p.get("snapshot")
        out = []
        if snap is None:
            return out
        out.append(f"data source is a static EDDiE export "
                   f"(scan {snap['eddie_scan_id']}, taken {snap['taken_at']});"
                   " it is NOT live enterprise state")
        if snap["discovery_status"] != "completed":
            out.append(f"discovery was {snap['discovery_status']} "
                       f"({snap['unresolved_errors']} unresolved errors);"
                       " coverage is bounded accordingly")
        if snap["kind"] == "partial":
            out.append("snapshot kind=partial: absence of a record is not"
                       " evidence of deletion")
        return out

    def _resolve_entity(self, entity_id: int) -> int | None:
        """Follow merged_into chains WITHIN this enterprise only. Returns
        None when the entity is not visible to this enterprise — cross-
        enterprise existence is never disclosed (no 'not found in other
        tenant' oracle)."""
        seen, cur_id = set(), entity_id
        while True:
            if cur_id in seen:
                raise QueryError("merge cycle")
            seen.add(cur_id)
            row = self.store.con.execute(
                "SELECT status, merged_into FROM entity"
                " WHERE id=? AND enterprise_id=?",
                (cur_id, self.ent)).fetchone()
            if row is None:
                return None
            if row["status"] == "merged_into" and row["merged_into"]:
                cur_id = row["merged_into"]
                continue
            return cur_id

    # ---------- basic operations ------------------------------------------
    def capabilities(self) -> dict:
        return self._env("capabilities", {
            "engine": "sophie", "operations": [
                "list_entities", "get_entity", "resolve_source_identifier",
                "traverse", "evidence", "freshness", "coverage",
                "view_customer_orders", "view_product_inventory",
                "view_supplier_orders", "view_order_invoice_trace",
                "view_order_total", "view_unresolved_references"],
            "limits": {"max_limit": MAX_LIMIT, "max_depth": MAX_DEPTH},
            "contract": "sophie_tool_spec_v1",
            "arbitrary_sql": False})

    def list_entities(self, etype: str | None = None,
                      limit: int = 50, offset: int = 0) -> dict:
        limit, offset = _bounded(limit), _bounded(offset, lo=0)
        sql = ("SELECT id, etype, display_name, status FROM entity"
               " WHERE enterprise_id=?"
               + (" AND etype=?" if etype else "")
               + " ORDER BY etype, id LIMIT ? OFFSET ?")
        params = [self.ent] + ([etype] if etype else []) + [limit, offset]
        rows = self.store.con.execute(sql, params).fetchall()
        total = self.store.con.execute(
            "SELECT COUNT(*) FROM entity WHERE enterprise_id=?"
            + (" AND etype=?" if etype else ""),
            [self.ent] + ([etype] if etype else [])).fetchone()[0]
        return self._env("list_entities",
                         {"total": total,
                          "entities": [dict(r) for r in rows]},
                         "ok" if rows else "no_data")

    def get_entity(self, entity_id: int) -> dict:
        resolved = self._resolve_entity(entity_id)
        if resolved is None:
            return self._no_data("get_entity",
                                 "no such entity in this enterprise")
        row = self.store.con.execute(
            "SELECT id, etype, canonical_key, display_name, status,"
            " first_seen, updated_at FROM entity"
            " WHERE id=? AND enterprise_id=?",
            (resolved, self.ent)).fetchone()
        facts = self.store.con.execute(
            "SELECT attr, value_json, value_type, unit, currency, transform,"
            " value_status, generation FROM fact"
            " WHERE entity_id=? AND status='current' ORDER BY attr",
            (resolved,)).fetchall()
        conflicts = self.store.con.execute(
            "SELECT message FROM error_log WHERE error_type='fact_conflict'"
            " AND enterprise_id=? AND rel_path LIKE ?",
            (self.ent, f"entity:{resolved}:%")).fetchall()
        # CD-03: structured competing assertions (losing claims retained at
        # build time). Legacy fabrics without retained rows fall back to
        # the error-log messages.
        crow = self.store.con.execute(
            "SELECT attr, value_json, provenance_id, generation FROM fact"
            " WHERE entity_id=? AND status='conflicted'"
            " ORDER BY attr, id", (resolved,)).fetchall()
        conflicting = [{"attr": c["attr"], "value": _j(c["value_json"]),
                        "evidence_id": c["provenance_id"],
                        "generation": c["generation"],
                        "note": "competing assertion retained; the current "
                                "fact was selected by source order, not "
                                "proved truer"} for c in crow]
        if not conflicting and conflicts:
            conflicting = [{"attr": None, "value": None, "message": c["message"]}
                           for c in conflicts]
        history = self.store.con.execute(
            "SELECT COUNT(*) FROM fact WHERE entity_id=?"
            " AND status IN ('superseded','retracted')",
            (resolved,)).fetchone()[0]
        return self._env("get_entity", {
            "entity": dict(row),
            "requested_entity": entity_id,
            "resolved_via_merge": resolved != entity_id,
            "facts": [{"attr": f["attr"], "value": _j(f["value_json"]),
                       "value_type": f["value_type"], "unit": f["unit"],
                       "currency": f["currency"],
                       "normalization": f["transform"],
                       "value_status": f["value_status"],
                       "generation": f["generation"]} for f in facts],
            "conflicting_facts": conflicting,
            "superseded_or_retracted_facts": history},
            "ok", self._snapshot_limitations())

    def resolve_source_identifier(self, source_system: str, id_type: str,
                                  raw_value: str) -> dict:
        norm = " ".join(str(raw_value).split()).upper()
        row = self.store.con.execute(
            "SELECT a.entity_id, a.decision, e.status, e.merged_into FROM"
            " entity_alias a JOIN entity e ON a.entity_id=e.id"
            " WHERE a.enterprise_id=? AND a.source_system=? AND a.id_type=?"
            " AND a.normalized_value=? AND a.revoked_at IS NULL LIMIT 1",
            (self.ent, source_system, id_type, norm)).fetchone()
        if not row:
            return self._env("resolve_source_identifier",
                             {"canonical_entity_id": None}, "no_data",
                             ["identifier not registered; no entity invented"])
        resolved = self._resolve_entity(row["entity_id"])
        if resolved is None:
            return self._no_data("resolve_source_identifier",
                                 "alias points to an invisible entity")
        return self._env("resolve_source_identifier",
                         {"canonical_entity_id": resolved,
                          "source_decision": row["decision"],
                          "resolved_via_merge": resolved != row["entity_id"]})

    def traverse(self, entity_id: int, direction: str = "both",
                 rel_types: list[str] | None = None, depth: int = 1,
                 limit: int = 200, include_candidates: bool = False) -> dict:
        if direction not in ("in", "out", "both"):
            raise QueryError("direction must be in|out|both")
        depth = min(int(depth), MAX_DEPTH)
        limit = _bounded(limit)
        resolved = self._resolve_entity(entity_id)
        if resolved is None:
            return self._no_data("traverse",
                                 "no such entity in this enterprise")
        statuses = ["verified"] + (["candidate"] if include_candidates else [])
        nodes: dict[int, dict] = {resolved: self._node(resolved)}
        edges: list[dict] = []
        frontier = {resolved}
        for d in range(depth):
            if not frontier or len(edges) >= limit:
                break
            nxt = set()
            for rid in frontier:
                for e in self._edges(rid, direction, statuses, rel_types):
                    if len(edges) >= limit:
                        break
                    if e["id"] in {x["id"] for x in edges}:
                        continue
                    edges.append(e)
                    other = e["dst_entity"] if e["src_entity"] == rid \
                        else e["src_entity"]
                    if other not in nodes:
                        nodes[other] = self._node(other)
                    nxt.add(other)
            frontier = nxt
        return self._env("traverse", {
            "root": resolved, "depth": depth,
            "nodes": list(nodes.values()), "edges": edges,
            "truncated": len(edges) >= limit,
            "edge_statuses": statuses},
            "ok" if edges else "no_data",
            ["only relationships with record-level evidence (verified)"
             + (" + candidates" if include_candidates else "")
             + " are traversed; gaps are reported by view_unresolved_references"]
            + self._snapshot_limitations())

    def _node(self, eid: int) -> dict:
        r = self.store.con.execute(
            "SELECT id, etype, display_name, status FROM entity WHERE id=?",
            (eid,)).fetchone()
        return dict(r)

    def _edges(self, eid: int, direction: str, statuses: list[str],
               rel_types) -> list:
        ph = ",".join("?" * len(statuses))
        cond = {"out": "r.src_entity=?", "in": "r.dst_entity=?",
                "both": "(r.src_entity=? OR r.dst_entity=?)"}[direction]
        sql = (f"SELECT r.id, r.rel_type, r.src_entity, r.dst_entity,"
               f" r.status, r.method, r.generation, r.evidence_id,"
               f" r.dataset_ref, r.record_ref FROM relationship r"
               f" WHERE r.enterprise_id=? AND {cond} AND r.status IN ({ph})")
        # SOPHiE-BUG-001 fix: direction='both' carries TWO entity
        # placeholders (src OR dst) and must bind the id twice. The
        # original bound it once, so every 'both' traversal raised
        # sqlite3.ProgrammingError (placeholder/binding mismatch).
        eids = [eid, eid] if direction == "both" else [eid]
        params: list = [self.ent, *eids] + statuses
        if rel_types:
            sql += f" AND r.rel_type IN ({','.join('?' * len(rel_types))})"
            params += list(rel_types)
        return [dict(r) for r in self.store.con.execute(sql, params)]

    def evidence(self, evidence_id: int) -> dict:
        # enterprise scoping: evidence linked to a dataset must belong to
        # this enterprise's snapshots; unlinked (derived) rows carry no
        # tenant raw material and remain readable.
        row = self.store.con.execute(
            "SELECT e.*, d.snapshot_id, s.enterprise_id FROM evidence e"
            " LEFT JOIN dataset d ON e.dataset_id=d.id"
            " LEFT JOIN source_snapshot s ON d.snapshot_id=s.id"
            " WHERE e.id=? AND (s.enterprise_id IS NULL OR s.enterprise_id=?)",
            (evidence_id, self.ent)).fetchone()
        if not row:
            return self._env("evidence", None, "no_data")
        return self._env("evidence", dict(row))

    def freshness(self) -> dict:
        return self._env("freshness", self._provenance(),
                         "ok", self._snapshot_limitations())

    def coverage(self) -> dict:
        rows = self.store.con.execute(
            "SELECT c.stage, d.rel_path, c.status, c.observed, c.extracted,"
            " c.rejected, c.skipped, c.reasons_json FROM coverage c"
            " JOIN dataset d ON c.dataset_id=d.id"
            " ORDER BY c.stage, d.rel_path LIMIT ?", (MAX_LIMIT,)).fetchall()
        return self._env("coverage", {"rows": [dict(r) for r in rows]},
                         "ok" if rows else "no_data")

    # ---------- predefined business views (SOP-014) ------------------------
    def _alias_lookup(self, etype: str, raw_id: str,
                      system: str = "ERP-CSV") -> int | None:
        id_type = f"{etype}:ERP"
        row = self.store.con.execute(
            "SELECT entity_id FROM entity_alias WHERE enterprise_id=?"
            " AND source_system=? AND id_type=? AND normalized_value=?"
            " AND revoked_at IS NULL AND decision='confirmed'",
            (self.ent, system, id_type,
             " ".join(str(raw_id).split()).upper())).fetchone()
        return row["entity_id"] if row else None

    def _no_data(self, op, reason):
        return self._env(op, None, "no_data",
                         [reason, "no entity or value was invented"])

    def view_customer_orders(self, customer_id: str) -> dict:
        op = "view_customer_orders"
        cust = self._alias_lookup("Customer", customer_id)
        if cust is None:
            return self._no_data(op, f"customer {customer_id!r} not known")
        orders = self.store.con.execute(
            "SELECT e.id, e.display_name, f.value_json AS total,"
            " f2.value_json AS order_date,"
            " r.evidence_id AS rel_ev, f.provenance_id AS tot_prov,"
            " f2.provenance_id AS date_prov FROM relationship r"
            " JOIN entity e ON e.id=r.src_entity"
            " LEFT JOIN fact f ON f.entity_id=e.id AND f.attr='amount_total'"
            " AND f.status='current'"
            " LEFT JOIN fact f2 ON f2.entity_id=e.id"
            " AND f2.attr='order_date' AND f2.status='current'"
            " WHERE r.enterprise_id=? AND r.rel_type='PLACED'"
            " AND r.dst_entity=? AND r.status='verified' ORDER BY e.id",
            (self.ent, cust)).fetchall()
        out = []
        for o in orders:
            lines = self.store.con.execute(
                "SELECT l.id, p.display_name AS product, l.display_name,"
                " fq.value_json AS qty, cl.evidence_id AS line_ev,"
                " fq.provenance_id AS qty_prov FROM relationship cl"
                " JOIN entity l ON l.id=cl.dst_entity"
                " LEFT JOIN relationship rp ON rp.src_entity=l.id"
                " AND rp.rel_type='REFERENCES_PRODUCT' AND rp.status='verified'"
                " LEFT JOIN entity p ON p.id=rp.dst_entity"
                " LEFT JOIN fact fq ON fq.entity_id=l.id AND fq.attr='quantity'"
                " AND fq.status='current'"
                " WHERE cl.src_entity=? AND cl.rel_type='CONTAINS_LINE'"
                " AND cl.status='verified'", (o["id"],)).fetchall()
            invoices = self.store.con.execute(
                "SELECT i.display_name FROM relationship ir"
                " JOIN entity i ON i.id=ir.src_entity"
                " WHERE ir.dst_entity=? AND ir.rel_type='INVOICE_FOR_ORDER'"
                " AND ir.status='verified'", (o["id"],)).fetchall()
            out.append({"sales_order_no": o["display_name"],
                        "order_date": _j(o["order_date"]),
                        "amount_total": _j(o["total"]),
                        "evidence_ids": _evid(
                            o["rel_ev"], o["tot_prov"], o["date_prov"],
                            *(l["line_ev"] for l in lines),
                            *(l["qty_prov"] for l in lines)),
                        "lines": [{"product": l["product"],
                                   "quantity": _j(l["qty"])} for l in lines],
                        "invoices": [i["display_name"] for i in invoices]})
        return self._env(op, {"customer_id": customer_id, "orders": out},
                         "ok" if out else "no_data",
                         self._snapshot_limitations())

    def view_product_inventory(self, part_no: str) -> dict:
        op = "view_product_inventory"
        prod = self._alias_lookup("Product", part_no)
        if prod is None:
            return self._no_data(op, f"product {part_no!r} not known")
        inv = self.store.con.execute(
            "SELECT w.display_name AS warehouse, fq.value_json AS qty,"
            " r.evidence_id AS of_ev, ra.evidence_id AS at_ev,"
            " fq.provenance_id AS qty_prov FROM"
            " relationship r JOIN entity ir ON ir.id=r.src_entity"
            " JOIN relationship ra ON ra.src_entity=ir.id"
            " AND ra.rel_type='INVENTORY_AT' AND ra.status='verified'"
            " JOIN entity w ON w.id=ra.dst_entity"
            " LEFT JOIN fact fq ON fq.entity_id=ir.id"
            " AND fq.attr='quantity_available' AND fq.status='current'"
            " WHERE r.dst_entity=? AND r.rel_type='INVENTORY_OF'"
            " AND r.status='verified'", (prod,)).fetchall()
        suppliers = self.store.con.execute(
            "SELECT DISTINCT s.display_name FROM relationship r"
            " JOIN entity s ON s.id=r.src_entity"
            " WHERE r.dst_entity=? AND r.rel_type='SUPPLIER_PROVIDES'"
            " AND r.status='verified'", (prod,)).fetchall()
        return self._env(op, {
            "part_no": part_no,
            "inventory": [{"warehouse": i["warehouse"],
                           "quantity_available": _j(i["qty"]),
                           "evidence_ids": _evid(i["of_ev"], i["at_ev"],
                                                 i["qty_prov"])}
                          for i in inv],
            "suppliers": [s["display_name"] for s in suppliers]},
            "ok" if (inv or suppliers) else "no_data",
            self._snapshot_limitations())

    def view_supplier_orders(self, supplier_id: str) -> dict:
        op = "view_supplier_orders"
        sup = self._alias_lookup("Supplier", supplier_id)
        if sup is None:
            return self._no_data(op, f"supplier {supplier_id!r} not known")
        orders = self.store.con.execute(
            "SELECT p.display_name, f.value_json AS total,"
            " r.evidence_id AS rel_ev, f.provenance_id AS tot_prov FROM"
            " relationship r JOIN entity p ON p.id=r.src_entity"
            " LEFT JOIN fact f ON f.entity_id=p.id AND f.attr='amount_total'"
            " AND f.status='current'"
            " WHERE r.dst_entity=? AND r.rel_type='PO_PLACED_WITH'"
            " AND r.status='verified' ORDER BY p.id", (sup,)).fetchall()
        return self._env(op, {"supplier_id": supplier_id,
                              "purchase_orders": [
                                  {"po_no": o["display_name"],
                                   "amount_total": _j(o["total"]),
                                   "evidence_ids": _evid(o["rel_ev"],
                                                         o["tot_prov"])}
                                  for o in orders]},
                         "ok" if orders else "no_data",
                         self._snapshot_limitations())

    def view_order_invoice_trace(self, sales_order_no: str) -> dict:
        op = "view_order_invoice_trace"
        so = self._alias_lookup("SalesOrder", sales_order_no)
        if so is None:
            return self._no_data(op, f"sales order {sales_order_no!r} not"
                                     " known; nothing was assumed")
        inv = self.store.con.execute(
            "SELECT i.display_name, f.value_json AS total,"
            " r.evidence_id AS rel_ev, f.provenance_id AS tot_prov"
            " FROM relationship r"
            " JOIN entity i ON i.id=r.src_entity"
            " LEFT JOIN fact f ON f.entity_id=i.id AND f.attr='amount_total'"
            " AND f.status='current'"
            " WHERE r.dst_entity=? AND r.rel_type='INVOICE_FOR_ORDER'"
            " AND r.status='verified'", (so,)).fetchall()
        return self._env(op, {"sales_order_no": sales_order_no,
                              "invoices": [
                                  {"invoice_no": i["display_name"],
                                   "total": _j(i["total"]),
                                   "evidence_ids": _evid(i["rel_ev"],
                                                         i["tot_prov"])}
                                  for i in inv]},
                         "ok" if inv else "no_data",
                         ([] if inv else
                          ["no invoice linked by record-level identifier;"
                           " absence reported, not inferred"])
                         + self._snapshot_limitations())

    def view_order_total(self, sales_order_no: str) -> dict:
        """Recomputes the order total from line quantities and amounts
        using Decimal arithmetic; compares against the header value."""
        from decimal import Decimal
        op = "view_order_total"
        so = self._alias_lookup("SalesOrder", sales_order_no)
        if so is None:
            return self._no_data(op, f"sales order {sales_order_no!r} not known")
        lines = self.store.con.execute(
            "SELECT fq.value_json AS qty, fa.value_json AS amount,"
            " cl.evidence_id AS line_ev, fq.provenance_id AS qty_prov,"
            " fa.provenance_id AS amt_prov FROM"
            " relationship cl JOIN fact fq ON fq.entity_id=cl.dst_entity"
            " AND fq.attr='quantity' AND fq.status='current'"
            " LEFT JOIN fact fa ON fa.entity_id=cl.dst_entity"
            " AND fa.attr='amount_total' AND fa.status='current'"
            " WHERE cl.src_entity=? AND cl.rel_type='CONTAINS_LINE'"
            " AND cl.status='verified'", (so,)).fetchall()
        total = Decimal("0")
        method_bits = []
        for l in lines:
            if l["amount"] is None:
                method_bits.append("line without amount (NOT counted)")
                continue
            amt = Decimal(json.loads(l["amount"]))
            total += amt
            method_bits.append(f"+ {amt}")
        header = self.store.con.execute(
            "SELECT value_json, provenance_id FROM fact WHERE entity_id=?"
            " AND attr='amount_total' AND status='current'",
            (so,)).fetchone()
        header_v = Decimal(json.loads(header["value_json"])) if header \
            and header["value_json"] not in (None, "null") else None
        return self._env(op, {
            "sales_order_no": sales_order_no,
            "recomputed_total": str(total),
            "header_total": str(header_v) if header_v is not None else None,
            "matches_header": (header_v == total) if header_v is not None
            else None,
            "evidence_ids": _evid(
                header["provenance_id"] if header else None,
                *(l["line_ev"] for l in lines),
                *(l["qty_prov"] for l in lines),
                *(l["amt_prov"] for l in lines)),
            "calculation": "sum of line amount_total (Decimal): "
                           + " ".join(method_bits)},
            "ok" if lines else "no_data", self._snapshot_limitations())

    def view_unresolved_references(self, limit: int = 100) -> dict:
        limit = _bounded(limit)
        gaps = self.store.con.execute(
            "SELECT substr(message,1,instr(message,' id ')-1) AS target_type,"
            " COUNT(*) AS n FROM error_log"
            " WHERE error_type='reference_gap' AND enterprise_id=?"
            " GROUP BY target_type", (self.ent,)).fetchall()
        samples = self.store.con.execute(
            "SELECT rel_path, record_no, message FROM error_log"
            " WHERE error_type='reference_gap' AND enterprise_id=?"
            " ORDER BY id LIMIT ?", (self.ent, limit)).fetchall()
        conflicts = self.store.con.execute(
            "SELECT COUNT(*) n FROM error_log WHERE error_type"
            "='fact_conflict' AND enterprise_id=?",
            (self.ent,)).fetchone()["n"]
        return self._env("view_unresolved_references", {
            "gaps_by_target_type": {g["target_type"]: g["n"] for g in gaps},
            "conflicted_attributes": conflicts,
            "samples": [dict(s) for s in samples]},
            "ok", ["gaps mean: a record referenced an identifier with no"
                   " matching entity; no entity was invented"])


def _bounded(v: int, lo: int = 1, hi: int = MAX_LIMIT) -> int:
    v = int(v)
    if v < lo:
        raise QueryError(f"value {v} below minimum {lo}")
    return min(v, hi)
