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

from . import slots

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
    r"\b(este|esta|estos|estas|esa|esas|esos|su|sus|dicho|dicha|menciona"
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

# CD3-007 period parsing: month names in both locales
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
    "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_PERIOD_PAT = re.compile(
    rf"(?:{_MONTH_ALT})(?:\s+\d{{4}})|\d{{4}}-\d{{2}}")
_METRIC_WORDS = [
    (re.compile(r"purchase order value|valor de (las )?compras|"
                r"importe de (las )?(orden|pedidos) de compra"),
     "purchase_order_value"),
    (re.compile(r"invoiced value|value invoiced|valor facturado|"
                r"importe facturado"), "invoiced_value"),
    (re.compile(r"sales order value|order value|valor (de )?(los )?"
                r"pedidos|ventas totales|valor de ventas"),
     "sales_order_value"),
    (re.compile(r"(number|count) of orders|\border count\b|"
                r"numero de pedidos|cantidad de pedidos"),
     "order_count"),
    (re.compile(r"inventory (quantity|available)|cantidad "
                r"disponible|inventario disponible"),
     "inventory_available_qty"),
]

_NUMWORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4,
            "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
            "diez": 10}


def _period_bounds(token: str) -> tuple[str, str]:
    """'january 2025' / 'enero 2025' / '2025-01' -> ISO month bounds."""
    import calendar
    t = token.strip()
    m = re.match(r"(\d{4})-(\d{2})$", t)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        mm = re.match(rf"({_MONTH_ALT})\s+(\d{{4}})", t)
        if not mm:
            raise ValueError(f"unparsable period {token!r}")
        mo, y = _MONTHS[mm.group(1)], int(mm.group(2))
    last = calendar.monthrange(y, mo)[1]
    return (f"{y:04d}-{mo:02d}-01", f"{y:04d}-{mo:02d}-{last:02d}")


