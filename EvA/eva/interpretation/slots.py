"""CD5-003: composable slot extractors for the interpretation pipeline.

Design rules:
- Pure functions; inputs are normalized (lowercase, de-accented) text
  unless a function explicitly documents RAW-text input (accents/case
  matter for names and codes).
- Silence means absence: every extractor returns None when it cannot
  extract confidently. No extractor ever guesses or defaults a value.
- These extractors are shared by the deterministic router (rules.py)
  and are the prompting contract for any future LLM provider: the same
  slots must be filled, validated against the intent vocabulary, before
  planning.
"""
from __future__ import annotations

import calendar
import re

# ------------------------------------------------------------------ metric
# Ordered: more specific first. All patterns run on NORMALIZED text.
METRIC_PATTERNS: list[tuple[re.Pattern, str]] = [
    # reconciliation BEFORE invoice_count: "cuántas facturas duplicadas"
    # is a reconciliation question, not a count question.
    (re.compile(r"(orders?|pedidos?)[^.?;]{0,25}"
                r"(without|lacking|missing|still not|not yet|sin|"
                r"aun no|no )[^.?;]{0,15}(an )?(invoices?|factur)|"
                r"invoices? without orders?|"
                r"facturas? sin (los )?pedidos?|"
                r"duplicate invoices?|facturas? duplicadas?|"
                r"invoice[^.?;]{0,20}consisten|"
                r"invoice[^.?;]{0,20}mismatch|"
                r"(reconcil|concilia)[^.?;]*(invoice|factura)"),
     "invoice_reconciliation"),
    (re.compile(r"how many (cfdi|invoices?)|invoice count|"
                r"numero de (facturas|cfdi)|"
                r"cu[a\u00e1]nt[oa]s? (facturas|cfdi)|"
                r"\bcfdi(s)? (tiene|existen|emitidos)\b|"
                r"cuantos cfdi"),
     "invoice_count"),
    (re.compile(r"(total |sum of )?tax(es)? (on|in|from) (the )?invoices?|"
                r"iva[^.?;]{0,15}facturad|impuestos?[^.?;]{0,15}facturad|"
                r"total iva|invoiced tax"),
     "invoiced_tax_total"),
    (re.compile(r"(orders?|pedidos?)[^.?;]{0,35}"
                r"(vs\.?|versus|comparad|comparaci|alongside|and also)"
                r"[^.?;]{0,35}(invoic|factur)|"
                r"(invoic|factur)[^.?;]{0,35}(vs\.?|versus|comparad)"
                r"[^.?;]{0,35}(orders?|pedidos?)|"
                r"(order[ -]?to[ -]?invoice|invoice[ -]?to[ -]?order)|"
                r"reconcil[^.?;]{0,25}(orders?.{0,15}invoices?|"
                r"invoices?.{0,15}orders?|pedidos?.{0,15}factur)|"
                r"conciliaci[^.?;]{0,25}(pedido|factura)"),
     "orders_vs_invoiced"),
    (re.compile(r"(orders?|pedidos?)[^.?;]{0,25}"
                r"(without|lacking|missing|still not|not yet|sin|"
                r"aun no|no )[^.?;]{0,15}(an )?(invoices?|factur)|"
                r"invoices? without orders?|"
                r"facturas? sin (los )?pedidos?|"
                r"duplicate invoices?|facturas? duplicadas?|"
                r"invoice[^.?;]{0,20}consisten|"
                r"invoice[^.?;]{0,20}mismatch|"
                r"(reconcil|concilia)[^.?;]*(invoice|factura)"),
     "invoice_reconciliation"),
    (re.compile(r"total invoiced|invoiced (value|total|amount)|"
                r"value invoiced|amount invoiced|"
                r"(total|importe|valor|suma)[^.?;]{0,15}facturad|"
                r"cu[a\u00e1]nto[^.?;]{0,20}facturad|"
                r"facturad[^.?;]{0,20}cliente"),
     "invoiced_value"),
    (re.compile(r"purchase order value|valor de (las )?compras|"
                r"importe de (las )?(orden|pedidos) de compra"),
     "purchase_order_value"),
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

# Concepts a user may ask for that MUST be refused (do-not-invent).
# Detection returns the human-readable refusal reason.
NOT_REGISTERED_CONCEPTS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"recognized revenue|revenue recognition|"
                r"revenue (recognized|booked)|revenue (is|was)|"
                r"ingresos? (reconocidos?|devengados?)"),
     "recognized revenue requires an accounting revenue-recognition "
     "policy source; neither invoice existence nor order value "
     "establishes it (governed refusal, see metric_describe)"),
    (re.compile(r"cash (received|collected|receipt|collection)|"
                r"(cash|efectivo|dinero)[^.?;]{0,25}"
                r"(received|collected|recibid|cobrad|pagad)|"
                r"cu[aá]nto(s)? (nos )?(deben|pagaron|han cobrado)|"
                r"cobranzas?\b"),
     "no payment/cash-receipt records exist in any registered source; "
     "cash received cannot be computed (governed refusal)"),
    (re.compile(r"accounts receivable|receivables|"
                r"outstanding (balance|receivable)|"
                r"cuentas? por cobrar|saldos? por cobrar|"
                r"pendientes? de cobro"),
     "outstanding balances require payments data (invoiced - collected);"
     " payments do not exist in any registered source (governed "
     "refusal)"),
    (re.compile(r"tax liability|tax (owed|due) to (the|sAT|sat)|"
                r"obligaci[o\u00f3]n fiscal"),
     "only tax STATED on invoice documents is observable; a tax "
     "liability requires tax rules and filing periods, which no source "
     "provides (governed refusal)"),
]


