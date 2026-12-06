"""Structured answer assembly (EVA-007).

Material claims carry evidence references; facts never outrank their
level (verified_fact / reported_assertion / candidate_relationship /
calculation). Absence, conflicts and limitations are always explicit.
"""
from __future__ import annotations

import time

from ..evidence.verify import pick_sample, verify_refs

CAP = 20


def _src_ref(op: str, execres, note: str) -> dict:
    return {"kind": "source", "op": op, "supports": note,
            "snapshot_id": None, "generation": None}


def _freshness_pack(fresh_env: dict) -> tuple[dict, int | None, str]:
    d = fresh_env.get("data") or {}
    snap = d.get("snapshot") or {}
    gen = d.get("generation")
    taken = snap.get("taken_at", "unknown")
    text = (f"static EDDiE export (scan {snap.get('eddie_scan_id')}, "
            f"taken {taken}); it is NOT live enterprise state")
    if snap.get("discovery_status") == "partial":
        text += ("; upstream discovery was PARTIAL "
                 f"({snap.get('unresolved_errors')} unresolved errors) — "
                 "coverage is bounded accordingly")
    return snap, gen, text


def build_answer(intent: str, args: dict, execres, fresh_env: dict,
                 provider: dict, usage=None, session_id: str | None = None,
                 question_digest: str | None = None,
                 locale: str = "en") -> dict:
    snap, gen, fresh_text = _freshness_pack(fresh_env)
    ans: dict = {
        "answer_status": "answered", "direct_answer": None,
        "facts": [], "entities": [], "calculations": [],
        "evidence_refs": [], "snapshot": snap, "generation": gen,
        "freshness": fresh_text, "coverage_notes": [], "conflicts": [],
        "missing": [], "limitations": [], "provider": provider,
        "usage": usage, "session_id": session_id,
        "audit": {"question_digest": question_digest,
                  "tool_calls": execres.tool_calls,
                  "duration_ms": execres.duration_ms},
        "intent": intent, "intent_args": args,
    }
    lim = ans["limitations"]
    lim.extend(execres.limitations)
    R = execres.results

    def core(step_id: str) -> dict:
        return R.get(step_id, {}).get("data") or {}

    if execres.errors:
        ans["answer_status"] = "error"
        ans["direct_answer"] = ("I could not fully execute the plan; no "
                                "partial guess is presented as an answer.")
        lim.extend(f"step {e}" for e in execres.errors)
        return _finalize(ans, execres)

    def nodata_answer(what: str, what_es: str):
        ans["answer_status"] = "no_data"
        if locale == "es":
            ans["direct_answer"] = (
                f"{what_es} No hay evidencia en la copia de datos "
                f"disponible (snapshot estático). La ausencia no prueba "
                "que no exista en la empresa; no inventaré valores.")
        else:
            ans["direct_answer"] = (
                f"{what} There is no supporting evidence in the available "
                "data snapshot (static export). Absence of evidence here "
                "does not prove absence in the enterprise; I will not "
                "invent values.")
        ans["missing"].append(f"no evidence in snapshot for: {what_es if locale=='es' else what}")
        return _finalize(ans, execres)

    if intent == "count_orders_for_customer":
        s2 = R.get("s2", {})
        if s2.get("status") == "no_data":
            return nodata_answer(
                f"No customer orders for {args['customer_id']} were found.",
                f"No se encontraron pedidos para {args['customer_id']}.")
        n = core("s4").get("value")
        ans["facts"].append({"claim": f"orders placed by {args['customer_id']}",
                             "value": n, "level": "calculation"})
        ans["entities"].append({"etype": "Customer",
                                "source_id": args["customer_id"],
                                "canonical_id": core("s1").get(
                                    "canonical_entity_id"),
                                "display": args["customer_id"]})
        if locale == "es":
            ans["direct_answer"] = (
                f"El cliente {args['customer_id']} registró {n} pedidos "
                "(ventas) en la copia disponible.")
        else:
            ans["direct_answer"] = (
                f"Customer {args['customer_id']} placed {n} sales orders "
                "in the available snapshot.")
        _attach_edge_evidence(ans, R.get("s3", {}),
                              f"order-placement edges for {args['customer_id']}")
    elif intent == "list_products_for_customer":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer("No orders found for this customer.",
                                 "No se encontraron pedidos de este cliente.")
        prods = core("s2").get("value") or []
        shown = prods[:CAP]
        ans["facts"].append({"claim": "distinct products purchased",
                             "value": shown, "level": "calculation"})
        extra = (f" ({len(prods) - len(shown)} more truncated)"
                 if len(prods) > CAP else "")
        ans["direct_answer"] = (
            (f"Productos comprados por {args['customer_id']}: "
             f"{', '.join(shown)}{extra}.") if locale == "es" else
            f"Products purchased by {args['customer_id']}: "
            f"{', '.join(shown)}{extra}.")
        if len(prods) > CAP:
            lim.append(f"list truncated to {CAP} items for display")
        ans["evidence_refs"].append(
            _src_ref("view_customer_orders", execres, "orders+lines"))
    elif intent == "total_order_value_for_customer":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer("No orders found for this customer.",
                                 "No se encontraron pedidos de este cliente.")
        tot = core("s2")
        ans["calculations"].append({"value": tot.get("value"),
                                    "method": tot.get("method"),
                                    "limitations": tot.get(
                                        "limitations", [])})
        lim.extend(tot.get("limitations", []))
        ans["facts"].append({
            "claim": "total ORDER VALUE (not revenue, not invoiced, not "
                     "outstanding)", "value": tot.get("value"),
            "level": "calculation"})
        ans["direct_answer"] = (
            (f"Valor total de pedidos del cliente {args['customer_id']}: "
             f"{tot.get('value')} "
             f"({tot.get('order_count')} pedidos, sin evidencia de "
             "moneda en la fuente).") if locale == "es" else
            f"Total order value for customer {args['customer_id']}: "
            f"{tot.get('value')} across {tot.get('order_count')} orders. "
            "This is ORDER VALUE — not revenue, invoiced value or "
            "outstanding balance.")
        ans["evidence_refs"].append(
            _src_ref("view_customer_orders", execres, "order totals"))
    elif intent == "order_total":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer(
                f"Sales order {args['sales_order_no']} was not found.",
                f"Pedido {args['sales_order_no']} no encontrado.")
        d = core("s1")
        ans["calculations"].append({"value": d.get("recomputed_total"),
                                    "method": d.get("calculation"),
                                    "limitations": []})
        if d.get("matches_header") is False:
            ans["conflicts"].append(
                f"line recompute {d.get('recomputed_total')} differs from "
                f"header total {d.get('header_total')}; BOTH values are "
                "reported and NEITHER is asserted as truth")
            lim.append("conflicting totals exist for this order; no "
                       "silent selection performed (EVA-009)")
        ans["direct_answer"] = (
            (f"Valor del pedido {d['sales_order_no']}: "
             f"{d.get('recomputed_total')}.") if locale == "es" else
            f"Sales order {d['sales_order_no']} totals "
            f"{d.get('recomputed_total')} (recomputed from line items).")
        ans["facts"].append({"claim": "order value recomputed from lines",
                             "value": d.get("recomputed_total"),
                             "level": "calculation"})
        ans["evidence_refs"].append(
            _src_ref("view_order_total", execres, "order lines + header"))
    elif intent == "purchase_orders_for_supplier":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer(
                f"No purchase orders for supplier {args['supplier_id']} "
                "in the snapshot.",
                f"Sin órdenes de compra para {args['supplier_id']}.")
        pos = core("s1").get("purchase_orders") or []
        shown = pos[:CAP]
        ans["facts"].append({"claim": "purchase orders (record-evidenced)",
                             "value": [_po_no(p) for p in shown],
                             "level": "verified_fact"})
        ans["direct_answer"] = (
            (f"El proveedor {args['supplier_id']} tiene {len(pos)} "
             f"órdenes de compra: {_join_ids(shown)}.") if locale == "es"
            else f"Supplier {args['supplier_id']} has {len(pos)} purchase "
                 f"orders: {_join_ids(shown)}.")
        ans["evidence_refs"].append(
            _src_ref("view_supplier_orders", execres, "PO records"))
    elif intent == "invoices_for_order":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            ans["answer_status"] = "no_data"
            ans["direct_answer"] = (
                ("No hay evidencia a nivel de registro que vincule una "
                 "factura con ese pedido. Esto describe el snapshot, no "
                 "afirma que no exista.") if locale == "es" else
                "No record-level identifier evidence links an invoice to "
                "that order in this snapshot. This describes the snapshot, "
                "not the enterprise; no association is inferred.")
            ans["missing"].append("invoice→order linkage evidence absent")
            return _finalize(ans, execres)
        invs = core("s1").get("invoices") or []
        ans["facts"].append({"claim": "invoices linked by identifier "
                                      "evidence", "value": invs,
                             "level": "verified_fact"})
        ans["direct_answer"] = (
            f"Facturas asociadas al pedido {args['sales_order_no']}: "
            f"{', '.join(map(str, invs))}." if locale == "es" else
            f"Invoices for order {args['sales_order_no']}: "
            f"{', '.join(map(str, invs))} (linked by actual invoice→"
            "sales-order identifier evidence, not inferred).")
        ans["evidence_refs"].append(
            _src_ref("view_order_invoice_trace", execres,
                     "identifier linkage"))
    elif intent in ("inventory_for_product", "suppliers_for_product"):
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer(
                f"No inventory/supplier records for product "
                f"{args['part_no']} in the snapshot.",
                f"Sin inventario registrado para {args['part_no']}.")
        d = core("s1")
        inv = d.get("inventory") or []
        sup = d.get("suppliers") or []
        ans["facts"].append({"claim": "warehouse quantities",
                             "value": inv, "level": "verified_fact"})
        ans["direct_answer"] = (
            f"Inventario de {args['part_no']}: "
            + ("; ".join(f"{i.get('warehouse')}={i.get('quantity_available')}"
                         for i in inv) or "sin registros") +
            (f". Proveedores: {', '.join(map(str, sup))}." if sup else
             ". Sin proveedor evidenciado (la ausencia no niega "
             "existencia).")) if locale == "es" else (
            f"Product {args['part_no']}: "
            + ("; ".join(f"{i.get('warehouse')}={i.get('quantity_available')}"
                         for i in inv) or "no inventory rows") +
            (f". Suppliers: {', '.join(map(str, sup))}." if sup else
             ". No evidenced supplier (absence is not a denial)."))
        if not sup:
            ans["missing"].append("supplier→product relationship not "
                                  "evidenced in snapshot")
        ans["evidence_refs"].append(
            _src_ref("view_product_inventory", execres,
                     "inventory records"))
    elif intent == "entity_profile":
        s1 = R.get("s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer("Entity not found in this enterprise.",
                                 "Entidad no encontrada en esta empresa.")
        d = core("s2")
        ent = d.get("entity") or {}
        facts = d.get("facts") or []
        confl = d.get("conflicting_facts") or []
        ans["entities"].append({"etype": ent.get("etype"),
                                "display": ent.get("display_name"),
                                "canonical_id": ent.get("id"),
                                "source_id": args["raw_value"]})
        for f in facts[:CAP]:
            ans["facts"].append({"claim": f["attr"], "value": f["value"],
                                 "level": "reported_assertion"})
        for c in confl[:CAP]:
            # CD-03: structured competing assertions carry value + own
            # evidence id (both sides citable). Legacy message-shaped
            # entries are still handled defensively.
            if isinstance(c, dict):
                ev_id = c.get("evidence_id")
                ans["conflicts"].append(
                    f"conflicting assertion on {c.get('attr')}: "
                    f"{c.get('value')!r} (competing claim retained with its "
                    "own provenance; the current value was selected by "
                    "source order, not proved truer)")
                if isinstance(ev_id, int):
                    ans["evidence_refs"].append(
                        {"kind": "evidence_id", "evidence_id": ev_id,
                         "supports": f"conflicting assertion on "
                                     f"{c.get('attr')}"})
            else:
                ans["conflicts"].append(str(c))
        ans["direct_answer"] = (
            f"{ent.get('etype')} '{ent.get('display_name')}' "
            f"(canonical id {ent.get('id')}): {len(facts)} current "
            f"attributes, {len(confl)} conflicting assertion(s).")
        _attach_edge_evidence(ans, R.get("s3", {}),
                              "verified relationships of this entity")
    elif intent == "unresolved_references":
        d = core("s1")
        gaps = d.get("gaps_by_target_type") or {}
        ans["facts"].append({"claim": "reference gaps by target type",
                             "value": gaps, "level": "verified_fact"})
        ans["direct_answer"] = (
            f"Registros con referencias sin resolver: {gaps}. Se "
            "mantuvieron como huecos honestos; nunca se inventaron "
            "entidades para unirlos.") if locale == "es" else (
            f"Records with unresolved references: {gaps}. These are kept "
            "as recorded gaps; no entities were invented to close them.")
        ans["limitations"].append(
            "unresolved references typically originate from corrupt or "
            "absent source identifiers (synthetic corpus injects them "
            "deliberately)")
        ans["evidence_refs"].append(
            _src_ref("view_unresolved_references", execres, "gap ledger"))
    elif intent == "conflicts_report":
        d = core("s1")
        n = d.get("conflicted_attributes")
        ans["facts"].append({"claim": "conflicted attributes (count)",
                             "value": n, "level": "verified_fact"})
        ans["direct_answer"] = (
            f"Hay {n} atributos con afirmaciones en conflicto. EvA no "
            "elige un valor 'verdadero'; los conflictos se reportan por "
            "entidad bajo consulta.") if locale == "es" else (
            f"There are {n} conflicted attributes. EvA does not pick a "
            "'true' value; conflicts are reported per entity on query "
            "(get_entity.conflicting_facts).")
        ans["limitations"].append(
            "the current SOPHiE view exposes the conflicts COUNT and "
            "gap samples; record-level competing assertions are visible "
            "via entity_profile (interface limitation documented in "
            "SECURITY/TOOL docs)")
    elif intent == "missing_information":
        gaps = core("s1").get("gaps_by_target_type") or {}
        rows = core("s2").get("rows") or []
        bad = [r for r in rows
               if r.get("status") in ("partial", "failed", "deferred",
                                      "skipped")]
        ans["missing"].append(f"reference gaps: {gaps}")
        for r in bad[:CAP]:
            ans["missing"].append(
                f"{r.get('stage')} {r.get('rel_path')}: {r.get('status')}"
                + (f" ({(r.get('reasons_json') or '')[:120]})"
                   if r.get("reasons_json") else ""))
        ans["direct_answer"] = (
            f"Información faltante: huecos de referencia {gaps}; "
            f"{len(bad)} datasets con ingesta parcial/fallida/diferida "
            "(detalle listado).") if locale == "es" else (
            f"Missing information: reference gaps {gaps}; {len(bad)} "
            "datasets with partial/failed/deferred ingestion (listed).")
        ans["coverage_notes"].extend(
            f"{r.get('rel_path')}: {r.get('status')}" for r in bad[:CAP])
    elif intent == "data_freshness":
        ans["direct_answer"] = ("Data freshness: " + fresh_text + ".")
        ans["limitations"].extend(
            (fresh_env or {}).get("limitations", []))
    elif intent == "data_coverage":
        rows = core("s1").get("rows") or []
        counts: dict[str, int] = {}
        for r in rows:
            counts[r.get("stage", "?")] = counts.get(
                r.get("stage", "?"), 0) + 1
        by_status: dict[str, int] = {}
        for r in rows:
            k = (r.get("stage"), r.get("status"))
            by_status[f"{k[0]}/{k[1]}"] = by_status.get(
                f"{k[0]}/{k[1]}", 0) + 1
        ans["facts"].append({"claim": "coverage rows",
                             "value": by_status, "level": "verified_fact"})
        ans["direct_answer"] = (
            f"Coverage: {len(rows)} stage/dataset rows "
            f"({', '.join(f'{k}: {v}' for k, v in sorted(by_status.items()))}).")
    elif intent == "capabilities":
        d = core("s1")
        ans["direct_answer"] = (
            f"I answer via the GLINX knowledge fabric; SOPHiE engine v"
            f"{d.get('engine')}, {len(d.get('operations') or [])} "
            "operations; arbitrary SQL: "
            f"{d.get('arbitrary_sql')}.")
    else:  # unknown intent reaching answer stage: abstain explicitly
        ans["answer_status"] = "abstain"
        ans["direct_answer"] = (
            "I do not have sufficient verified information to answer "
            "that question.")
    return _finalize(ans, execres)


