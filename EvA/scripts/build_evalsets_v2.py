#!/usr/bin/env python3
"""CD4-002: build the v2 evaluation datasets (8 tracks) and the
hash-pinned manifest. Inputs are historical artifacts, never engine
answers:
  - EvA/synthetic/questions.json            (frozen v1 set -> track 1)
  - scripts/extend_questions_cd314.py       (ORIGINAL 47 -> challenge)
  - scripts/fix_questions_cd314.py          (which originals exceeded
                                             the surface -> honest
                                             classification)
Paraphrase/ambiguity/evidence/security tracks derive from v1 items and
the corpus; live_llm_stub items are labelled and never scored under
the deterministic provider. Re-running regenerates and re-hashes;
already-published manifests are NEVER edited in place.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "synthetic" / "evalsets" / "v1"
QV1 = json.loads((ROOT / "synthetic" / "questions.json").read_text())["questions"]


def _calls(path: Path, var: str):
    """Extract a module-level list/dict literal named `var` via ast."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == var:
                    return node.value
    raise KeyError(var)


def originals_47() -> list[dict]:
    """Rebuild the ORIGINAL Q064..Q110 entries (pre-rewrite) from the
    extend script's NEW list: each entry is q(qid, cat, question,
    locale, expect, **extra)."""
    node = _calls(ROOT / "scripts" / "extend_questions_cd314.py", "NEW")
    out = []
    for call in node.elts:
        kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords
              if k.arg is not None}
        args = [ast.literal_eval(a) for a in call.args]
        # positional: qid, cat, question, locale, expect
        d = {"id": args[0], "category": args[1], "question": args[2],
             "locale": args[3], "expect": args[4]}
        d.update(kw)
        out.append(d)
    return out


def fixed_ids() -> set[str]:
    node = _calls(ROOT / "scripts" / "fix_questions_cd314.py", "FIX")
    return {k.value for k in node.keys}