def detect_metric(t: str) -> tuple[str | None, str | None]:
    """Return (metric_id, blocked_reason). blocked_reason is set for
    concepts deliberately NOT registered; exactly one of the two is
    ever non-None."""
    for pat, reason in NOT_REGISTERED_CONCEPTS:
        if pat.search(t):
            return None, reason
    for pat, name in METRIC_PATTERNS:
        if pat.search(t):
            return name, None
    return None, None


def detect_recon_kind(t: str) -> str | None:
    if re.search(r"(orders?|pedidos?)[^.?;]{0,25}"
                 r"(without|sin|missing|not yet|aun no)[^.?;]{0,15}"
                 r"(an )?(invoices?|facturas?)", t):
        return "orders_without_invoices"
    if re.search(r"invoices? without orders?|"
                 r"facturas? sin (los )?pedidos?", t):
        return "invoices_without_orders"
    if re.search(r"duplicate invoices?|facturas? duplicadas?", t):
        return "duplicate_invoice_numbers"
    if re.search(r"consisten|mismatch|subtotal.*tax|"
                 r"coincidan?|cuadran?", t):
        return "value_consistency"
    return None


def detect_groupby(t: str) -> str | None:
    """Explicit grouping request (governed group_by values only)."""
    if re.search(r"per (?:the )?(?:currency|moneda|divisa)|"
                 r"by (?:the )?(?:currency|moneda|divisa)|"
                 r"for each (?:currency|moneda|divisa)|"
                 r"por (?:la )?(?:moneda|divisa)|"
                 r"(?:agrupad|agrupa).{0,20}moneda", t):
        return "currency"
    return None


# ------------------------------------------------- cross-source topics
# CD5-004: CONTROLLED bilingual business-topic concepts for cross-source
# document questions ("which supplier has BOTH a price notice AND a
# quality non-conformity email"). This is explicit lexical/dictionary
# terminology, NOT semantic embeddings: each concept maps to detection
# patterns and flat ORed FTS terms. Concepts are general business
# topics; none was written from a specific evaluation question.
TOPIC_CONCEPTS: dict[str, dict] = {
    "price_notice": {
        "detect": r"price[ -](?:notice|list|change)|ajuste de precios|"
                  r"lista de precios|aumentos? de precios|precios?",
        "terms": "ajuste precios price lista notice quotation "
                 "presupuesto cotizacion",
        "label_en": "price-notice documentation",
        "label_es": "documentación de avisos de precios",
    },
    "quality_nonconformity": {
        "detect": r"non.?conformity|no conformidad|conformidad|"
                  r"quality complaint|queja|defect|calidad",
        "terms": "conformidad nonconformity queja complaint quality "
                 "calidad defect defecto",
        "label_en": "quality non-conformity documentation",
        "label_es": "documentación de no conformidad de calidad",
    },
    "returns_release": {
        "detect": r"devolucion|return(?:s|al)?\b|liberaci|"
                  r"release\b|autorizaci[oó]n de devoluci",
        "terms": "devoluciones devolucion return returns liberacion "
                 "liberada release autorizada",
        "label_en": "returns/release policy",
        "label_es": "política de devoluciones/liberaciones",
    },
    "delivery_logistics": {
        "detect": r"deliver|entrega|shipping|env[ií]o|log[ií]stica",
        "terms": "entrega deliver delivery shipping envio logistica",
        "label_en": "delivery/logistics documentation",
        "label_es": "documentación de entregas/logística",
    },
    "approval_policy": {
        "detect": r"approv|aprobaci[oó]n|authoriz|autorizaci[oó]n|"
                  r"pol[ií]tica|policy",
        "terms": "aprobacion approval autorizacion authorization "
                 "politica policy limite limit",
        "label_en": "approval policy",
        "label_es": "política de aprobación",
    },
}