def _po_no(p):
    if isinstance(p, dict):
        return (p.get("po_no")
                or p.get("purchase_order_no")
                or "?")
    return p


def _join_ids(items) -> str:
    return ", ".join(str(_po_no(i)) for i in items)


def _attach_edge_evidence(ans: dict, step_result: dict, supports: str):
    if not step_result:
        return
    edges = (step_result.get("data") or {}).get("edges") or []
    ids = [e["evidence_id"] for e in edges
           if isinstance(e.get("evidence_id"), int)]
    picked = pick_sample(ids)
    for eid in picked:
        ans["evidence_refs"].append({
            "kind": "evidence_id", "evidence_id": eid, "supports": supports,
            "verified": None})
    if len(ids) > len(picked):
        ans["limitations"].append(
            f"{len(ids)} record-level evidence rows exist; {len(picked)} "
            "sampled for verification (deterministic spread)")


def verify_answer_evidence(ans: dict, adapter) -> None:
    """Mark verified flags; a cited-but-missing evidence row is a defect:
    the answer is downgraded and the failure disclosed (never hidden)."""
    ans["evidence_refs"] = verify_refs(ans["evidence_refs"], adapter)
    failed = [r for r in ans["evidence_refs"]
              if r.get("verified") is False]
    if failed:
        ans["limitations"].append(
            f"{len(failed)} cited evidence rows could NOT be verified — "
            "answer downgraded")
        if ans["answer_status"] == "answered":
            ans["answer_status"] = "partial"
    elif ans["evidence_refs"] and not any(
            r.get("kind") == "evidence_id"
            for r in ans["evidence_refs"]):
        ans["limitations"].append(
            "this SOPHiE view does not expose per-record evidence ids; "
            "citations are operation-level source references (verified "
            "via the operation envelope, not re-fetched rows) — "
            "interface limitation documented in TOOL_INTERFACE.md")


