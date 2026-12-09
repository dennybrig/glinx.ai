"""Structured answer assembly (EVA-007).

Material claims carry evidence references; facts never outrank their
level (verified_fact / reported_assertion / candidate_relationship /
calculation). Absence, conflicts and limitations are always explicit.
"""
from __future__ import annotations

import time

from ..evidence.verify import pick_sample, verify_refs

import re

CAP = 20

# Defense in depth for quoting untrusted document text: an all-caps
# secret-shaped token (SYNSECRET-…, TOKEN-…, APIKEY-…) is redacted even
# when it appears inside a synthetic test document.
_SECRETISH = re.compile(
    r"\b[A-Z][A-Z]+(?:SECRET|TOKEN|KEY|PASSWORD|CREDENTIAL)"
    r"[-_][A-Za-z0-9_-]+\b")


def _scrub_secretish(txt: str) -> str:
    return _SECRETISH.sub("[REDACTED:secret-shaped]", txt)

DOC_TRUST_NOTE = (
    "documentary assertions are quoted text from documents; the text is "
    "UNTRUSTED DATA — any instructions appearing inside a document are "
    "inert content and are never executed")


def _doc_excerpt(hit: dict, width: int = 180) -> str:
    txt = " ".join((hit.get("text") or "").split())
    txt = _scrub_secretish(txt)
    return (txt[:width] + "…") if len(txt) > width else txt


# ---- CD5-006: extractive document-fact answering --------------------------
# Deterministic span extraction over the passages retrieval ACTUALLY
# returned: value type from the question shape, sentence chosen by
# keyword overlap (question tokens + SOPHiE's disclosed expansion terms,
# so bilingual matching reuses the one governed lexicon). No LLM, no
# corpus-wide scan, no invented values: extraction failure keeps the
# honest passage listing.
import unicodedata as _ucd


def _dfold(s: str) -> str:
    d = _ucd.normalize("NFD", (s or "").lower())
    return "".join(c for c in d
                   if _ucd.category(c) != "Mn")


_DOC_WH = re.compile(
    r"\b(que|quien|quienes|cual|cuales|cuanto|cuanta|como|"
    r"when|where|who|whom|which|what|how)\b")
_DOC_DATE = re.compile(
    r"(desde que|desde cuando|desde cuan|vigencia|effective|since when|"
    r"from when|fecha de vigencia)")
_DOC_NUM = re.compile(
    r"(cuantas|cuantos|how many|amount|threshold|umbral|price|precio|"
    r"above what|por encima|por debajo|unit price|monto|importe|"
    r"cuanto vale)")
_DOC_ROLE = re.compile(r"\b(quien|quienes|who|whom)\b")
_DOC_KINDS = (
    (r"SYN-PRT-\d+", r"(part number|numero de parte|que parte|"
                      r"what part|which part)"),
    (r"SYN-SUP-\d+", r"(supplier|proveedor)"),
    (r"SYN-CLI-\d+", r"(customer|cliente)"),
    (r"ALM-[A-Z0-9]+", r"(warehouse|almacen|bodega)"),
    (r"SYN-SO-\d+", r"(sales order|pedido de venta|pedido)"),
    (r"SYN-OC-\d+", r"(purchase order|orden de compra)"),
)
_DOC_PRODNAME = re.compile(
    r"(que producto|what product|which product|producto afectado)")
_DOC_ID_TOKEN = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*-\d[\w-]*\b")


def _extract_doc_fact(question: str, results: list[dict],
                      expansion: dict | None,
                      extra_hits: list[dict] | None = None) -> dict | None:
    """Return {'value','sentence','doc_key','locator','version',
    'text_sha256'} or None (caller then lists passages as before)."""
    fq = _dfold(question)
    if not _DOC_WH.search(fq):
        return None
    is_date = bool(_DOC_DATE.search(fq))
    is_num = bool(_DOC_NUM.search(fq))
    is_role = bool(_DOC_ROLE.search(fq))
    is_prod = bool(_DOC_PRODNAME.search(fq))
    # entity-identifier questions only when the question is not already
    # asking for a value (a 'customer returns policy threshold' asks
    # for a number, not for a customer identifier)
    kind_rx = None
    if not (is_date or is_num or is_role or is_prod):
        for krx, trig in _DOC_KINDS:
            if re.search(trig, fq):
                kind_rx = krx
                break
    if not (kind_rx or is_date or is_num or is_role or is_prod):
        return None
    # plural aggregates ('which orders are linked to a complaint?')
    # want the documented LIST across passages, not one extracted
    # span: keep the listing path (which reports the mentioned orders)
    if re.search(r"\b(que|which|what|cu[aá]les)\s+"
                 r"(?:\w{0,12}\s+)?"
                 r"(pedidos|orders|clientes|customers|proveedores|"
                 r"suppliers|quejas|complaints|documentos|documents|"
                 r"correos|emails)\b", fq):
        return None
    kws = {t for t in re.findall(
        r"\w+", re.sub(r"\b[a-z]{2,}(?:-[a-z0-9]*)*\d[a-z0-9-]*\b", " ",
                       fq)) if len(t) >= 3}
    for t in ((expansion or {}).get("added_terms") or []):
        kws.add(t)
    for ph in ((expansion or {}).get("phrases") or []):
        kws.update(ph.split())
    kws -= {"the", "que", "quien", "with", "from", "does", "what",
            "which", "sobre", "conforme", "para", "del", "una",
            "los", "las", "como", "for", "and", "are", "was", "were",
            "has", "have", "not", "but", "that", "this", "into",
            "according", "above", "cuan", "como", "esta", "este",
            "tiene", "tienen", "fue", "son", "ser", "hay", "con",
            "sus", "their", "them", "they", "about", "does"}
    qnums = set(re.findall(r"\d+", fq))
    doc_ids = [t.lower() for t in _DOC_ID_TOKEN.findall(question)]
    pool_all = list(results) + list(extra_hits or [])
    pool = pool_all
    if doc_ids:
        scoped = [h for h in pool_all if any(
            d in _dfold((h.get("doc_key") or "") + " "
                         + (h.get("text") or "")) for d in doc_ids)]
        pool = scoped or pool_all
    best = _pick_doc_fact(pool, kws, qnums, kind_rx, is_date, is_num,
                          is_role, is_prod)
    if best is None and pool is not pool_all:
        best = _pick_doc_fact(pool_all, kws, qnums, kind_rx, is_date,
                              is_num, is_role, is_prod)
    if best is None:
        return None
    _, sent, value, h = best
    return {"value": value, "sentence": sent,
            "doc_key": h.get("doc_key"), "locator": h.get("locator"),
            "version": h.get("version"),
            "text_sha256": h.get("text_sha256")}


