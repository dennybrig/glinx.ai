"""Deterministic ES/EN question interpreter (EVA-005).

Rule-based, fully reproducible. This module is ALSO the brain of the
deterministic model provider, and its intent vocabulary is the contract
that any future LLM provider must satisfy before execution.

Design rules:
- Every match records which rule fired (auditability).
- Missing required identifiers with anaphoric wording resolve through
  conversation context; if context cannot resolve them, the result is a
  CLARIFICATION, never a silent guess.
- Questions needing future capabilities are marked unsupported, not bent
  into the nearest intent.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------- helpers

def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return t.lower()


ID_PATTERNS = [
    ("customer_id", re.compile(r"\bSYN-CLI-\d+(?:-\d+)*\b", re.I)),
    ("supplier_id", re.compile(r"\bSYN-SUP-\d+(?:-\d+)*\b", re.I)),
    ("sales_order_no", re.compile(r"\bSYN-SO-\d+\b", re.I)),
    ("invoice_no", re.compile(r"\bSYN-INV-\d+\b", re.I)),
    ("part_no", re.compile(r"\bSYN-PRT-\d+\b", re.I)),
    ("purchase_order_no", re.compile(r"\bSYN-(?:OC|RV)-\d+\b", re.I)),
]

_ES_MARKERS = re.compile(
    r"\b(cu[aá]nto|cu[aá]ntos|cu[aá]les|cu[aá]l|qu[eé]|pedidos?|"
    r"cliente|proveedores?|factura|facturas|inventario|valor|importe|"
    r"cu[aá]ndo|informaci[oó]n|dime|mu[eé]strame|mostrar|liste|"
    r"[oó]rdenes|compra|menciona|sobre)\b")

# anaphoric references that require conversation context
_ANAPHORA = re.compile(
    r"\b(this|these|that|those|it|their|the y|their)\b|"
    r"\b(este|esta|estos|estas|su|sus|dicho|dicha|menciona"
    r"\w*|el pedido|la orden|el cliente|el producto|la factura)\b")

# questions explicitly about ALL products with inventory: the v0.1.0
# interface answers inventory per product, so this clarifies.
_ALL_PRODUCTS_INV = re.compile(
    r"(which|what|qu[eé]|cu[aá]les)\s+\w*\s*products?.*"
    r"(inventory|inventario|stock|available|disponible)")

_FUTURE = [
    ("forecast", re.compile(r"\b(forecast|predict|projection|proyecci[oó]n|"
                            r"demanda futura|will (be|sell|demand))\b")),
    ("profit_margin", re.compile(r"\b(profit|ganancia|margen|utilidad "
                                 r"(neta|operativa)|margin)\b")),
    ("email_document", re.compile(
        # CD-002: plain email (.eml), text, markdown, html and json
        # documents ARE now searchable (sophie.search_documents); only
        # binary office/PDF extraction remains unimplemented.
        r"\b(\bpdf\b|attachment|adjunto|drawing|plano|xlsx?|docx?)\b")),
    ("causal", re.compile(r"\b(why|por qu[eé])\b.*(increase|aument|drop|"
                          r"ca(?:y|í)|decrease)\b")),
    ("live_system", re.compile(
        r"\b(real-?time|en tiempo real)\b|"
        r"\b(live|conectar|connect)\b\s+\w*\s*"
        r"(erp|sistema|system|server|servidor|producci[oó]n|"
        r"base de datos|database)\b|"
        r"\bcurrent balance in (the|el) (erp|sistema)\b")),
]

# (intent, patterns, required_args, priority) — all patterns match on
# normalized (lowercase, de-accented) text. Higher priority wins ties.
_RULES: list[tuple[str, list[re.Pattern], list[str], int]] = [
    ("count_orders_for_customer",
     [re.compile(r"(how many|cu[aá]ntos|number of|cu[aá]ntas)\s+\w*\s*"
                 r"(orders?|pedidos?|ventas?)")],
     ["customer_id"], 10),
    ("total_order_value_for_customer",
     [re.compile(r"(total|sum|value|importe|monto|valor)\s+\w*\s*"
                 r"(of|for|de|del)?\s*.*(customer|cliente)"),
      re.compile(r"(total|valor|importe|suma)\s+de\s+.*"
                 r"(pedidos?|ventas?).*cliente"),
      re.compile(r"(total\s+value|valor\s+total)\s+(of|for|de)\s+"
                 r"(the|this)?\s*(customer|cliente)")],
     ["customer_id"], 20),
    ("total_order_value_for_customer",
     # anaphoric follow-up wording (no explicit customer named): must not
     # outrank order_total, which requires a concrete order id anyway.
     [re.compile(r"(their|its)\s+\w*\s*(total|value|amount)"),
      re.compile(r"(su|sus)\s+\w*\s*(valor|total|importe)")],
     ["customer_id"], 14),
    ("total_order_value_for_customer",
     [re.compile(r"(total|combined)\s+(value|amount)")],
     ["customer_id"], 9),
    ("order_total",
     [re.compile(r"(total|value|amount|importe|monto|valor)"
                 r"[^.;?]*\b(sales order|pedido|orden)\b")],
     ["sales_order_no"], 15),
    ("list_products_for_customer",
     [re.compile(r"(which|what|list|show|tell me|dime|mu[eé]strame|"
                 r"cu[aá]les|qué)\s+\w*\s*products?"),
      re.compile(r"(compr[oó]|purchase|purchased|compra)"
                 r".*products?|products?.*(compr[oó]|purchased|comprado)")],
     ["customer_id"], 12),
    ("suppliers_for_product",
     [re.compile(r"(who|which|what|show|list|qui[eé]n|cu[aá]les|"
                 r"qu[eé]|mu[eé]strame)\s+\w*\s*suppliers?"),
      re.compile(r"suppliers?.*(product|part|for|de|para)")],
     ["part_no"], 18),
    ("purchase_orders_for_supplier",
     [re.compile(r"(purchase\s+orders?|orders?\s+de\s+compra|"
                 r"pedidos?\s+de\s+compra|[oó]rdenes?\s+de\s+compra)"),
      ],
     ["supplier_id"], 22),
    ("invoices_for_order",
     [re.compile(r"(invoice|factura|facturas)"),
      re.compile(r"(trace|rastrear|linked|asociad|relacionad|"
                 r"generat|generad)")],
     ["sales_order_no"], 21),
    ("inventory_for_product",
     [re.compile(r"(inventory|inventario|stock|available quantity|"
                 r"cantidad disponible|existencias)")],
     ["part_no"], 16),
    ("entity_profile",
     [re.compile(r"(tell me about|profile|details? of|dime (sobre|acerca)|"
                 r"perfil|informaci[oó]n (sobre|de))"
                 r"(?:\s+(?:the|a|an|un|una|of|del|de|la|el|for|para))*\s+"
                 r"(customer|cliente|supplier|proveedor|product|producto)")],
     ["profile_id"], 25),
    # ---- CD-002: unstructured-document + candidate-relationship intents
    ("order_documentary_context",
     [re.compile(r"(complaints?|quejas?|no conformidad|non.?conformity|"
                 r"quality (issue|problem)|problema de calidad)"
                 r"[^.?;]*\b(order|pedido)\b|"
                 r"\b(order|pedido)\b[^.?;]*(complaint|queja|calidad|"
                 r"conformity)")],
     ["sales_order_no"], 32),
    ("document_search",
     [re.compile(r"(what|which|any|find|search|show|list|tell me|dime|"
                 r"mu[eé]strame|qu[eé]|cu[aá]les|busca[rk]?|busquen|"
                 r"encuentra|muestra[rk]?)\s+\w*[^.?;]*\b"
                 r"(document\w*|documentos?|emails?|correos?|notas?\b|"
                 r"notes?|avisos?|notices?|politicas?|policies?|"
                 r"procedimientos?|procedures?)\b"),
      re.compile(r"\b(document\w*|documentos?|emails?|correos?|notices?|"
                 r"avisos?)\b[^.?;]*(mention|mentioning|containing|"
                 r"contain|about|regarding|that|que|mencionan?|contienen|"
                 r"sobre)"),
      re.compile(r"what does the (email|policy|notice|note) say|"
                 r"qu[eé] (dice|dicen) (el|la|los|las) "
                 r"(correo|documento|aviso|politica|nota)")],
     [], 26),
    ("candidate_relationships",
     [re.compile(r"(candidate|tentative|suspected|possible|unconfirmed|"
                 r"unverified)[^.?;]*(relationship|relation|link|"
                 r"connection|relaci[oó]n|v[ií]nculo)"),
      re.compile(r"(relaciones?|v[ií]nculos?)\s+(candidatas?|probables?|"
                 r"sin confirmar)|candidatas?\s+relaciones?")],
     [], 28),
    ("unresolved_references",
     [re.compile(r"(unresolved|orphaned|sin resolver|huerf[aá]n[oa]s?|"
                 r"referencias?\s+(no resueltas|sin resolver)|broken|"
                 r"missing (references?|ids?))")],
     [], 30),
    ("conflicts_report",
     [re.compile(r"(conflicting|conflicts?|discrepan|contradic|"
                 r"conflictos?|valores?\s+(conflictivos|contradictorios))")],
     [], 30),
    ("missing_information",
     [re.compile(r"(what information is missing|information (am i|are we) "
                 r"missing|what don'?t you know|qu[eé] informaci[oó]n "
                 r"(falta|no tienes)|qu[eé] es lo que no sabes|"
                 r"gaps? in (the|your) knowledge|huecos?)")],
     [], 32),
    ("data_freshness",
     [re.compile(r"(how fresh|when was|snapshot|last updated|data as of|"
                 r"c[oó]mo (est[aá]|de) .*(actualiz|datos)|estado.*"
                 r"actual|fuente de datos|is (this|the data) live)")],
     [], 30),
    ("data_coverage",
     [re.compile(r"(coverage|cobertura|what (was|were) (ingested|loaded)|"
                 r"qu[eé] se (ingest|carg|proces))")],
     [], 30),
    ("capabilities",
     [re.compile(r"(what can you (do|answer|tell me)|capabilities|"
                 r"qu[eé] puedes (hacer|responder|decir)|para qu[eé] "
                 r"sirves)")],
     [], 30),
]


@dataclass
class Interpretation:
    intent: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    locale: str = "en"
    confidence: str = "none"          # exact | pattern | contextual
    clarify: str | None = None
    unsupported: str | None = None
    matched: list[str] = field(default_factory=list)
    # context bookkeeping for follow-ups
    referenced: dict[str, Any] = field(default_factory=dict)

    @property
    def is_resolved(self) -> bool:
        return (self.intent is not None and not self.clarify
                and not self.unsupported)


def extract_ids(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for kind, pat in ID_PATTERNS:
        m = pat.search(text)
        if m:
            found[kind] = m.group(0)
    return found


_AMBIG_ARG_KIND = {
    "customer_id": "entity:customer",
    "supplier_id": "entity:supplier",
    "part_no": "entity:part",
    "sales_order_no": "entity:order",
}
_AMBIG_LABELS = {
    "entity:customer": "customer", "entity:supplier": "supplier",
    "entity:part": "product", "entity:order": "sales order",
}


def _context_lookup(context: dict[str, Any] | None, arg: str,
                    intent: str) -> str | None:
    """Resolve a missing argument from conversation state by type."""
    if not context:
        return None
    ref = context.get("referenced") or {}
    kind = _AMBIG_ARG_KIND.get(arg)
    ws = context.get("working_set") or {}
    # CD3-002: prefer the SALIENCE winner (mentions x recency) over the
    # merely-last-mentioned entity; the caller has already ruled out an
    # ambiguous tie. sales_order_no keeps the stricter single-order rule
    # below (a listed set of orders is not 'one order').
    if kind and kind != "entity:order" and not ws.get("ambiguous",
                                                      {}).get(kind):
        for it in ws.get("entities", []):
            if it["kind"] == kind:
                return it["key"]
    if arg == "customer_id":
        return ref.get("customer_id")
    if arg == "supplier_id":
        return ref.get("supplier_id")
    if arg == "part_no":
        return ref.get("part_no")
    if arg == "sales_order_no":
        # 'their' after a customer-orders listing means the same scope,
        # but a single order value needs a concrete order; only adopt a
        # previously discussed single order.
        return ref.get("sales_order_no_single")
    if arg == "profile_id":
        return (ref.get("customer_id") or ref.get("supplier_id")
                or ref.get("part_no"))
    return None


def interpret(question: str,
              context: dict[str, Any] | None = None) -> Interpretation:
    raw = question.strip()
    t = norm(raw)
    res = Interpretation()
    res.locale = "es" if _ES_MARKERS.search(t) else "en"
    ids = extract_ids(raw)
    res.referenced = dict(ids)

    # 1) future-capability screening (before intent matching)
    for name, pat in _FUTURE:
        if pat.search(t):
            res.unsupported = (
                f"answering this requires a capability not implemented in "
                f"EvA v0.1.0 ({name}); no substitute value or guess will "
                f"be produced")
            res.matched.append(f"future:{name}")
            return res

    # 2) all-products-inventory clarification (interface granularity)
    if _ALL_PRODUCTS_INV.search(t) and not ids.get("part_no"):
        res.clarify = (
            "Inventory can be reported for a specific product "
            "(e.g. SYN-PRT-9001). Which product do you mean?")
        res.matched.append("granularity:all_products_inventory")
        return res

    # 3) pattern scoring
    scored: list[tuple[int, str, list[str]]] = []
    for intent, pats, reqs, prio in _RULES:
        hits = sum(1 for p in pats if p.search(t))
        if hits:
            scored.append((prio + hits * 5, intent, reqs))
    if not scored:
        res.clarify = ("I could not map this question to a supported "
                       "business intent. Supported: orders per customer, "
                       "order totals, products purchased, supplier "
                       "purchase orders, invoice tracing, product "
                       "inventory, document search, candidate "
                       "relationships, unresolved references, conflicts, "
                       "freshness and coverage.")
        return res
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        res.clarify = ("Two interpretations fit equally "
                       f"({scored[0][1]} vs {scored[1][1]}). "
                       "Which one do you mean?")
        res.matched.append("tie:" + ",".join(s[1] for s in scored[:2]))
        return res

    _, intent, reqs = scored[0]
    res.intent = intent
    res.matched.append(f"rule:{intent}")
    res.confidence = "pattern"

    args: dict[str, Any] = {}
    for a in reqs:
        if a == "profile_id":
            pid = (ids.get("customer_id") or ids.get("supplier_id")
                   or ids.get("part_no"))
            if pid:
                args["profile_id"] = pid
        elif a in ids:
            args[a] = ids[a]
        else:
            # CD3-002 ambiguous-reference gate: if more than one
            # candidate of this kind was recently discussed and the
            # question does not name one explicitly, the reference is
            # NOT resolved silently — clarify instead.
            kind = _AMBIG_ARG_KIND.get(a)
            amb = (context or {}).get("ambiguous") or {}
            if kind and amb.get(kind):
                cands = ", ".join(amb[kind][:4])
                res.clarify = (
                    f"More than one {_AMBIG_LABELS.get(kind, kind)} was "
                    f"discussed recently ({cands}); refusing to guess "
                    "which one you mean - name it explicitly.")
                res.matched.append("ambiguous_context:" + kind)
                return res
            ctx_v = _context_lookup(context, a, intent)
            if ctx_v is not None and _ANAPHORA.search(t):
                args[a] = ctx_v
                res.confidence = "contextual"
            elif ctx_v is not None and intent in (
                    "total_order_value_for_customer",):
                # follow-up 'total value?' right after a customer question
                args[a] = ctx_v
                res.confidence = "contextual"
    # profile: derive the id_type triple later (planner) from prefix
    if intent == "entity_profile" and "profile_id" in args:
        pid = args.pop("profile_id")
        if pid.upper().startswith("SYN-CLI"):
            args = {"source_system": "ERP-CSV", "id_type": "Customer:ERP",
                    "raw_value": pid}
            reqs = ["source_system", "id_type", "raw_value"]
        elif pid.upper().startswith("SYN-SUP"):
            args = {"source_system": "ERP-CSV", "id_type": "Supplier:ERP",
                    "raw_value": pid}
            reqs = ["source_system", "id_type", "raw_value"]
        elif pid.upper().startswith("SYN-PRT"):
            args = {"source_system": "ERP-CSV", "id_type": "Product:ERP",
                    "raw_value": pid}
            reqs = ["source_system", "id_type", "raw_value"]
        else:
            res.clarify = "Which entity (customer/supplier/product) do you mean?"
            return res
    # invoice id present but no order → clarify (no inference)
    if intent == "invoices_for_order" and "sales_order_no" not in args \
            and ids.get("invoice_no"):
        res.clarify = ("I can trace invoices from a sales order "
                       "(SYN-SO-…). I will not infer an order from an "
                       "invoice number. Which sales order?")
        return res
    # CD-002: documentary-context intent needs a concrete sales order;
    # without one the question is really a document lookup (the complaint
    # itself may be how the order is identified). Never guess an order id.
    if intent == "order_documentary_context" and "sales_order_no" not in args:
        args = {}
        if intent not in [s[1] for s in scored]:
            res.matched.append("fallback:document_search")
        intent = "document_search"
        reqs = []
    if intent == "document_search":
        # The search query is the question text minus terminal
        # punctuation; SOPHiE tokenizes and ranks by term rarity. The
        # query is DATA — quoted per-term before it reaches FTS.
        args = {"query": raw.strip().rstrip("?!.:")}
        if re.search(r"\b(emails?|correos?)\b", t):
            args["doc_type"] = "eml"
        elif re.search(r"\b(polic(y|ies)|politicas?|procedures?|"
                       r"procedimientos?|markdown)\b", t):
            args["doc_type"] = "md"
    missing = [a for a in reqs if a not in args]
    if missing:
        res.clarify = (f"The question needs a concrete "
                       f"{'/'.join(missing)}; none was given and "
                       f"conversation context does not resolve it. "
                       f"I will not guess.")
        res.intent = None   # an unresolved intent must not leak onward
        res.args = args
        return res
    res.args = args
    # keep resolved identifiers for session reference tracking
    for k, v in args.items():
        if k in ("customer_id", "supplier_id", "part_no"):
            res.referenced[k] = v
    return res
