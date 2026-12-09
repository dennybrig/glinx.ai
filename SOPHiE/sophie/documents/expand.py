"""CD5-006: versioned controlled bilingual query expansion (lexical).

This is DICTIONARY expansion, not semantic retrieval: every term added
to a query comes from an explicit, auditable vocabulary file. No
embeddings, no learned similarity. Expansion NEVER applies to queries
containing exact identifiers (identifier lookups must fail honestly
rather than drift to 'similar' documents).

Design:
  * fold(): Unicode accent folding (query-side; the corpus is largely
    accent-free while questions are not).
  * LEXICON v1: business vocabulary pairs (en <-> es), file-versioned.
    Generic terms only; no document-specific strings, no fixture ids.
  * expand_query(): raw tokens first, then folded + equivalent terms.
    Raw-language coverage is reported separately so the caller can
    rank native-language hits above cross-language ones.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata

LEXICON_VERSION = "glinx-biz-lex-1"
_STOP = {
    "the", "and", "for", "with", "from", "what", "which", "who",
    "whom", "does", "did", "are", "was", "were", "have", "has",
    "not", "but", "that", "this", "into", "according", "above",
    "cuan", "como", "donde", "sobre", "esta", "este", "los", "las",
    "una", "unos", "que", "quien", "quienes", "para", "por", "del",
    "son", "ser", "hay", "con", "conforme", "segun", "tiene",
    "tienen", "fue", "fueron", "era", "debe", "deben",
}
_PAIRS = [
    # generic enterprise / business vocabulary (bidirectional)
    ("approval", "authorize", "policy", "double", "aprobacion",
     "autorizar", "politica", "doble"),
    ("purchase order", "orden de compra"),
    ("sales order", "pedido de venta"),
    ("invoice", "factura"),
    ("payment", "pago"),
    ("return", "returns", "devolucion", "devoluciones"),
    ("refund", "reembolso"),
    ("threshold", "umbral"),
    ("effective", "effective date", "vigente", "vigencia",
     "fecha de vigencia"),
    ("warehouse", "almacen", "bodega"),
    ("relocate", "reubicar", "reubicaran", "trasladar"),
    ("transfer", "transferir"),
    ("notice", "aviso"),
    ("price", "precio"),
    ("unit price", "precio unitario"),
    ("supplier", "proveedor"),
    ("customer", "cliente"),
    ("complaint", "queja", "reclamacion"),
    ("non-conformity", "nonconformity", "no conformidad"),
    ("quality", "calidad"),
    ("inspection", "inspeccion"),
    ("unit", "units", "unidad", "unidades"),
    ("defect", "defective", "defecto", "defectos"),
    ("helmet", "helmets", "casco", "cascos"),
    ("boots", "botas"),
    ("dielectric", "dielectricas", "dilectricas"),
    ("procedure", "procedimiento"),
    ("manager", "gerente"),
    ("director", "direcion", "direccion"),
    ("head of purchasing", "jefe de compras"),
    ("authorization", "autorizacion"),
    ("delivery", "entrega"),
    ("works", "construction", "obras"),
    ("report", "reported", "reporto", "reportar"),
    ("document", "documento"),
    ("email", "correo"),
    ("amount", "monto", "importe"),
    ("total", "total"),
    ("part", "part number", "parte", "numero de parte"),
    ("product", "producto"),
    ("account", "cuenta"),
    ("open", "abierta", "abierto"),
    ("closed", "cerrada", "cerrado"),
    ("replacement", "reemplazo", "reposicion"),
    ("safety", "seguridad"),
    ("safety helmet", "casco de seguridad", "cascos de seguridad"),
    ("current", "current revision", "vigente"),
    ("follow-up", "seguimiento"),
    ("revision", "revision", "reversion"),
    ("superseded", "reemplazada", "reemplaza"),
    ("value", "valor"),
    # generic vocabulary added after CD5-006 train-split tuning
    ("discrepancy", "discrepancies", "discrepancia", "discrepancias"),
    ("quantity", "cantidad"),
    ("vendor", "vendors"),
    ("reference", "references", "referencia", "referencias"),
    ("urgent", "urgente"),
    ("crack", "cracks", "grieta", "grietas"),
    ("response", "reply", "respuesta", "respond"),
    ("move", "moving", "mover", "moverse", "reubicacion"),
    ("cancel", "cancelled", "cancelation", "cancelacion", "cancelado"),
    ("fake", "falsified", "falsificada", "falsificado"),
    ("detachment", "desprendimiento"),
    ("vest", "vests", "chaleco", "chalecos"),
    ("lens", "lenses", "lente", "lentes"),
    ("supplier", "suppliers", "proveedor", "proveedores",
     "vendor", "vendors"),
]
_PHRASES: dict[str, set[str]] = {}
_WORDS: dict[str, set[str]] = {}
for _grp in _PAIRS:
    _phr = tuple(p for p in _grp if " " in p)
    _wrds = set()
    for p in _grp:
        if " " in p:
            _wrds.update(p.split())
        else:
            _wrds.add(p)
    for p in _phr:
        _PHRASES.setdefault(p, set()).update(_grp)
    for w in _wrds:
        _WORDS.setdefault(w, set()).update(_grp)

_LEX_PATH = os.path.join(os.path.dirname(__file__),
                         "lexicon_biz_v1.json")


def fold(s: str) -> str:
    """Accent-fold (NFD, drop combining marks), lowercase."""
    d = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in d if unicodedata.category(c)
                   != "Mn").lower()


def _build_lexicon() -> dict:
    words: dict[str, set[str]] = {}
    phrases: dict[str, set[str]] = {}
    for grp in _PAIRS:
        grp_f = {fold(p) for p in grp}
        for p in grp:
            pf = fold(p)
            if " " in pf:
                phrases.setdefault(pf, set()).update(grp_f)
            else:
                words.setdefault(pf, set()).update(grp_f)
        # NOTE: phrase fragments are deliberately NOT injected as word
        # keys ('unit' alone must not pull in the 'unit price' group's
        # Spanish side): whole phrases match through the phrases map,
        # keeping word-level symmetry auditable.
    return {"version": LEXICON_VERSION,
            "kind": "controlled bilingual business lexicon (lexical; "
                    "no embeddings, no learned similarity)",
            "words": {k: sorted(v) for k, v in sorted(words.items())},
            "phrases": {k: sorted(v) for k, v in sorted(
                phrases.items())}}


def load_lexicon(path: str | None = None) -> dict:
    p = path or _LEX_PATH
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def write_lexicon(path: str | None = None) -> str:
    p = path or _LEX_PATH
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(_build_lexicon(), fh, ensure_ascii=False, indent=1,
                  sort_keys=True)
    return p


_ID_RE = re.compile(r"\b[a-z]{2,}(?:-[a-z0-9]*)*\d[a-z0-9-]*\b", re.I)


def has_identifier(query: str) -> bool:
    return bool(_ID_RE.search(query or ""))


def expand_query(query: str, lex: dict | None = None
                 ) -> dict:
    """Return {'raw': [...folded raw terms...],
    'terms': [all FTS-safe terms incl. equivalents],
    'added': [terms not present in raw], 'phrases': [expansions]}.

    Identifier queries are returned RAW (never expanded): exact-
    identifier safeguards demand that a miss stays a miss.

    A/B hook: GLINX_LEX_EXPAND=0 disables dictionary expansion
    (baseline measurement only; the disclosure fields keep reporting
    expanded=False)."""
    lex = lex or _build_lexicon()
    q = fold(query or "")
    if has_identifier(query or ""):
        toks = re.findall(r"\w+", q, re.UNICODE)
        toks = [t for t in toks if len(t) >= 2]
        return {"raw": toks, "terms": toks, "added": [],
                "phrases": [], "expanded": False,
                "identifier": True,
                "reason": "identifier query: expansion suppressed"}
    if os.environ.get("GLINX_LEX_EXPAND", "1") == "0":
        toks = [t for t in re.findall(r"\w+", q, re.UNICODE)
                if len(t) >= 3]
        raw = list(dict.fromkeys(t for t in toks if t not in _STOP))
        return {"raw": raw, "terms": raw, "added": [],
                "phrases": [], "expanded": False,
                "identifier": False,
                "reason": "expansion disabled (A/B baseline)"}
    toks = [t for t in re.findall(r"\w+", q, re.UNICODE)
            if len(t) >= 3]
    raw = list(dict.fromkeys(t for t in toks if t not in _STOP))
    terms = list(raw)
    phrases: list[str] = []
    for phrase, group in lex["phrases"].items():
        if re.search(rf"\b{re.escape(phrase)}\b", q):
            for v in group:
                if v == phrase:
                    continue
                if " " in v:
                    if v not in phrases:
                        phrases.append(v)
                elif v not in terms:
                    terms.append(v)
    for t in raw:
        for v in lex["words"].get(t, ()):  # equivalents
            if " " not in v and v not in terms:
                terms.append(v)
    added = [t for t in terms if t not in raw]
    return {"raw": raw, "terms": terms, "added": added,
            "phrases": phrases, "expanded": bool(added or phrases),
            "reason": "controlled bilingual lexicon "
                      f"{lex['version']}",
            "identifier": has_identifier(query or "")}


def expansion_match_expr(exp: dict) -> str | None:
    """FTS5 match expression for the FULL expansion (raw folded terms
    as quoted phrases, equivalents additionally as prefix wildcards to
    absorb inflection). None when nothing was added or the query is
    identifier-scoped (never broaden an identifier lookup)."""
    if not exp.get("expanded") or exp.get("identifier"):
        return None
    parts: list[str] = []
    for t in exp["raw"]:
        if re.fullmatch(r"\w+", t):
            parts.append(f'"{t}"')
    for t in exp["terms"]:
        if t in exp["raw"] or not re.fullmatch(r"\w+", t):
            continue
        pref = t[:max(4, len(t) - 2)]
        parts.append(f'"{t}" OR {pref}*')
    for ph in exp["phrases"]:
        if re.fullmatch(r"\w+(?: \w+)+", ph):
            parts.append(f'"{ph}"')
    if not parts:
        return None
    return " OR ".join(parts[:24])