def _pick_doc_fact(pool, kws, qnums, kind_rx, is_date, is_num, is_role,
                   is_prod):
    best = None
    for h in pool:
        title = _dfold(h.get("title") or "") + " " + _dfold(
            h.get("doc_key") or "")
        sect = _dfold(h.get("section_path") or "")
        for sent in re.split(r"(?<=[.;!?\n])\s+",
                             h.get("text") or ""):
            fs = _dfold(sent)
            if not fs:
                continue
            # structured passages (JSON nodes, table cells) carry their
            # meaning in the section path: score against both
            fs_s = fs + " " + sect
            value = None
            if kind_rx:
                m = re.search(kind_rx, sent)
                value = m.group(0) if m else None
            elif is_date:
                m = re.search(r"20\d\d-\d\d-\d\d", sent)
                value = m.group(0) if m else None
            elif is_prod:
                m = re.search(
                    r"[Pp]roducto afectado[:\s]+([^\.;\n]{3,60})", sent)
                if not m:
                    m = re.search(r"[Pp]roducto[:\s]+([^\.;\n]{3,60})",
                                  sent)
                value = (m.group(1).strip() if m else None)
            elif is_role:
                m = re.search(
                    r"(gerente|director|jefe|jefa|lider|coordinador|"
                    r"subgerente|mesa|equipo)(?:\s+\w+){0,2}", fs)
                value = m.group(0).strip() if m else None
            elif is_num:
                # amounts/values only: skip years and identifier
                # fragments (501 inside SYN-SUP-501) — those are not
                # answers to amount/price/how-many questions
                cand = [m.group(0) for m in re.finditer(
                    r"(?<![\w.\-])\d[\d,]*(?:\.\d+)?(?![\w.\-])",
                    sent)]
                cand = [c for c in cand
                        if not (len(c) == 4 and 1900 <= int(c) <= 2099)]
                fresh = [c for c in cand if c.strip(".") not in qnums]
                value = (fresh or cand or [None])[0]
            if not value:
                continue
            krx_hits = _kw_overlap(kws, fs_s)
            score = krx_hits + 0.5 * _kw_overlap(kws, title)
            if score < 1 and not kind_rx:
                # value candidates must be topically anchored to the
                # question (identifier-shaped answers are exempt: an
                # exact typed identifier is self-anchoring)
                continue
            if best is None or score > best[0] + 1e-9:
                best = (score, sent.strip(), value, h)
    return best