# (intent, patterns, required_args, priority) — all patterns match on
# normalized (lowercase, de-accented) text. Higher priority wins ties.
_RULES: list[tuple[str, list[re.Pattern], list[str], int]] = [
    ("count_orders_for_customer",
     [re.compile(r"(how many|cu[aá]ntos|number of|cu[aá]ntas)\s+\w*\s*"
                 r"(orders?|pedidos?|ventas?)"),
      # CD4-002 (paraphrase track): noun-form counts
      re.compile(r"(order|pedido)s?\s+count\b|\bnumero de pedidos\b|"
                 r"\bcantidad de pedidos\b")],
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
                 r"[^.;?]*\b(sales order|pedido|orden)\b"),
      # CD4-002 (paraphrase track): "how much is sales order X for in
      # total?" — total arrives AFTER the order noun
      re.compile(r"how much\b[^.;?]*\b(sales order|order|pedido)\b")],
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
                 r"cantidad disponible|existencias)"),
      # CD5-003: unit-count phrasings ("¿cuántas unidades hay
      # disponibles?", "how many units are available")
      re.compile(r"(cu[aá]ntas?|how many)\s+\w*\s*unidades?\b|"
                 r"\bunits?\s+(available|in stock)|"
                 r"\bdisponibles?\b[^.?;]*\b(syn-prt|haya|hay)\b|"
                 r"hay\s+\w*\s*disponibles?")],
     ["part_no"], 16),
    ("entity_profile",
     [re.compile(r"(tell me about|profile|details? of|dime (sobre|acerca)|"
                 r"perfil|informaci[oó]n (sobre|de))"
                 r"(?:\s+(?:the|a|an|un|una|of|del|de|la|el|for|para))*\s+"
                 r"(customer|cliente|supplier|proveedor|product|producto)"),
      # CD4-002 (paraphrase track): identity-form and ES noun-form
      re.compile(r"who is\b[^.;?]*\b(customer|cliente|supplier|"
                 r"proveedor|product|producto)\b"),
      re.compile(r"quien (es|son)\b[^.;?]*(customer|cliente|supplier|"
                 r"proveedor|producto|product)"),
      re.compile(r"datos (del|de la|de)\s*(customer|cliente|supplier|"
                 r"proveedor|producto|product)"),
      # CD5-003: copular identity form ("What product is SYN-PRT-9006?")
      re.compile(r"what (the )?(product|producto|part|pieza|customer|"
                 r"cliente|supplier|proveedor) (is|are|was|were)\b"),
      re.compile(r"qu[eé]\s+(?:el|la)?\s*(producto|cliente|proveedor|"
                 r"product|part)\s+(es|era)\b")],
     ["profile_id"], 25),
    # ---- CD5-003: governed financial intelligence + composite identity
    ("financial_metric",
     [re.compile(r"total[^.?;]{0,25}invoiced"),
      re.compile(r"invoiced (for|to|value|total|amount)"),
      re.compile(r"how (many|much)[^.?;]{0,25}(invoice|cfdi)|"
                 r"invoice (count|total)|"
                 r"(number|count) of (cfdi|invoices?)"),
      re.compile(r"(total|importe|valor|suma)[^.?;]{0,15}facturad"),
      re.compile(r"facturad[^.?;]{0,20}cliente"),
      re.compile(r"cu[aá]nt[oa]s?\s+(facturas|cfdi)|"
                 r"cfdi[^.?;]{0,25}(cliente|tiene|emitid|registrad)"),
      re.compile(r"orders? (without|lacking|missing|not yet) "
                 r"(an )?invoices?|pedidos?\s+(sin|aun no)\s*factur|"
                 r"invoices? without orders?|"
                 r"facturas? sin (los )?pedidos?"),
      re.compile(r"cu[aá]nto[^.?;]{0,20}factur"),
      re.compile(r"duplicate invoices?|facturas? duplicadas?"),
      re.compile(r"(reconcil|concilia)[^.?;]*(invoice|factura|orders?|"
                 r"pedidos?)"),
      re.compile(r"invoice[^.?;]*consisten|invoice[^.?;]*mismatch"),
      re.compile(r"(orders?|pedidos?)[^.?;]{0,30}(vs\.?|versus|compar)"
                 r"[^.?;]{0,30}(invoic|factur)")],
     [], 24),
    ("customer_summary",
     [re.compile(r"(nombre|name)[^.?;]{0,30}(cliente|customer)"
                 r"[^.?;]*(cu[aá]ntos|cu[aá]ntas|how many|pedidos|orders)"),
      re.compile(r"(cu[aá]ntos|how many)[^.?;]*(pedidos|orders)[^.?;]*"
                 r"(nombre|name)[^.?;]*(cliente|customer)"),
      re.compile(r"(customer|cliente)[^.?;]*\b(name|nombre)\b[^.?;]*"
                 r"(order|pedido|how many|cu[aá]ntos)")],
     [], 24),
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
                 r"mu[eé]strame|cu[eé]ntame|hablame|explícame|explicame|"
                 r"describe|look up|pull up|open|read|qu[eé]|cu[aá]les|"
                 r"busca[rk]?|busquen|"
                 r"encuentra|muestra[rk]?)\s+\w*[^.?;]*\b"
                 r"(document\w*|documentos?|emails?|correos?|notas?\b|"
                 r"notes?|avisos?|notices?|polic(?:y|ies)|politicas?|"
                 r"procedimientos?|procedures?|complaints?|quejas?)\b"),
      re.compile(r"\b(document\w*|documentos?|emails?|correos?|notices?|"
                 r"avisos?)\b[^.?;]*(mention|mentioning|containing|"
                 r"contain|about|regarding|that|que|mencionan?|contienen|"
                 r"sobre)"),
      re.compile(r"what does the (email|policy|notice|note) say|"
                 r"qu[eé] (dice|dicen) (el|la|los|las) "
                 r"(correo|documento|aviso|politica|nota)"),
      # CD4-002 (paraphrase track): declarative noun-phrase lookups
      re.compile(r"^\s*(document\w*|documentos?)\s+(de|of|on|sobre)\b"),
      # CD5-006: fact-shaped questions about governed documents even
      # when the question omits the word 'document' (who must
      # authorize..., how many units showed defects..., which product
      # does the non-conformity concern...)
      re.compile(r"\b(qui[eé]n|qui[eé]nes|who|whom)\b[^.?;]*"
                 r"(autoriz|approv|devol|return)"),
      re.compile(r"(cu[aá]nt[oa]s?|how many)[^.?;]*(defect|defecto|"
                 r"defectuoso|damaged|da[nñ]ad)|seg[uú]n[^.?;]*"
                 r"(inspecci|seguimiento|revisi[oó]n|correo|email)"),
      re.compile(r"(qu[eé] producto|what product|which product)"
                 r"[^.?;]*(no conformidad|non.?conformity|afecta|"
                 r"affects|complaint|queja)"),
      re.compile(r"no conformidad[^.?;]*(producto|product)")],
     [], 26),
    ("complaint_inventory_research",
     [re.compile(r"(complaint|queja|non.?conformity|no conformidad|"
                 r"quality|calidad)[^?.;]*(product|producto)"
                 r"[^?.;]*(inventory|inventario|stock|available|"
                 r"disponible)"),
      re.compile(r"(inventory|inventario|stock)[^?.;]*"
                 r"(product|producto)[^?.;]*(complaint|queja|"
                 r"quality|calidad)"),
      re.compile(r"(product|producto)[^?.;]*(complaint|queja|"
                 r"quality|calidad)[^?.;]*(inventory|inventario|"
                 r"stock|available|disponible)")],
     [], 35),
    ("metric_period_comparison",
     [re.compile(r"(compare|compara\w*)[^?.;]*(between|entre)"),
      re.compile(r"(change|cambio|difference|diferencia|delta)"
                 r"[^?.;]*(between|entre)")],
     [], 36),
    ("top_customers_with_products",
     [re.compile(r"top\s+\w+\s+customers?[^?.;]*"
                 r"(product|purchas|compr)"),
      re.compile(r"(los|las)\s+\w+\s+clientes[^?.;]*"
                 r"(producto|compr)"),
      re.compile(r"(highest|mayor)[^?.;]*clientes?[^?.;]*producto"),
      # "the five customers with the highest ... value ... retrieve
      # their purchased products" — no literal 'top' needed
      re.compile(r"customers?[^?.;]*(highest|top|largest|biggest|"
                 r"mayor)[^?.;]*(value|amount|valor)"
                 r"[^?.;]*(product|purchas|compr)")],
     [], 40),
    ("top_customers_by_value",
     [re.compile(r"top\s+\w+\s+customers?"),
      re.compile(r"(highest|largest|biggest|mayor|mayores)"
                 r"[^?.;]*customer[^?.;]*(value|sales|order)"),
      re.compile(r"(los|las)\s+\w+\s+clientes[^?.;]*"
                 r"(mayor|mayores|alto)[^?.;]*(valor|importe|ventas)")],
     [], 38),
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
    # CD4-006: data-quality intelligence.
    ("data_quality",
     [re.compile(r"(what problems? (exist|are there)|problems? (with|in) "
                 r"(our|the|my) (enterprise |business )?data|data "
                 r"(quality|problems?|issues?)|quality of (our|the|my) "
                 r"data|is (our|the) data (good|clean|reliable)|"
                 r"qu[eé] problemas (hay|existen)|problemas? (en|con) "
                 r"(nuestros|los|el) datos|calidad de (los|nuestros|la) "
                 r"datos|defectos? en (los|nuestros) datos)")],
     [], 31),
    # CD4-007: anomaly & discrepancy signals (routes to anomaly_scan,
    # which carries the never-a-fraud-conclusion limitation).
    ("anomaly_report",
     [re.compile(r"(anomal(?:y|ies)|discrepanc(?:y|ies)|unusual "
                 r"(?:records|transactions|activity)|unusual "
                 r"[^.?;]{0,20}?\b(records|transactions|activit"
                 r"(?:y|ies)))"),
      re.compile(r"(needs? (?:human )?investigation|"
                 r"requiring investigation)"),
      re.compile(r"(anomal[ií]as|discrepancias?|actividad inusual|"
                 r"registros inusuales|inusual[^.?;]{0,20}?"
                 r"(registros|actividad))")],
     [], 34),
    # CD4-009: knowledge-generation comparison ("what changed since",
    # "compare generations"). Distinct from metric_period_comparison
    # (metric values between business periods): this is about the
    # KNOWLEDGE fabric changing between committed generations.
    ("knowledge_generation_comparison",
     [re.compile(r"(what|everything)[^?.;]{0,25}(changed|differ)"
                 r"[^?.;]*(since|desde|between the (last|previous)|"
                 r"generation)"),
      re.compile(r"(changed|differences?)[^?.;]*(generation|sync|"
                 r"ingest|build)"),
      re.compile(r"(compare|comparison of|compar\w*)[^?.;]*"
                 r"(generation|generaci[oó]n)"),
      re.compile(r"(generaci[oó]n|generation)[^?.;]*"
                 r"(compare|comparison|changed|diff|diferencia|"
                 r"cambi)"),
      re.compile(r"(qu[eé]|what)[^?.;]{0,25}(ha cambiado|cambi[oó]|"
                 r"is new|nuevo|novedad)[^?.;]*(desde|since)")],
     [], 37),
    ("dq_findings_detail",
     [re.compile(r"(which|what) (specific )?(purchasing |sales |business "
                 r"|enterprise )?(records|rows|sources?|fuentes)"
                 r".*(supplier|proveedor|stale|obsolescen|cannot be "
                 r"(identified|recognized)|no se (puede|pueden) "
                 r"(identificar|reconocer)|data.quality|"
                 r"problema de calidad|sin (proveedor|identificaci))"
                 r"|qu[eé] registros.*(referenc|proveedor|identific)")],
     [], 33),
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
    # CD5-005: an explicit topic change means conversation state must
    # NOT leak into this turn (precedence over any salience score).
    if slots.TOPIC_SWITCH.search(t):
        context = None
        res.matched.append("topic_switch")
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

    # 1b) CD5-003: do-not-invent pre-screen. Concepts deliberately NOT
    # in the governed metric registry are refused with the registry
    # reason before any nearest-intent coercion.
    for pat, reason in slots.NOT_REGISTERED_CONCEPTS:
        if pat.search(t):
            res.unsupported = "this asks for " + reason
            res.matched.append("not_registered:pre-screen")
            return res

    # 1c) CD5-004: cross-source shared-topic lookup. Requires an
    # explicit conjunction marker, an explicit entity noun, and TWO
    # distinct controlled topics — the intersection semantics are then
    # unambiguous and fully governed downstream. Anything less specific
    # keeps flowing through the normal scored routing.
    if slots.has_cross_marker(t):
        topics = slots.detect_cross_topics(t)
        ent = slots.detect_entity_word(t)
        if len(topics) >= 2 and ent:
            res.intent = "shared_documentary_topic"
            res.args = {"entity_type": ent,
                        "topic_a": topics[0], "topic_b": topics[1]}
            res.confidence = "pattern"
            res.matched.append(
                f"cross_source:{topics[0]}+{topics[1]}:{ent}")
            res.referenced = {}
            return res

    # 1d) CD5-005: group anaphora to the referenced product set
    # ("how much inventory of those products?", "who supplies them?").
    # The GROUP explicitly takes all recalled parts (no singular tie
    # block); facts are re-read from the fabric at execution.
    if context and slots.group_reference(t):
        parts = slots.referenced_parts(context)
        gid = None
        if re.search(r"inventar|existenci|stock|cu[aá]ntas unidades|"
                     r"how (much|many).{0,25}(inventor|stock|units)", t):
            gid = "inventory_for_referenced"
        elif re.search(r"supplier|proveedor|abastece|abastecen|"
                       r"supplies|provee|proveen", t):
            gid = "suppliers_for_referenced"
        if gid and parts:
            res.intent = gid
            res.args = {"part_nos": parts}
            if gid == "inventory_for_referenced":
                wh = slots.detect_warehouse(raw)
                if wh:
                    res.args["warehouse"] = wh
            res.confidence = "contextual"
            res.matched.append(f"group_ref:{gid}:{len(parts)}")
            return res
        if gid and not parts:
            res.clarify = (
                "No product group has been referenced in this "
                "conversation yet; name the products or the document "
                "that mentions them. I will not guess.")
            res.matched.append("group_ref:empty")
            return res

    # 2) all-products-inventory clarification (interface granularity);
    # NOT when a complaint-research question legitimately spans several
    # products (CD3-007 composite intent)
    if _ALL_PRODUCTS_INV.search(t) and not ids.get("part_no") \
            and not re.search(r"queja|calidad|complaint|quality", t):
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
    # ---- CD3-007 argument derivation for the composite intents -------
    if intent in ("top_customers_by_value",
                  "top_customers_with_products"):
        n = None
        m = (re.search(r"top\s+(\d{1,2}|one|two|three|four|five|six|"
                       r"seven|eight|nine|ten)\b", t)
             or re.search(r"(?:los|las|del los|de los)\s+(\d{1,2}|un|"
                          r"una|dos|tres|cuatro|cinco|seis|siete|ocho|"
                          r"nueve|diez)\b", t)
             or re.search(r"(?:the\s+)?(\d{1,2}|one|two|three|four|"
                          r"five|six|seven|eight|nine|ten)\s+"
                          r"(?:customers?|clientes?)", t))
        if m:
            tok = m.group(1)
            n = int(tok) if tok.isdigit() else _NUMWORD[tok]
        if n is None:
            n = 5
        if not 1 <= n <= 10:
            res.clarify = ("Bounded top-N investigation is capped at 10 "
                           "customers; name a number from 1 to 10.")
            res.matched.append("bounded:n")
            return res
        args = {"n": n}
        toks = _PERIOD_PAT.findall(t)
        if len(toks) == 1:
            df, dt = _period_bounds(toks[0])
            args["date_from"], args["date_to"] = df, dt
        elif len(toks) > 1:
            res.clarify = ("A top-N ranking accepts a single period; this "
                           "question named several. Which one period?")
            res.matched.append("period:ambiguous")
            return res
    elif intent == "metric_period_comparison":
        toks = _PERIOD_PAT.findall(t)
        metric = next((name for pat, name in _METRIC_WORDS
                       if pat.search(t)), None)
        if len(toks) < 2:
            res.clarify = ("A period comparison needs TWO explicit "
                           "periods (e.g. 'January 2025 and February "
                           f"2025'); found {len(toks)}. I will not "
                           "invent a baseline period.")
            res.matched.append("periods:insufficient")
            return res
        if len(toks) > 2:
            res.clarify = ("More than two periods were named; which two "
                           "should be compared?")
            res.matched.append("periods:too-many")
            return res
        if metric is None:
            res.clarify = ("Which governed metric should be compared? "
                           "Supported: sales_order_value, invoiced_value, "
                           "order_count, purchase_order_value, "
                           "inventory_available_qty.")
            res.matched.append("metric:unspecified")
            return res
        (af, at_), (bf, bt) = (_period_bounds(toks[0]),
                               _period_bounds(toks[1]))
        args = {"metric": metric, "period_a_from": af,
                "period_a_to": at_, "period_b_from": bf,
                "period_b_to": bt}
    elif intent == "complaint_inventory_research":
        args = {"query": raw.strip().rstrip("?!.:")}
    # ---- CD5-003: governed financial + composite-identity derivation --
    elif intent == "financial_metric":
        metric, blocked = slots.detect_metric(t)
        if blocked:
            res.unsupported = "this asks for " + blocked
            res.matched.append("not_registered:financial")
            res.intent = None
            return res
        if metric is None:
            res.clarify = ("I matched a financial question but could not "
                           "identify WHICH governed metric. Supported: "
                           "invoice_count, invoiced_value, "
                           "invoiced_tax_total, orders_vs_invoiced, "
                           "invoice_reconciliation. I will not guess one.")
            res.matched.append("metric:unspecified")
            res.intent = None
            return res
        args = {"metric": metric}
        if "customer_id" in ids:
            args["customer_id"] = ids["customer_id"]
        else:
            nm = slots.detect_party_name(raw, "customer")
            if not nm:
                nm = slots.detect_party_loose(raw)
                if nm:
                    res.matched.append("party_name:loose-tail")
            if nm:
                args["party_name"] = nm
                res.matched.append("party_name:customer")
        toks = slots.PERIOD_PAT.findall(t)
        if len(toks) == 1:
            df, dt_ = slots.period_bounds(toks[0])
            args["date_from"], args["date_to"] = df, dt_
        elif len(toks) > 1:
            res.clarify = ("A metric query takes a single period; this "
                           "question named several. To compare two "
                           "periods ask: 'compare <metric> between "
                           "January 2025 and February 2025'.")
            res.matched.append("period:ambiguous")
            res.intent = None
            return res
        if metric == "invoice_reconciliation":
            args["recon_kind"] = slots.detect_recon_kind(t) or "all"
        # CD5-005: contextual time period ("same period as before",
        # "ese mismo periodo") — only when the question explicitly
        # anaphorizes a period AND the working set holds the filters.
        if ("date_from" not in args and context
                and re.search(r"same period|mismo periodo|aquel periodo|"
                              r"ese periodo|the same dates|esas mismas "
                              r"fechas|that same window", t)):
            flt = ((context.get("working_set") or {}).get("filters")
                   or [])
            df = next((f.split("=", 1)[1] for f in reversed(flt)
                       if f.startswith("date_from=")), None)
            dt = next((f.split("=", 1)[1] for f in reversed(flt)
                       if f.startswith("date_to=")), None)
            if df or dt:
                if df:
                    args["date_from"] = df
                if dt:
                    args["date_to"] = dt
                res.matched.append("period:contextual")
                res.confidence = "contextual"
        gb = slots.detect_groupby(t)
        if gb:
            args["group_by"] = gb
    elif intent == "customer_summary":
        args = {}
        if "customer_id" in ids:
            args["customer_id"] = ids["customer_id"]
        else:
            ctx = _context_lookup(context, "customer_id", intent)
            amb = (context or {}).get("ambiguous") or {}
            if amb.get("entity:customer") and not ids.get("customer_id"):
                res.clarify = ("Several customers were discussed "
                               "recently; name the one you mean — I "
                               "will not guess.")
                res.matched.append("ambiguous_context:entity:customer")
                res.intent = None
                return res
            if ctx:
                args["customer_id"] = ctx
                res.confidence = "contextual"
            else:
                nm = slots.detect_party_name(raw, "customer")
                if not nm:
                    nm = slots.detect_party_loose(raw)
                if nm:
                    args["party_name"] = nm
                    res.matched.append("party_name:customer")
                else:
                    res.clarify = ("Which customer? Give the display name "
                                   "or the SYN-CLI-… identifier; I will "
                                   "not guess.")
                    res.matched.append("customer:unspecified")
                    res.intent = None
                    return res
    if intent == "inventory_for_product":
        wh = slots.detect_warehouse(raw)
        if wh:
            args["warehouse"] = wh
            res.matched.append("warehouse:" + wh)
    missing = [a for a in reqs if a not in args]
    if missing:
        # CD5-003: a party NAME (not identifier) is a legitimate
        # reference: resolve it through the governed find_entity lookup
        # downstream. Ambiguity is handled there — never by guessing.
        _party_arg = {"customer_id": "customer", "supplier_id": "supplier"}
        for a in list(missing):
            kind = _party_arg.get(a)
            if kind:
                nm = slots.detect_party_name(raw, kind)
                if nm:
                    args["party_name"] = nm
                    missing.remove(a)
                    res.matched.append(f"party_name:{kind}")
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