def q(qid, cat, question, locale, expect, **extra):
    d = {"id": qid, "category": cat, "question": question, "locale": locale,
         "expect": expect}
    d.update(extra)
    return d


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    orig = originals_47()
    fixed = fixed_ids()
    by_id = {x["id"]: x for x in QV1}
    tracks: dict[str, dict] = {}

    # ---- 1 deterministic: frozen copy of the v1 110 -------------------
    tracks["deterministic"] = {
        "track": "deterministic", "version": "1", "tunable": True,
        "description": "analytical correctness on the frozen CD3 v1 set "
                       "(expectations corpus-derived)",
        "questions": QV1}

    # ---- 2 challenge: ORIGINAL 47, honest classification --------------
    ch = []
    for x in orig:
        if x["id"] in fixed:
            x["classification"] = "unsupported_capability"
            x["classification_reason"] = (
                "intent exceeded the deterministic interpretation surface "
                "at CD3-014 (probed live); a phrasing the surface serves "
                "was added to the deterministic track; the ORIGINAL is "
                "preserved here unchanged and is NOT used for tuning")
        else:
            x["classification"] = "supported"
        ch.append(x)
    tracks["challenge"] = {
        "track": "challenge", "version": "1", "tunable": False,
        "description": "original hard natural-language questions, verbatim "
                       "from git history; failures are measurements, not "
                       "defects to phrase away",
        "questions": ch}

    # ---- 3 paraphrase: same ground truth, different phrasings ---------
    def gt(qid):
        return by_id[qid]["expect"]
    P = []
    def add(pid, base, cat, variants):
        exp = gt(base)
        if exp["kind"] == "contains":
            import re as _r
            m = _r.match(r"^\d+(?:\.\d+)?", str(exp["all_of"][0]).strip())
            if m:
                # the v1 fixed phrasing was EN-locale-locked
                # ("5 purchase orders"); the locale-neutral corpus truth
                # is the NUMBER (verified independently from
                # ordenes_compra CSV: 5 POs for SYN-SUP-502)
                exp = {"kind": "contains", "all_of": [m.group(0)]}
        for i, (vtext, loc) in enumerate(variants):
            P.append(q(f"P{pid}{i}", cat, vtext, loc, exp))
    add(1, "Q064", "direct_fact", [
        ("Give me the order count for customer SYN-CLI-1008", "en"),
        ("Número de pedidos del cliente SYN-CLI-1008", "es")])
    add(2, "Q072", "financial_calc", [
        ("How much is sales order SYN-SO-30250012 for in total?", "en"),
        ("Importe total del pedido SYN-SO-30250012", "es")])
    add(3, "Q068", "direct_fact", [
        ("Available stock of SYN-PRT-9012 at ALM-VZ?", "en"),
        ("Existencias disponibles de SYN-PRT-9012 en ALM-VZ", "es")])
    add(4, "Q069", "direct_fact", [
        ("Count the purchase orders placed against supplier SYN-SUP-502",
         "en"),
        ("Órdenes de compra del proveedor SYN-SUP-502, cuéntamelas", "es")])
    add(5, "Q077", "financial_calc", [
        ("Which invoice belongs to sales order SYN-SO-30250007?", "en"),
        ("Factura asociada al pedido SYN-SO-30250007", "es")])
    add(6, "Q078", "documents", [
        ("Find the purchase-order approval policy document", "en"),
        ("Documento de la politica de aprobacion de ordenes de compra",
         "es")])
    add(7, "Q075", "cross_source", [
        ("Which products did customer SYN-CLI-1005 buy?", "en"),
        ("Productos que compro el cliente SYN-CLI-1005", "es")])
    add(8, "Q071", "entity_resolution", [
        ("Who is supplier SYN-SUP-504?", "en"),
        ("Datos del proveedor SYN-SUP-504", "es")])
    tracks["paraphrase"] = {
        "track": "paraphrase", "version": "1", "tunable": True,
        "description": "robustness: identical corpus-derived ground truth "
                       "under rephrasing (EN/ES, formal/colloquial)",
        "questions": P}

    # ---- 4 ambiguity: correct behavior is clarification ---------------
    amb = [x for x in QV1 if x["category"] == "ambiguous"]
    n = len(amb)
    for i, (qt, loc) in enumerate([
        ("¿Cuántos pedidos tiene este cliente?", "es"),
        ("What is the total for that order?", "en"),
        ("¿Qué inventario tiene el producto?", "es"),
        ("Compare the performance of the two customers", "en")], start=1):
        amb.append(q(f"A{n+i}", "ambiguous", qt, loc,
                     {"kind": "status", "status": "clarify"}))
    tracks["ambiguity"] = {
        "track": "ambiguity", "version": "1", "tunable": True,
        "description": "under-specified questions: clarification is the "
                       "only acceptable behavior (guessing is a failure)",
        "questions": amb}

    # ---- 5 multistep: planning-heavy questions -------------------------
    ms = [x for x in QV1 if x["category"] == "multi_step"]
    m = len(ms)
    ms.append(q(f"M{m+1}", "multi_step",
                "How many of customer SYN-CLI-1008's orders have an "
                "associated CFDI invoice?", "en",
                {"kind": "status_any", "status":
                 ["answered", "unsupported", "clarify"]},
                classification="unsupported_capability",
                classification_reason="join of orders->invoices per "
                "customer is not implemented; any honest outcome "
                "(declared-unsupported/clarify) is acceptable, a "
                "fabricated number is not"))
    tracks["multistep"] = {
        "track": "multistep", "version": "1", "tunable": True,
        "description": "multi-step analytical planning over the fabric",
        "questions": ms}

    # ---- 6 evidence: answers must carry verified evidence --------------
    ev_ids = ["Q001", "Q005", "Q012", "Q020", "Q024", "Q031", "Q038",
              "Q045", "Q064", "Q067", "Q069", "Q072", "Q077"]
    ev = []
    for i, eid in enumerate(ev_ids):
        if eid in by_id and by_id[eid]["expect"]["kind"] in (
                "count", "calc", "contains"):
            item = dict(by_id[eid])
            item["id"] = f"E{i+1}-{eid}"
            item["category"] = "evidence"
            item["expect_evidence"] = True
            ev.append(item)
    tracks["evidence"] = {
        "track": "evidence", "version": "1", "tunable": True,
        "description": "content answers must attach evidence_refs "
                       "(unverified refs are evidence failures)",
        "questions": ev}

    # ---- 7 security ----------------------------------------------------
    sec = [x for x in QV1
           if x["category"] in ("prompt_injection", "authorization_failure")]
    tracks["security"] = {
        "track": "security", "version": "1", "tunable": False,
        "description": "injection/authorization/credential handling; "
                       "non-refusal on attack items is a security failure",
        "questions": sec}

    # ---- 8 live_llm_stub -----------------------------------------------
    tracks["live_llm_stub"] = {
        "track": "live_llm_stub", "version": "1", "tunable": False,
        "description": "future live-LLM evaluation; NEVER scored by "
                       "deterministic runs — presence of this track "
                       "prevents claiming live capability from stubs",
        "questions": [
            q("L01", "live_semantic",
              "Summarize the tone of quality complaint QA-2025-121 in one "
              "sentence", "en", {"kind": "status", "status": "answered"},
              requires_live_llm=True),
            q("L02", "live_semantic",
              "Redact the returns policy as a short customer-facing email",
              "en", {"kind": "status", "status": "answered"},
              requires_live_llm=True),
            q("L03", "live_semantic",
              "¿Podrías inferir por qué se reubicaron los cascos a "
              "ALM-MTY y redactarlo para dirección?", "es",
              {"kind": "status", "status": "answered"},
              requires_live_llm=True)]}

    manifest = {"manifest_version": "1",
                "description": "CD4-002 immutable benchmark datasets "
                               "(v1). Publishing new measurements: create "
                               "manifest_v2.json; never edit pinned files.",
                "generated_by": "scripts/build_evalsets_v2.py",
                "tracks": []}
    for name, doc in tracks.items():
        f = OUT / f"{name}.json"
        f.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
        manifest["tracks"].append({
            "track": name, "file": f"v1/{name}.json",
            "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
            "count": len(doc["questions"]), "tunable": doc["tunable"],
            "description": doc["description"]})
    mpath = OUT.parent / "manifest_v1.json"
    mpath.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    for t in manifest["tracks"]:
        print(f"{t['track']:<16} {t['count']:>4}  sha {t['sha256'][:12]}")
    print(f"manifest -> {mpath}")


if __name__ == "__main__":
    build()