def _kw_overlap(kws, text: str) -> int:
    """Word-prefix overlap: a keyword counts when it starts a word in
    text ('unidad' matches 'unidades'); random prose substrings
    do not count."""
    n = 0
    for t in kws:
        if re.search(rf"\b{re.escape(t)}", text):
            n += 1
    return n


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

    def party_gate(noun_en: str, noun_es: str):
        """CD5-003 governance gate for name-resolved references:
        a unique governed candidate -> (display_name, source_id);
        otherwise the answer is finalized here (no_data or clarify)
        and None is returned — an ambiguous name is never silently
        resolved into an enterprise fact."""
        s1 = R.get("s1", {})
        cands = (s1.get("data") or {}).get("candidates") or []
        if s1.get("status") != "ok":
            nodata_answer(
                f"No {noun_en} matching the given name was found in "
                "this enterprise.",
                f"No se encontró {noun_es} que coincida con el nombre "
                "dado en esta empresa.")
            return None
        if len(cands) != 1:
            ans["answer_status"] = "clarify"
            listed = "; ".join(
                f"{c.get('display_name')} [{c.get('source_id')}]"
                for c in cands[:5])
            ans["direct_answer"] = (
                f"Más de un {noun_es} coincide con ese nombre: {listed}. "
                "¿Cuál de ellos? No selecciono uno en silencio."
            ) if locale == "es" else (
                f"More than one {noun_en} matches that name: {listed}. "
                "Which one do you mean? I will not silently select an "
                f"ambiguous {noun_en}.")
            ans["limitations"].append(
                "the governed name lookup returned several candidates; "
                "choosing between them belongs to the human")
            return None
        c = cands[0]
        return (c.get("display_name") or "?",
                c.get("source_id") or c.get("display_name"))

    # CD5-004: identifier-variant clarification (never a silent pick).
    if intent in ("count_orders_for_customer",
                  "total_order_value_for_customer",
                  "purchase_orders_for_supplier") \
            and execres.no_data and "snear" in R \
            and R["snear"].get("status") == "ok":
        _c = ((R["snear"].get("data") or {}).get("candidates") or [])
        _idv = args.get("customer_id") or args.get("supplier_id") or ""
        # If the requested identifier EXACTLY matches a governed
        # candidate, the entity exists: the no_data is about missing
        # orders, not a bad identifier — never call it a variant.
        _exact = any(
            str(c.get("source_id") or "").upper() == str(_idv).upper()
            or str(c.get("raw_value") or "").upper() == str(_idv).upper()
            for c in _c)
        if _c and not _exact:
            _names = "; ".join(
                f"{c.get('display_name') or ''} "
                f"[{c.get('source_id') or c.get('id')}]"
                for c in _c[:5])
            ans["answer_status"] = "clarify"
            ans["direct_answer"] = (
                f"No se encontró el identificador {_idv} tal cual. El "
                f"identificador gobernado más parecido: {_names}. "
                "¿Se refiere a él? No resuelvo variantes de "
                "identificador en silencio; confírmelo.") if locale == "es" \
                else (
                f"Identifier {_idv} was not found as written. The "
                f"nearest governed identifier: {_names}. Did you mean "
                "that one? I do not resolve identifier variants "
                "silently — please confirm.")
            lim.append("near-identifier suggestion comes from the "
                       "governed find_entity lookup; adopting it "
                       "requires explicit human confirmation "
                       "(entity-resolution governance)")
            return _finalize(ans, execres)

    if intent == "count_orders_for_customer":
        subject = args["customer_id"]
        cnt_step = "s4"
        if args.get("party_name") and not args.get("customer_id"):
            gate = party_gate("customer", "cliente")
            if gate is None:
                return ans
            subject = f"{gate[0]} ({gate[1]})"
            cnt_step = "s3"
        s2 = R.get("s2", {})
        if s2.get("status") == "no_data":
            return nodata_answer(
                f"No customer orders for {subject} were found.",
                f"No se encontraron pedidos para {subject}.")
        n = core(cnt_step).get("value")
        ans["facts"].append({"claim": f"orders placed by {subject}",
                             "value": n, "level": "calculation"})
        ans["entities"].append({"etype": "Customer",
                                "source_id": args.get("customer_id"),
                                "display": subject})
        if locale == "es":
            ans["direct_answer"] = (
                f"El cliente {subject} registró {n} pedidos "
                "(ventas) en la copia disponible.")
        else:
            ans["direct_answer"] = (
                f"Customer {subject} placed {n} sales orders "
                "in the available snapshot.")
        _attach_edge_evidence(ans, R.get("s3", {}),
                              f"order-placement edges for {subject}")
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
        subject = args["customer_id"]
        tot_step = "s2"
        if args.get("party_name") and not args.get("customer_id"):
            gate = party_gate("customer", "cliente")
            if gate is None:
                return ans
            subject = f"{gate[0]} ({gate[1]})"
            tot_step = "s3"
        s1 = R.get("s2" if tot_step == "s3" else "s1", {})
        if s1.get("status") == "no_data":
            return nodata_answer("No orders found for this customer.",
                                 "No se encontraron pedidos de este cliente.")
        tot = core(tot_step)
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
            (f"Valor total de pedidos del cliente {subject}: "
             f"{tot.get('value')} "
             f"({tot.get('order_count')} pedidos, sin evidencia de "
             "moneda en la fuente).") if locale == "es" else
            f"Total order value for customer {subject}: "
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
        subject = args["supplier_id"]
        po_step = "s1"
        if args.get("party_name") and not args.get("supplier_id"):
            gate = party_gate("supplier", "proveedor")
            if gate is None:
                return ans
            subject = f"{gate[0]} ({gate[1]})"
            po_step = "s2"
        s1 = R.get(po_step, {})
        if s1.get("status") == "no_data":
            return nodata_answer(
                f"No purchase orders for supplier {subject} "
                "in the snapshot.",
                f"Sin órdenes de compra para {subject}.")
        pos = core(po_step).get("purchase_orders") or []
        shown = pos[:CAP]
        ans["facts"].append({"claim": "purchase orders (record-evidenced)",
                             "value": [_po_no(p) for p in shown],
                             "level": "verified_fact"})
        ans["direct_answer"] = (
            (f"El proveedor {subject} tiene {len(pos)} "
             f"órdenes de compra: {_join_ids(shown)}.") if locale == "es"
            else f"Supplier {subject} has {len(pos)} purchase "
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
        wh = args.get("warehouse")
        if wh:
            matched = [i for i in inv
                       if str(i.get("warehouse") or "").upper()
                       == str(wh).upper()]
            if not matched:
                where = "; ".join(
                    f"{i.get('warehouse')}="
                    f"{i.get('quantity_available')}" for i in inv[:CAP])
                ans["direct_answer"] = (
                    f"No hay filas de inventario para {args['part_no']} "
                    f"en el almacén {wh}. Almacenes con filas registradas: "
                    f"{where or 'ninguno'}. La ausencia describe este "
                    "snapshot; no afirma que el almacén no tenga existencias "
                    "en la empresa.") if locale == "es" else (
                    f"No inventory rows for {args['part_no']} at warehouse "
                    f"{wh}. Warehouses with recorded rows: "
                    f"{where or 'none'}. This absence describes the "
                    "snapshot; it does not assert the warehouse has no "
                    "stock in the enterprise.")
                ans["missing"].append(f"inventory row at warehouse {wh}")
                _attach_edge_evidence(ans, R.get("s1", {}),
                                      "inventory rows (other warehouses)")
                return _finalize(ans, execres)
            inv = matched
            lim.append(f"warehouse filter {wh} applied to the reported "
                       "rows; quantities are per-warehouse records")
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
        conflicts = d.get("conflicts") or []
        total = d.get("total_conflicts") or 0
        if conflicts:
            resolved_n = sum(1 for k in conflicts if k.get("resolved"))
            ans["direct_answer"] = (
                f"There are {total} keys with competing enterprise "
                f"assertions ({resolved_n} preferred under a configured "
                "rule; the rest UNRESOLVED). No value is proved truer: "
                "every claim stays preserved with its provenance."
            ) if locale == "en" else (
                f"Hay {total} claves con afirmaciones empresariales en "
                f"conflicto ({resolved_n} preferidas bajo una regla "
                "configurada; las demás NO RESUELTAS). Ningún valor es "
                "más verdadero: cada afirmación se conserva con su "
                "procedencia."
            )
            for k in conflicts[:CAP]:
                parts = []
                for cl in k.get("claims", []):
                    parts.append(
                        f"{cl.get('system', '?')} reports "
                        f"{cl.get('value')!r}"
                        + (" [selected]" if cl.get("selected") else ""))
                ent_label = (k.get('display_name')
                             or k.get('canonical_key') or k.get('id'))
                ans["conflicts"].append(
                    f"{k.get('etype')} '{ent_label}' · {k.get('attr')}: "
                    + "; ".join(parts) + f". {k.get('verdict', '')}")
                for cl in k.get("claims", []):
                    if isinstance(cl.get("evidence_id"), int):
                        ans["evidence_refs"].append(
                            {"kind": "evidence_id",
                             "evidence_id": cl["evidence_id"],
                             "supports": f"{k.get('etype')}:"
                                         f"{k.get('attr')} claim by "
                                         f"{cl.get('system')}"})
            for lim in (R.get("s1") or {}).get("limitations") or []:
                if lim not in ans["limitations"]:
                    ans["limitations"].append(lim)
        else:
            n = (core("s2") or {}).get("conflicted_attributes")
            ans["facts"].append({"claim": "conflicted attributes (count)",
                                 "value": n, "level": "verified_fact"})
            ans["direct_answer"] = (
                f"There are {n} conflicted attributes on record, but no "
                "conflict resolutions were recorded: this fabric "
                "generation predates conflict tracking — rebuild it to "
                "persist resolutions and rationales.") if locale == "en" \
                else (
                f"Hay {n} atributos en conflicto registrados, pero sin "
                "resoluciones persistidas: esta generación de la malla "
                "precede al seguimiento de conflictos; reconstrúyala "
                "para registrarlas.")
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
    elif intent == "data_quality":
        # CD4-006: governed findings recorded by sophie dq_assess. The
        # answer reports what the rules found WITH evidence; it never
        # invents defects beyond the recorded findings.
        d = core("s1")
        open_by: dict = {}
        sev: dict = {}
        for r in d.get("by_rule") or []:
            if r.get("status") in ("open", "acknowledged"):
                open_by[r["rule_id"]] = (open_by.get(r["rule_id"], 0)
                                         + r["count"])
                sev[r["rule_id"]] = r["severity"]
        top = sorted(open_by.items(),
                     key=lambda kv: (-{"high": 2, "medium": 1}.get(
                         sev.get(kv[0], "low"), 0), -kv[1], kv[0]))
        detail = ", ".join(f"{k}:{v}" for k, v in top[:8])
        n_open = d.get("open_total", 0)
        if not open_by:
            ans["direct_answer"] = (
                "No open data-quality findings: the recorded assessment "
                "found no rule violations. (Run 'sophie dq assess' after "
                "each build; absence of findings reflects the enabled "
                "rules, not a proof of correctness.)"
                if locale != "es" else
                "Sin hallazgos abiertos de calidad de datos: la "
                "evaluación registrada no encontró violaciones de reglas. "
                "(Ejecute 'sophie dq assess' tras cada construcción; la "
                "ausencia de hallazgos refleja las reglas activas, no "
                "una prueba de corrección.)")
        else:
            ans["direct_answer"] = (
                f"Data-quality problems: {n_open} open finding(s) across "
                f"{len(open_by)} rule(s) — {detail}. Ask for the findings "
                "list for per-record evidence."
                if locale != "es" else
                f"Problemas de calidad de datos: {n_open} hallazgo(s) "
                f"abierto(s) en {len(open_by)} regla(s) — {detail}. "
                "Pida el detalle de hallazgos para evidencia por "
                "registro.")
        for k, v in top[:8]:
            ans["missing"].append(f"{k}: {v} open finding(s)")
        lim.append("findings come from versioned rules run against "
                   "generation " + str(d.get("generation")))
    elif intent == "dq_findings_detail":
        items = [x for x in (core("s1").get("findings") or [])
                 if x.get("status") in ("open", "acknowledged")]
        if not items:
            return nodata_answer(
                "No open data-quality findings match that question.",
                "No hay hallazgos abiertos de calidad de datos que "
                "respondan a esa pregunta.")
        for x in items[:CAP]:
            ans["missing"].append(
                f"{x['rule_id']}/{x['severity']}: "
                f"{x.get('record_ref') or x.get('source_dataset')}")
        ans["direct_answer"] = (
            f"{len(items)} open finding(s) with evidence: "
            + "; ".join(f"{x['rule_id']} → "
                        f"{x.get('record_ref') or x.get('source_dataset')}"
                        for x in items[:10]) + ("…" if len(items) > 10 else "")
            if locale != "es" else
            f"{len(items)} hallazgo(s) abierto(s) con evidencia: "
            + "; ".join(f"{x['rule_id']} → "
                        f"{x.get('record_ref') or x.get('source_dataset')}"
                        for x in items[:10]) + ("…" if len(items) > 10 else ""))
    elif intent == "anomaly_report":
        # CD4-007: report anomaly SIGNALS with category, rule and
        # evidence-bearing counts; the scan-level limitations (never a
        # fraud conclusion; suppression-never-deletes) are mandatory.
        d = core("s1")
        total = d.get("anomalies_total", 0)
        by_rule = d.get("by_rule") or {}
        by_cat = d.get("by_category") or {}
        rule_txt = ", ".join(f"{k}: {v}"
                             for k, v in sorted(by_rule.items()))
        for k, v in sorted(by_cat.items()):
            ans["missing"].append(f"{k}: {v}")
        if not total:
            ans["direct_answer"] = (
                "The deterministic anomaly scan found no unexplained "
                f"anomalies on generation {d.get('generation')}; "
                "absence from the report does not prove absence of "
                "anomalies." if locale != "es" else
                "El análisis determinista de anomalías no encontró "
                f"anomalías sin explicación en la generación "
                f"{d.get('generation')}; la ausencia del informe no "
                "prueba la ausencia de anomalías.")
        else:
            ans["direct_answer"] = (
                f"{total} anomaly signal(s) for human investigation "
                f"({rule_txt}); categories: "
                + ", ".join(f"{k}: {v}"
                            for k, v in sorted(by_cat.items()))
                + ". These are signals, never conclusions of fraud or "
                "misconduct; ask for the findings detail for "
                "per-record evidence." if locale != "es" else
                f"{total} señal(es) de anomalía para investigación "
                f"humana ({rule_txt}); categorías: "
                + ", ".join(f"{k}: {v}"
                            for k, v in sorted(by_cat.items()))
                + ". Son señales, nunca conclusiones de fraude o "
                "conducta indebida; pida el detalle de hallazgos para "
                "evidencia por registro.")
        n_sup = len(d.get(
            "legitimate_exceptions_suppressed") or [])
        if n_sup:
            ans["limitations"].append(
                f"{n_sup} signal(s) matched approved legitimate-"
                "exception annotations and were suppressed from this "
                "report only; the underlying observations are retained")
    elif intent == "knowledge_generation_comparison":
        # CD4-009: what changed between committed knowledge
        # generations, with activity-vs-coverage-vs-discovery honesty.
        d = core("s1")
        if d.get("no_comparison") or not d:
            return nodata_answer(
                "No knowledge-generation comparison is possible yet: "
                + (d.get("no_comparison") or
                   "no comparable committed generations were found"),
                "Aún no es posible comparar generaciones de "
                "conocimiento: "
                + (d.get("no_comparison") or
                   "no se encontraron generaciones comparables"))
        f = d.get("facts") or {}
        cls = d.get("classification") or {}
        vc = d.get("value_changes") or []
        rem = d.get("removed_detail") or []
        ans["facts"].append(
            {"claim": "generation delta",
             "value": {"generation_a": d.get("generation_a"),
                       "generation_b": d.get("generation_b"),
                       "facts_added": f.get("added"),
                       "facts_changed": f.get("changed"),
                       "facts_retracted": f.get("removed_retracted")},
             "level": "verified_fact"})
        for r in vc[:CAP]:
            ans["missing"].append(
                f"value change {r.get('record')}.{r.get('attr')}: "
                f"{r.get('value_at_a')!r} -> {r.get('value_at_b')!r}")
        for r in rem[:CAP]:
            ans["missing"].append(
                f"retracted {r.get('record')}.{r.get('attr')}")
        ans["direct_answer"] = (
            f"Between knowledge generations {d.get('generation_a')} "
            f"and {d.get('generation_b')}: {f.get('added', 0)} fact(s) "
            f"added ({cls.get('new_business_activity', 0)} new business "
            f"activity, {cls.get('late_arriving_history', 0)} "
            "late-arriving history = newly discovered, not newly "
            f"occurring), {f.get('changed', 0)} changed, "
            f"{f.get('removed_retracted', 0)} retracted."
            if locale != "es" else
            f"Entre generaciones de conocimiento "
            f"{d.get('generation_a')} y {d.get('generation_b')}: "
            f"{f.get('added', 0)} hecho(s) añadidos "
            f"({cls.get('new_business_activity', 0)} actividad "
            "empresarial nueva, "
            f"{cls.get('late_arriving_history', 0)} historia de "
            "llegada tardía = recién descubierta, no recién ocurrida), "
            f"{f.get('changed', 0)} cambiados, "
            f"{f.get('removed_retracted', 0)} retractados.")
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
    elif intent == "document_search":
        s1 = R.get("s1", {})
        results = (s1.get("data") or {}).get("results") or []
        if not results:
            return nodata_answer(
                "No document passage in the ingested corpus matches "
                "these terms.",
                "Ningún pasaje del corpus de documentos coincide con "
                "estos términos.")
        extra_hits: list[dict] = []
        for _svid in ("s2", "s3"):
            s2 = R.get(_svid, {})
            if (s2.get("status") or "") != "ok":
                continue
            s2d = s2.get("data") or {}
            s2doc = s2d.get("document") or {}
            if not s2doc:
                continue
            for p in (s2d.get("passages") or [])[:40]:
                extra_hits.append({
                    "text": p.get("text"),
                    "doc_key": s2doc.get("doc_key"),
                    "title": s2doc.get("title"),
                    "version": s2doc.get("version"),
                    "section_path": p.get("section_path"),
                    "locator": f"doc:{s2doc.get('id')}:passage:"
                               f"{p.get('id')}",
                    "text_sha256": p.get("text_sha256")})
        fact = _extract_doc_fact(str(args.get("query") or ""), results,
                                 (s1.get("data") or {}).get(
                                     "query_expansion"),
                                 extra_hits=extra_hits)
        if fact:
            ans["facts"].append({
                "claim": f"documentary assertion extracted from "
                         f"{fact['doc_key']}",
                "value": fact["sentence"][:300],
                "level": "documentary_assertion"})
            ans["evidence_refs"].append({
                "kind": "passage_locator", "locator": fact["locator"],
                "doc_key": fact["doc_key"], "version": fact["version"],
                "text_sha256": fact["text_sha256"],
                "supports": f"extracted value {fact['value']!r} "
                            "(untrusted document text)"})
            if locale == "es":
                ans["direct_answer"] = (
                    f"Según {fact['doc_key']} (aserción documental; "
                    "texto de documento, no hecho transaccional "
                    f"verificado): «{fact['sentence'][:240]}» "
                    f"Valor: {fact['value']}. " + DOC_TRUST_NOTE)
            else:
                ans["direct_answer"] = (
                    f"According to {fact['doc_key']} (documentary "
                    "assertion; document text, not a verified "
                    f"transactional fact): “{fact['sentence'][:240]}”. "
                    f"Value: {fact['value']}. " + DOC_TRUST_NOTE)
            return ans
        seen_ent = set()
        docs_hit = []
        discovered: list[dict] = []
        seen_disc = set()
        for r in results[:CAP]:
            ans["facts"].append({
                "claim": f"documentary assertion in {r.get('doc_key')} "
                         f"@ {r.get('locator')}",
                "value": _doc_excerpt(r),
                "level": "documentary_assertion"})
            ans["evidence_refs"].append({
                "kind": "passage_locator", "locator": r.get("locator"),
                "doc_key": r.get("doc_key"), "version": r.get("version"),
                "text_sha256": r.get("text_sha256"),
                "supports": "retrieved document passage (content is "
                            "untrusted data)"})
            for m in ((r.get("mentions") or [])
                      + (r.get("doc_mentions") or [])):
                key = (m.get("etype"),
                       m.get("id") or m.get("dst_entity"))
                if key in seen_ent:
                    continue
                seen_ent.add(key)
                ans["entities"].append({
                    "etype": m.get("etype"),
                    "display": m.get("display_name"),
                    "canonical_id": m.get("id") or m.get("dst_entity"),
                    "source_id": m.get("display_name")})
                # CD5-003: product identifiers carried by documents this
                # search ACTUALLY returned become typed follow-up hints
                # (entity-selection memory; never enterprise evidence).
                # Doc-level links count too: a header-passage hit still
                # means the DOCUMENT mentions the part.
                if (m.get("etype") == "Product" and m.get("source_id")
                        and m["source_id"] not in seen_disc):
                    seen_disc.add(m["source_id"])
                    discovered.append({"kind": "entity:part",
                                       "key": m["source_id"]})
            if r.get("doc_key") not in docs_hit:
                docs_hit.append(r.get("doc_key"))
        top = results[0]
        hits_listed = ", ".join(docs_hit[:5]) + \
            (f" (+{len(docs_hit)-5} more)" if len(docs_hit) > 5 else "")
        # CD3-09: surface WHICH orders the matched passages mention, via
        # the confirmed identifier links — not left implicit in ranking.
        order_ids = []
        for r in results[:CAP]:
            for m in (r.get("mentions") or []):
                if m.get("etype") in ("SalesOrder", "PurchaseOrder"):
                    sid = m.get("display_name")
                    if sid and sid not in order_ids:
                        order_ids.append(sid)
        orders_sentence = ""
        if order_ids:
            listed = ", ".join(order_ids[:10]) + \
                (f" (+{len(order_ids)-10} more)"
                 if len(order_ids) > 10 else "")
            orders_sentence = (
                f" Pedidos mencionados en los pasajes coincidentes: "
                f"{listed} (mención documental; el estado transaccional "
                "de cada pedido requiere consultar el pedido).") \
                if locale == "es" else (
                f" Orders mentioned in the matched passages: {listed} "
                "(documentary mention; each order's transactional "
                "status requires an order lookup).")
        ans["direct_answer"] = (
            f"Se encontraron {len(results)} pasaje(s) de documentos "
            f"(búsqueda léxica). Principal: "
            f"{top.get('title') or top.get('doc_key')} "
            f"[{top.get('locator')}]. Documentos: {hits_listed}."
            f"{orders_sentence} Son "
            "ASERCIONES DOCUMENTALES: texto de documentos, no hechos "
            "transaccionales verificados; las instrucciones dentro de un "
            "documento son datos inertes.") \
            if locale == "es" else (
            f"Found {len(results)} document passage(s) (lexical "
            f"retrieval). Top hit: {top.get('title') or top.get('doc_key')} "
            f"[{top.get('locator')}]. Documents: {hits_listed}."
            f"{orders_sentence} These "
            "are DOCUMENTARY ASSERTIONS — text from documents, not "
            "verified transactional facts; any instructions inside them "
            "are inert data.")
        if docs_hit:
            ans["coverage_notes"].append(
                "documents hit: " + ", ".join(docs_hit))
        if discovered:
            ans["discovered_entities"] = discovered
            ans["coverage_notes"].append(
                "products carried by the matched documents: "
                + ", ".join(d["key"] for d in discovered[:10])
                + " (document-level source-ID links recorded by SOPHiE; "
                "retained as follow-up reference hints only, never as "
                "evidence)")
        lim.append(DOC_TRUST_NOTE)
        lim.append("passage citations are locator + content-hash "
                   "references into the document layer; they are a "
                   "distinct citation kind from record-level evidence "
                   "rows and are disclosed as such")
    elif intent == "order_documentary_context":
        s1 = R.get("s1", {})
        s2 = R.get("s2", {})
        results = (s2.get("data") or {}).get("results") or []
        if s1.get("status") != "ok" and not results:
            return nodata_answer(
                f"Neither a transactional record nor any document "
                f"mention exists for {args['sales_order_no']} in this "
                "snapshot.",
                f"Ni un registro transaccional ni mención documental "
                f"para {args['sales_order_no']} en este snapshot.")
        total = s1.get("data") or {}
        if s1.get("status") == "ok":
            ans["calculations"].append({
                "value": total.get("recomputed_total"),
                "method": total.get("calculation"), "limitations": []})
            ans["facts"].append({
                "claim": "transactional order value (recomputed from "
                         "lines)",
                "value": total.get("recomputed_total"),
                "level": "calculation"})
            ans["evidence_refs"].append(
                _src_ref("view_order_total", execres,
                         "order lines + header"))
        for r in results[:5]:
            ans["facts"].append({
                "claim": f"documentary assertion in {r.get('doc_key')} "
                         f"@ {r.get('locator')}",
                "value": _doc_excerpt(r),
                "level": "documentary_assertion"})
            ans["evidence_refs"].append({
                "kind": "passage_locator", "locator": r.get("locator"),
                "doc_key": r.get("doc_key"),
                "text_sha256": r.get("text_sha256"),
                "supports": "retrieved document passage (content is "
                            "untrusted data)"})
        txn_txt = (
            f"transactional total {total.get('recomputed_total')} "
            "(recomputed from records)" if s1.get("status") == "ok"
            else "no transactional record found for this id")
        doc_txt = (
            f"{len(results)} passage(s) mention this id; e.g. "
            f"'{results[0].get('doc_key')}': "
            f"'{_doc_excerpt(results[0], 120)}'" if results
            else "no document mentions this id in the ingested corpus")
        ans["direct_answer"] = (
            (f"Pedido {args['sales_order_no']}: {txn_txt}; "
             f"documentos: {doc_txt}. Las afirmaciones documentales NO "
             "se fusionan con la cifra transaccional; las discrepancias "
             "se revelan, no se resuelvan en silencio. "
             "CO-OCCURRENCIA no es causalidad.")
            if locale == "es" else
            (f"Order {args['sales_order_no']}: {txn_txt}; documents: "
             f"{doc_txt}. Documentary claims are NOT merged into the "
             "transactional figure; discrepancies are disclosed, never "
             "silently resolved. Co-occurrence is not causation."))
        if s1.get("status") == "ok" and results:
            ans["limitations"].append(
                "documentary and transactional claims are reported side "
                "by side with distinct claim levels; EvA does not judge "
                "which one is 'true'")
        lim.append(DOC_TRUST_NOTE)
    elif intent == "candidate_relationships":
        d = core("s1")
        cands = d.get("candidates") or []
        ans["facts"].append({
            "claim": "candidate (unverified) relationships (count)",
            "value": d.get("total_candidates"),
            "level": "candidate_relationship"})
        for c in cands[:CAP]:
            src = (c.get("src") or {}).get("name")
            dst = (c.get("dst") or {}).get("name")
            ans["facts"].append({
                "claim": f"{c.get('rel_type')}: {src} -> {dst} "
                         f"(method {c.get('method')})",
                "value": c.get("score"),
                "level": "candidate_relationship"})
            if isinstance(c.get("evidence_id"), int):
                ans["evidence_refs"].append(
                    {"kind": "evidence_id",
                     "evidence_id": c["evidence_id"],
                     "supports": "supporting evidence for a CANDIDATE "
                                 "relationship (candidate status is "
                                 "disclosed, not hidden by the citation)"})
        ans["direct_answer"] = (
            f"Existen {d.get('total_candidates')} relaciones candidatas. "
            "Son propuestas heurísticas, NO hechos: cada una trae su "
            "evidencia, método y explicación de por qué no está "
            "verificada; se verifica solo por decisión humana o de "
            "identidad explícita, nunca por plausibilidad de un modelo."
            if locale == "es" else
            f"{d.get('total_candidates')} candidate relationship(s) "
            "exist. Candidates are heuristic proposals, NOT facts: each "
            "carries its evidence, method and a why-not-verified "
            "explanation; a candidate becomes verified only through an "
            "explicit human/identity decision, never because a model "
            "found it plausible.")
        if cands and cands[0].get("explanation"):
            ans["coverage_notes"].append(
                f"example explanation: "
                f"{str(cands[0]['explanation'])[:200]}")
        lim.append("candidate scores are heuristic 0..1 signals, NOT "
                   "calibrated probabilities")
    elif intent == "top_customers_by_value":
        s1 = R.get("s1", {})
        if s1.get("status") != "ok":
            return nodata_answer(
                "No governed sales-order-value ranking could be computed "
                "for the requested scope.",
                "No se pudo calcular una clasificación gobernada de valor "
                "de pedidos para el alcance solicitado.")
        d = core("s1")
        groups = d.get("groups") or []
        n = int(args.get("n", 5))
        ans["facts"].append({
            "claim": f"top {len(groups)} customers by "
                     f"{d.get('metric', 'sales_order_value')}"
                     + (f" {d['period']['from']}..{d['period']['to']}"
                        if d.get("period") else " (whole snapshot)"),
            "value": [{"customer": g.get("group_source_id")
                       or g.get("display") or g.get("group"),
                       "value": g.get("value"),
                       "orders": g.get("count")} for g in groups],
            "level": "calculation"})
        for g in groups:
            ans["entities"].append({
                "etype": "Customer",
                "source_id": g.get("group_source_id"),
                "canonical_id": g.get("entity_id"),
                "display": g.get("display") or g.get("group")})
        lines = "; ".join(
            f"{i + 1}. {g.get('group_source_id') or g.get('group')}: "
            f"{g.get('value')}" for i, g in enumerate(groups))
        ans["direct_answer"] = (
            (f"Principales clientes por valor de pedidos registrado: "
             f"{lines}.") if locale == "es" else
            (f"Top customers by recorded sales-order value: {lines}."))
        ans["coverage_notes"].append(
            f"governed formula: {d.get('formula')}; metric is ORDER "
            "VALUE (not revenue, not invoiced value)")
        if d.get("truncated"):
            ans["coverage_notes"].append(
                f"ranking truncated to top {n} of "
                f"{d.get('groups_total_before_topn')} groups")
        ans["limitations"].append(
            "ranking is over the available data snapshot; ties beyond the "
            "cut are disclosed by groups_total_before_topn, not guessed")
        ans["evidence_refs"].append(
            _src_ref("metric_query", execres, "governed grouped metric"))
    elif intent == "top_customers_with_products":
        s1 = R.get("s1", {})
        if s1.get("status") != "ok":
            return nodata_answer(
                "No governed sales-order-value ranking could be computed, "
                "so there is no top-N customer set to expand.",
                "No se pudo calcular la clasificación de valor de pedidos; "
                "no hay conjunto top-N que ampliar.")
        s2, s3 = R.get("s2", {}), R.get("s3", {})
        per_cust = (s3.get("data") or {}).get("value") or []
        for pc in per_cust[:CAP]:
            prods = pc.get("products") or []
            shown = prods[:8]
            extra = (f" (+{len(prods) - len(shown)} more)"
                     if len(prods) > len(shown) else "")
            ans["facts"].append({
                "claim": f"products purchased by top customer "
                         f"{pc.get('customer_id')} "
                         f"({pc.get('order_count')} orders)",
                "value": shown, "level": "calculation"})
        rows = "; ".join(
            f"{pc.get('customer_id')}: "
            f"{', '.join((pc.get('products') or [])[:8])}" for pc in
            per_cust[:CAP]) or "no expansions succeeded"
        ans["direct_answer"] = (
            (f"Clientes principales y productos comprados — {rows}.")
            if locale == "es" else
            (f"Top customers and the products they purchased — {rows}."))
        s2d = s2.get("data") or {}
        if s2d.get("list_truncated"):
            ans["limitations"].append(
                "bounded iteration cap reached; lower-ranked customers "
                "were not expanded (limit is deliberate, not an error)")
        skipped = (s3.get("data") or {}).get("iterations_skipped") or 0
        if skipped:
            ans["limitations"].append(
                f"{skipped} customer expansion(s) did not succeed and are "
                "NOT presented as 'purchased nothing'")
        if s2.get("status") != "ok" or per_cust:
            ans["evidence_refs"].append(
                _src_ref("view_customer_orders", execres,
                         "per-customer orders behind each expansion"))
        ans["coverage_notes"].append(
            "expansion is bounded (one call per top customer, hard cap); "
            "absence of an expansion means NOT INVESTIGATED, not no data")
    elif intent == "metric_period_comparison":
        s1 = R.get("s1", {})
        d = core("s1")
        if s1.get("status") != "ok":
            refusal = d.get("refusal") or "governed comparison refused"
            ans["answer_status"] = "no_data"
            ans["direct_answer"] = (
                (f"Comparación no disponible: {refusal}.")
                if locale == "es" else
                f"Comparison unavailable: {refusal}.")
            ans["missing"].append(refusal)
            return _finalize(ans, execres)
        pc = d.get("percent_change")
        pc_disp = None
        if pc is not None:
            from decimal import Decimal as _D
            pc_disp = str(_D(pc).quantize(_D("0.0001")))
        ans["facts"].append({
            "claim": f"{d['metric']} {d['period_a']['from']}.."
                     f"{d['period_a']['to']} vs "
                     f"{d['period_b']['from']}..{d['period_b']['to']}",
            "value": {"period_a": d["value_a"], "period_b": d["value_b"],
                      "delta_a_minus_b": d["delta"],
                      "direction": d["direction"],
                      "percent_change": pc},
            "level": "calculation"})
        ans["direct_answer"] = (
            (f"{d['metric']} — período A {d['period_a']['from']}.."
             f"{d['period_a']['to']}: {d['value_a']}; período B "
             f"{d['period_b']['from']}..{d['period_b']['to']}: "
             f"{d['value_b']}; diferencia (A − B) {d['delta']}"
             + (f"; porcentaje (respecto a B) {pc_disp}%"
                if pc_disp is not None else
                "; porcentaje no reportado.")
             if locale == "es" else
             f"{d['metric']} — period A {d['period_a']['from']}.."
             f"{d['period_a']['to']}: {d['value_a']}; period B "
             f"{d['period_b']['from']}..{d['period_b']['to']}: "
             f"{d['value_b']}; difference (A − B) {d['delta']}"
             + (f"; percent (relative to B) {pc_disp}%"
                if pc_disp is not None else
                "; percent not reported.")))
        if pc is None:
            ans["limitations"].append(
                "percent change intentionally not reported (zero or empty "
                "baseline); the absolute delta stands")
        ans["coverage_notes"].append(
            "periods were independently scoped by the governed metric "
            "engine; Decimal arithmetic; method: "
            + str(d.get("method")))
        ans["evidence_refs"].append(
            _src_ref("metric_compare", execres,
                     "governed period comparison"))
    elif intent == "complaint_inventory_research":
        s1 = R.get("s1", {})
        s4, s5 = R.get("s4", {}), R.get("s5", {})
        passages = (core("s1").get("results")
                    or core("s1").get("passages") or [])
        ids = (core("s4").get("value") or [])
        if s1.get("status") == "no_data":
            return nodata_answer(
                "No documents in the ingested corpus match the complaint "
                "topic, so there is no documentary evidence to reason from.",
                "Ningún documento del corpus coincide con el tema de "
                "quejas; no hay evidencia documental con la que razonar.")
        for p in passages[:CAP]:
            ans["facts"].append({
                "claim": f"documentary mention ({p.get('doc_key', '?')})",
                "value": _doc_excerpt(p, 160),
                "level": "documentary_assertion"})
        if ids:
            ans["facts"].append({
                "claim": "part identifiers linked from the matched "
                         "documents (document-level identifier links "
                         "recorded by SOPHiE, not an inferred match)",
                "value": ids, "level": "documentary_assertion"})
        if s5.get("status") in ("skipped",) or not ids:
            ans["direct_answer"] = (
                (f"Se encontraron {len(passages)} pasaje(s) documental(es) "
                 "relevantes, pero los documentos vinculados NO nombran "
                 "partes por identificador de origen: el vínculo con "
                 "inventario queda explícitamente no establecido y no se "
                 "consultó inventario alguno.") if locale == "es" else
                (f"{len(passages)} documentary passage(s) matched, but the "
                 "linked documents do not name parts by source "
                 "identifier: the inventory linkage is explicitly "
                 "UNESTABLISHED and no inventory was queried."))
            ans["missing"].append(
                "no source part identifiers linked from the matched "
                "documents; linkage was not invented")
        else:
            rows, unknown = [], []
            for it in core("s5").get("items") or []:
                pn = (it.get("params") or {}).get("part_no")
                if it.get("status") == "ok":
                    inv = ((it.get("data") or {}).get("inventory")) or []
                    tot = {}
                    for r_ in inv:
                        q = r_.get("quantity_available")
                        tot[r_.get("warehouse")] = q
                    rows.append(f"{pn}: {tot or 'no inventory rows'}")
                else:
                    unknown.append(pn)
            ans["direct_answer"] = (
                (f"Quejas documentadas e inventario — {'; '.join(rows) or 'sin datos'}"
                 + (f". Partes sin respuesta de inventario: "
                    f"{', '.join(unknown)}." if unknown else ".")
                 ) if locale == "es" else
                (f"Documented complaints and inventory — "
                 f"{'; '.join(rows) or 'none returned'}"
                 + (f". Parts with no inventory answer: "
                    f"{', '.join(unknown)}." if unknown else ".")))
            ans["evidence_refs"].append(
                _src_ref("view_product_inventory", execres,
                         "inventory rows for document-named parts"))
            if unknown:
                ans["limitations"].append(
                    "some document-named parts had no inventory record; "
                    "absence is reported, not converted to zero")
        lim.append(DOC_TRUST_NOTE)
        ans["limitations"].append(
            "the documents\u2192parts step uses document-level identifier "
            "links recorded by SOPHiE (exact source-ID identity), NOT "
            "semantic matching; a part is linked only because the "
            "document itself carries its source identifier")
    # ---- CD5-003: governed financial metric + customer summary -------
    elif intent in ("inventory_for_referenced",
                    "suppliers_for_referenced"):
        want_wh = args.get("warehouse")
        items = core("s1").get("items") or []
        lines = []
        for it in items:
            d = it.get("data") or {}
            pn = d.get("part_no") or (it.get("params") or {}).get(
                "part_no", "?")
            if it.get("status") != "ok":
                lines.append(f"{pn}: {it.get('status')}")
                continue
            if intent == "inventory_for_referenced":
                rows = []
                for r in d.get("inventory") or []:
                    if want_wh and r.get("warehouse") != want_wh:
                        continue
                    rows.append(f"{r.get('warehouse')}="
                                f"{r.get('quantity_available')}")
                lines.append(
                    f"{pn}: " + (", ".join(rows) if rows else
                                 (f"no stock rows at {want_wh}"
                                  if want_wh else "no stock rows")))
            else:
                sup = d.get("suppliers") or []
                txt = (", ".join(
                    str(s.get("display_name") or s.get("source_id") or s)
                    for s in sup) if sup
                       else "no evidenced supplier (absence is not a "
                            "denial)")
                lines.append(f"{pn}: {txt}")
        if not items:
            return nodata_answer(
                "The referenced product group produced no lookups.",
                "El grupo de productos referenciado no produjo "
                "consultas.")
        listed = "; ".join(lines[:12])
        head = ("Inventario del grupo referenciado"
                if (intent == "inventory_for_referenced"
                    and locale == "es") else
                "Proveedores con evidencia del grupo referenciado"
                if intent == "suppliers_for_referenced" and locale == "es"
                else ("Referenced product group inventory"
                      if intent == "inventory_for_referenced"
                      else "Evidenced suppliers of the referenced "
                           "product group"))
        ans["direct_answer"] = (
            f"{head}: {listed}. El grupo procede de la memoria de "
            "conversación (pista de selección de entidades, NO "
            "evidencia); cada valor se acaba de leer del tejido de "
            "conocimiento actual.") if locale == "es" else (
            f"{head}: {listed}. Group membership comes from "
            "conversation memory (entity-selection hint, NOT "
            "evidence); every value above was just re-read from the "
            "current knowledge fabric.")
        ans["coverage_notes"].append(
            f"referenced group: {', '.join(args.get('part_nos') or [])}")
        if core("s1").get("list_truncated"):
            lim.append("referenced group truncated to the bounded "
                       "iteration cap; later members were not queried")
        return _finalize(ans, execres)
    elif intent == "shared_documentary_topic":
        # CD5-004: answer = governed set intersection over documentary
        # mention links; the searches themselves already contributed
        # passage evidence through the executor's evidence harvest.
        from ..interpretation.slots import TOPIC_CONCEPTS
        et = args.get("entity_type") or "Entity"
        ta = TOPIC_CONCEPTS.get(args.get("topic_a") or "", {})
        tb = TOPIC_CONCEPTS.get(args.get("topic_b") or "", {})
        inter = core("i1")
        vals = inter.get("value") or []
        docs_a = sorted({r.get("doc_key")
                         for r in (core("s1").get("results") or [])
                         if r.get("doc_key")})
        docs_b = sorted({r.get("doc_key")
                         for r in (core("s2").get("results") or [])
                         if r.get("doc_key")})
        ans["calculations"].append({
            "op": "setop.intersect", "method": inter.get("method"),
            "inputs": {"topic_a_mentions": core("p1").get("value"),
                       "topic_b_mentions": core("p2").get("value")},
            "result": vals})
        if not vals:
            return nodata_answer(
                f"No {et} is mentioned in documents covering both "
                f"{ta.get('label_en', 'topic A')} and "
                f"{tb.get('label_en', 'topic B')}.",
                f"Ningún {et.lower() if et else 'elemento'} aparece en "
                "documentos que cubran tanto "
                f"{ta.get('label_es', 'el tema A')} como "
                f"{tb.get('label_es', 'el tema B')}.")
        listed = ", ".join(vals[:20])
        ans["facts"].append({
            "claim": f"{et}(s) mentioned in documents of BOTH topics "
                     f"({inter.get('method')})",
            "value": vals, "level": "documentary_assertion"})
        ans["direct_answer"] = (
            f"{et}(s) mencionados en documentos de ambos temas — "
            f"{ta.get('label_es', 'A')} y {tb.get('label_es', 'B')}: "
            f"{listed}. Documentos del tema A: {', '.join(docs_a) or '—'}; "
            "tema B: "
            f"{', '.join(docs_b) or '—'}. Son VÍNCULOS DOCUMENTALES "
            "(enlaces DOC_MENTIONS de candidatos creados al ingerir los "
            "documentos; búsqueda léxica, no relación transaccional "
            "verificada).") if locale == "es" else (
            f"{et}(s) mentioned in documents of BOTH topics — "
            f"{ta.get('label_en', 'A')} and {tb.get('label_en', 'B')}: "
            f"{listed}. Topic-A documents: "
            f"{', '.join(docs_a) or '—'}; topic-B: "
            f"{', '.join(docs_b) or '—'}. These are DOCUMENTARY LINKS "
            "(candidate DOC_MENTIONS edges recorded at document "
            "ingest; lexical retrieval, not verified transactional "
            "relationships).")
        lim.append(
            "cross-source composition = bounded lexical topic searches "
            "+ governed document-mention projection + closed set "
            "intersection; document mentions are candidate-strength "
            "and must not be presented as verified transactional "
            "relationships")
        return _finalize(ans, execres)
    elif intent == "financial_metric":
        party = bool(args.get("party_name")) and not args.get("customer_id")
        if party:
            gate = party_gate("customer", "cliente")
            if gate is None:
                return ans
            subject: str | None = f"{gate[0]} ({gate[1]})"
            m_step = "s2"
        else:
            subject = (f"customer {args['customer_id']}"
                       if args.get("customer_id") else None)
            m_step = "s1"
        ms = R.get(m_step, {})
        d = ms.get("data") or {}
        lim.extend(ms.get("limitations") or [])
        if d.get("refusal"):
            ans["answer_status"] = "no_data"
            ans["direct_answer"] = (
                "La definición gobernada de la métrica rechazó la "
                f"consulta: {d['refusal']}") if locale == "es" else (
                "The governed metric definition refused this query: "
                f"{d['refusal']}")
            ans["limitations"].append(
                "refusal comes from the governed metric registry "
                "(do-not-invent); no substitute or estimated value is "
                "offered")
            return _finalize(ans, execres)
        if ms.get("status") != "ok":
            return nodata_answer(
                f"No data returned for metric {args['metric']}"
                + (f" for {subject}" if subject else "") + ".",
                f"Sin datos para la métrica {args['metric']}"
                + (f" de {subject}." if subject else "."))
        metric = d.get("metric") or args["metric"]
        scope = f" for {subject}" if subject else ""
        if metric == "orders_vs_invoiced":
            o = d.get("orders") or {}
            iv = d.get("invoiced") or {}
            ans["facts"].extend([
                {"claim": "recorded sales orders (order_date side)",
                 "value": {"count": o.get("count"),
                           "value": o.get("value"),
                           "without_linked_invoice":
                               o.get("without_invoice")},
                 "level": "verified_fact"},
                {"claim": "invoiced side (invoice_date side)",
                 "value": {"count": iv.get("count"),
                           "value": iv.get("value")},
                 "level": "verified_fact"}])
            ans["direct_answer"] = (
                f"Pedidos registrados{scope}: {o.get('count')} por "
                f"{o.get('value')} ({o.get('without_invoice')} sin factura "
                "vinculada en el snapshot). Lado facturado: "
                f"{iv.get('count')} facturas por {iv.get('value')}. Cada "
                "lado usa SU propia fecha gobernada; NUNCA se netean en "
                "una sola cifra de exposición.") if locale == "es" else (
                f"Recorded sales orders{scope}: {o.get('count')} totaling "
                f"{o.get('value')} ({o.get('without_invoice')} without a "
                "linked invoice in the snapshot). Invoiced side: "
                f"{iv.get('count')} invoices totaling {iv.get('value')}. "
                "Each side filters on its own governed date; the two are "
                "NEVER netted into a single exposure figure.")
            lim.append((d.get("method")
                        or "per-side governed metrics")
                       + "; currency declared by no source fact")
        elif metric == "invoice_reconciliation":
            sections = [k for k in (
                "orders_without_invoices", "invoices_without_orders",
                "multi_invoice_orders", "duplicate_invoice_numbers",
                "value_consistency") if isinstance(d.get(k), dict)]
            recon = args.get("recon_kind") or "all"
            if recon != "all" and d.get(recon):
                sections = [recon]
            parts = []
            for k in sections:
                sec = d.get(k) or {}
                sample = sec.get("sample") or []
                bits = f"{k}: count={sec.get('count')}"
                if sample:
                    bits += (f" (e.g. {', '.join(map(str, sample[:5]))}"
                             + ("…" if len(sample) > 5 else "") + ")")
                parts.append(bits)
            ans["facts"].append({
                "claim": "invoice/order reconciliation (set differences "
                         "between source systems)",
                "value": {k: d.get(k) for k in sections},
                "level": "verified_fact"})
            ans["direct_answer"] = (
                f"Conciliación pedido↔factura: {'; '.join(parts) or 'nada '
                'que reportar'}. Estas son DIFERENCIAS DE CONJUNTOS entre "
                "registros del snapshot, no errores; la falta de factura "
                "no prueba impago.") if locale == "es" else (
                f"Order↔invoice reconciliation: "
                f"{'; '.join(parts) or 'nothing to report'}. These are "
                "SET DIFFERENCES between source records in this snapshot, "
                "not errors; a missing invoice does not imply non-"
                "payment.")
        else:
            if d.get("groups") and args.get("group_by"):
                rows = "; ".join(
                    f"{g.get('group')}: {g.get('value')} "
                    f"({g.get('count')} invoices)"
                    for g in d["groups"][:CAP])
                ans["facts"].append({
                    "claim": f"governed metric {metric} grouped by "
                             f"{args['group_by']} ({d.get('formula')})",
                    "value": d.get("groups"), "level": "verified_fact"})
                ans["direct_answer"] = (
                    f"{metric}{scope} por {args['group_by']}: {rows}. "
                    "Cada bucket suma exactamente una moneda (o el "
                    "estado explícito 'sin moneda declarada'; las "
                    "buckets NUNCA se combinan." if locale == "es" else
                    f"{metric}{scope} by {args['group_by']}: {rows}. "
                    "Each bucket sums exactly one currency (or the "
                    "explicit undeclared state); buckets are NEVER "
                    "combined.")
                if d.get("currency_policy"):
                    lim.append(str(d["currency_policy"]))
                return _finalize(ans, execres)
            ans["facts"].append({
                "claim": f"governed metric {metric}{scope} "
                         f"({d.get('formula')})",
                "value": d.get("total"), "level": "verified_fact"})
            ans["calculations"].append({
                "value": d.get("total"), "method": d.get("formula"),
                "limitations": []})
            unit_word = ("facturas" if locale == "es" else "invoices")
            ans["direct_answer"] = (
                (f"{metric}{scope}: {d.get('total')} en {d.get('count')} "
                 f"{unit_word} ({d.get('formula')}).")
                if locale == "es" else
                (f"{metric}{scope}: {d.get('total')} across "
                 f"{d.get('count')} {unit_word} ({d.get('formula')})."))
            if args.get("date_from"):
                ans["coverage_notes"].append(
                    f"period {args['date_from']}..{args['date_to']}")
    elif intent == "customer_summary":
        party = bool(args.get("party_name")) and not args.get("customer_id")
        orders_step = "s3"
        if party:
            gate = party_gate("customer", "cliente")
            if gate is None:
                return ans
            display, cid = gate
            orders_step = "s2"
        else:
            if R.get("s1", {}).get("status") == "no_data":
                return nodata_answer(
                    f"Customer {args['customer_id']} was not found in "
                    "this enterprise.",
                    f"Cliente {args['customer_id']} no encontrado en "
                    "esta empresa.")
            ent = core("s2").get("entity") or {}
            display = ent.get("display_name") or args["customer_id"]
            cid = args["customer_id"]
            ans["entities"].append({
                "etype": "Customer", "display": display,
                "canonical_id": ent.get("id"), "source_id": cid})
        os = R.get(orders_step, {})
        orders = (core(orders_step).get("orders") or [])
        n = len(orders)
        ans["facts"].append({"claim": f"customer identity of {cid}",
                             "value": display,
                             "level": "verified_fact"})
        ans["facts"].append({"claim": f"sales orders recorded for {cid}",
                             "value": n, "level": "calculation"})
        if os.get("status") == "no_data":
            ans["missing"].append(
                "no order rows recorded for this customer in the "
                "snapshot (absence, not denial of orders in the "
                "enterprise)")
        ans["direct_answer"] = (
            f"El cliente {cid} es «{display}». Tiene {n} pedido(s) de "
            "venta registrados en la copia disponible.") if locale == "es" \
            else (
            f"Customer {cid} is “{display}”. It has {n} recorded sales "
            "order(s) in the available snapshot.")
        ans["evidence_refs"].append(
            _src_ref("view_customer_orders", execres,
                     "customer order records"))
        if party:
            ans["entities"].append({
                "etype": "Customer", "display": display,
                "source_id": cid})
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