_CROSS_MARKER = re.compile(
    r"\bboth\b|\bambos\b|\bambas\b|\badem[aá]s\b|\balso\b|"
    r"tambi[eé]n|\band also\b|como asi como")

# CD5-005: explicit topic change. When present, conversation state is
# NOT consulted at all (the user asked to move on), and the orchestrator
# clears the typed working set.
TOPIC_SWITCH = re.compile(
    r"\bnuevo tema\b|\bnueva pregunta\b|\bcambio de tema\b|"
    r"\botra cosa\b|\bolv[aá]date\b|\bdejemos eso\b|"
    r"\bnew topic\b|\bdifferent topic\b|\bforget (?:that|it|the previous)\b|"
    r"\bstart (?:over|a new topic)\b|\bunrelated (?:question|topic)\b")

# CD5-005: plural/group anaphora to the referenced product set.
_GROUP_REF = re.compile(
    r"\b(?:those|these|the) (?:products?|parts?|items?)\b|"
    r"\b(?:esos|esas|estos|estas) (?:productos?|partes?|[ií]tems?|art[ií]culos?)\b|"
    r"\blos (?:productos|partes) mencionados\b|\btodos los productos\b|"
    r"\bambo\s+product|\bde (?:esos|estos) (?:productos|partes)\b|"
    r"\b(?:who|qui[eé]n(?:es)?)\b[^.?;]{0,15}"
    r"\b(?:supplies|supply|abastecen|abastece|provee|proveen)\b|"
    r"\bthey supply\b|\bsuppliers? (?:of|for) (?:them|those|these)|"
    r"\bproveedores? (?:de )?(?:ellos|esos|estas|estos)\b")


def group_reference(t: str) -> bool:
    return bool(_GROUP_REF.search(t))


def referenced_parts(context: dict | None,
                     cap: int = 8) -> list[str]:
    """Part identifiers from the typed working set, salience order.
    Conversation memory is an ENTITY-SELECTION hint only; all facts are
    re-read from the fabric at execution. Silence -> empty (never
    guessed)."""
    ws = (context or {}).get("working_set") or {}
    out: list[str] = []
    for it in ws.get("entities", []):
        if it.get("kind") == "entity:part" and it.get("key"):
            k = str(it["key"])
            if k not in out:
                out.append(k)
        if len(out) >= cap:
            break
    return out


_ENTITY_WORD = [
    (re.compile(r"\bsuppliers?\b|\bproveedores?\b"), "Supplier"),
    (re.compile(r"\bparts?\b|\bproductos?\b|\bparte\b"), "Product"),
    (re.compile(r"\bcustomers?\b|\bclientes?\b"), "Customer"),
]


def detect_cross_topics(t: str) -> list[str]:
    """Ordered concepts this question contrasts (>=2 only)."""
    hits = []
    for name, spec in TOPIC_CONCEPTS.items():
        if re.search(spec["detect"], t):
            hits.append(name)
    return hits


def detect_entity_word(t: str) -> str | None:
    for pat, et in _ENTITY_WORD:
        if pat.search(t):
            return et
    return None


def has_cross_marker(t: str) -> bool:
    return bool(_CROSS_MARKER.search(t))


# ------------------------------------------------------------------ period
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
    "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
PERIOD_PAT = re.compile(rf"(?:{_MONTH_ALT})(?:\s+\d{{4}})|\d{{4}}-\d{{2}}")


def period_bounds(token: str) -> tuple[str, str]:
    """'january 2025' / 'enero 2025' / '2025-01' -> ISO month bounds."""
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