def _harvest_row_evidence(ans: dict, execres) -> None:
    """CD-02 record-level traceability: SOPHiE view rows now carry
    evidence_ids (fact provenance + supporting relationship evidence).
    Harvest them as evidence_id-kind citations so
    verify_answer_evidence re-fetches and verifies the ACTUAL records
    behind the answer, not just the operation envelope. Sampled
    deterministically (disclosed) when large."""
    if ans.get("answer_status") in ("error", "abstain", "clarify"):
        return
    ids = set()

    def walk(x, depth=0):
        if depth > 8 or isinstance(x, (str, int, float, bool)):
            return
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "evidence_ids" and isinstance(v, list):
                    ids.update(i for i in v if isinstance(i, int))
                else:
                    walk(v, depth + 1)
        elif isinstance(x, list):
            for it in x[:200]:
                walk(it, depth + 1)

    for env in (getattr(execres, "results", None) or {}).values():
        if isinstance(env, dict):
            walk(env.get("data"))
    already = {r.get("evidence_id") for r in ans["evidence_refs"]
               if r.get("kind") == "evidence_id"}
    for i in pick_sample(sorted(ids - already)):
        ans["evidence_refs"].append(
            {"kind": "evidence_id", "evidence_id": i,
             "supports": "record-level provenance of the view rows "
                         "underlying this answer"})


def _finalize(ans: dict, execres) -> dict:
    if execres.no_data and ans["answer_status"] == "answered":
        # some component had no data but the core answered: disclose
        ans["limitations"].append(
            "part of the plan returned no_data; only evidenced parts are "
            "stated")
    _harvest_row_evidence(ans, execres)
    return ans