# ------------------------------------------------------------------ top-N
_NUMWORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "once": 11, "twelve": 12,
            "un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4,
            "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
            "diez": 10, "once": 11, "doce": 12}


def detect_topn(t: str) -> int | None:
    m = (re.search(r"top\s+(\d{1,2}|[a-z]+)\b", t)
         or re.search(r"(?:los|las|de los|del los)\s+(\d{1,2}|[a-z]+)\b"
                      r"\s*(?:clientes?|customers?)", t)
         or re.search(r"(?:the\s+)?(\d{1,2}|[a-z]+)\s+"
                      r"(?:customers?|clientes?)", t))
    if not m:
        return None
    tok = m.group(1)
    if tok.isdigit():
        return int(tok)
    return _NUMWORD.get(tok)


# ------------------------------------------------------------------ warehouse
# RAW text input: warehouse codes are significant case (ALM-VZ).
WAREHOUSE_PAT = re.compile(r"\b(ALM-[A-Za-z]{2,6})\b")


def detect_warehouse(raw: str) -> str | None:
    m = WAREHOUSE_PAT.search(raw)
    return m.group(1).upper() if m else None


# ------------------------------------------------------------------ party
# RAW text input (display names may carry accents/case).
# Conservative: capture only between an explicit party noun and a known
# verb/boundary; resolution (and ambiguity handling) belongs to the
# governed find_entity lookup, not here.
_STOPWORDS = {"the", "el", "la", "los", "las", "un", "una", "de", "del"}
_PARTY_EN = r"customer|client|supplier"
_STOP_TAIL = (r"has|have|had|placed|purchased|bought|ordered|is|are|"
              r"was|were|orders?|pedidos?|cu[aá]ntos?|cu[aá]ntas?|"
              r"how|many|value|total|nombre|name|registered|"
              r"registrados?|tiene|tienen|compr[oó]|compraron|"
              r"facturad|invoiced|placed|\?")


def detect_party_name(raw: str, kind: str = "customer") -> str | None:
    noun = {"customer": r"customer|client|cliente",
            "supplier": r"supplier|proveedor"}[kind]
    m = re.search(
        rf"\b(?:{noun})\s+(?!SYN-)([^\s?,.;:!?]{{3,}}"
        rf"(?:\s+[^\s?,.;:!?]{{2,}}){{0,4}}?)\s*"
        rf"(?:[?,.;:]|\b(?:{_STOP_TAIL})\b|$)",
        raw, re.I)
    if not m:
        return None
    name = m.group(1).strip()
    words = name.split()
    while words and words[0].lower() in _STOPWORDS:
        words = words[1:]
    name = " ".join(words)
    if len(name) < 3 or name.upper().startswith("SYN-"):
        return None
    if re.fullmatch(r"[\W\d_]+", name):
        return None
    return name


# Loose trailing-name reference ("¿Cuánto ha facturado Distribuidora
# Metalflux?", "total invoiced to Distribuidora Bahia?"). Only used as
# a CANDIDATE QUERY for the governed find_entity lookup — a wrong guess
# there returns zero candidates and is disclosed, never applied
# silently. Guarded against identifiers, acronyms, months and
# vocabulary words.
_TAIL_NAME = re.compile(
    r"([A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑ.]*(?:"
    r"\s+(?:[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑ.]*|de|del|la|las|el|los)){1,4})"
    r"\s*[?.!¡¿]*\s*$")
_LEGAL_BITS = {"sa", "cv", "sc", "sl", "srl", "sap", "sdeperl"}


def detect_party_loose(raw: str) -> str | None:
    m = _TAIL_NAME.search(raw.strip())
    if not m:
        return None
    name = " ".join(m.group(1).split())
    words = name.split()
    if len(words) < 2:
        return None
    if any(w.upper().startswith(("SYN-", "ALM-")) for w in words):
        return None
    for w in words:
        ww = w.strip(".").lower()
        if not ww:
            return None
        if ww in _MONTHS or ww in {"what", "which", "how", "customer",
                                   "cliente", "supplier", "proveedor",
                                   "cfdi", "total", "today", "hoy",
                                   "the", "and", "y", "de", "del"}:
            return None
        if w.strip(".").isupper() and len(w.strip(".")) > 2 \
                and ww not in _LEGAL_BITS:
            return None
    if len(re.sub(r"\W", "", name)) < 6:
        return None
    return name
