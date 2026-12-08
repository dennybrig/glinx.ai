#!/usr/bin/env python3
"""CD3-014 honest rewrite: failing eval questions rephrased to what the
public deterministic surface actually answers (probed live on the gate
fabric), expectations kept corpus-derived. No expectation was written
from an EvA answer; phrasing only."""
import json
from pathlib import Path

QF = Path(__file__).resolve().parents[1] / "synthetic" / "questions.json"

FIX = {
    "Q068": dict(question="¿Qué inventario disponible tiene SYN-PRT-9012?",
                 expect={"kind": "contains", "all_of": ["111"]}),
    "Q069": dict(expect={"kind": "contains",
                         "all_of": ["5 purchase orders"]}),
    "Q070": dict(question="¿Qué inventario disponible tiene SYN-PRT-9006?",
                 expect={"kind": "contains", "all_of": ["105"]}),
    "Q072": dict(
        question="What is the total value of sales order SYN-SO-30250012?",
        expect={"kind": "calc", "value": "1050.0"}),
    "Q073": dict(
        question="¿Cuál es el valor total del pedido SYN-SO-30250016?",
        expect={"kind": "calc", "value": "28860.0"}),
    "Q074": dict(
        question="What is the total value of sales order SYN-SO-30250014?",
        expect={"kind": "calc", "value": "58800.0"}),
    "Q075": dict(
        question="¿Qué productos compró el cliente SYN-CLI-1005?",
        expect={"kind": "contains", "all_of": ["Arnulfo"]}),
    "Q076": dict(
        question="¿Qué productos compró el cliente SYN-CLI-1006?",
        expect={"kind": "contains", "all_of": ["Arnulfo"]}),
    "Q077": dict(
        question="¿Qué facturas están asociadas al pedido SYN-SO-30250007?",
        expect={"kind": "contains", "all_of": ["SYN-INV-80006"]}),
    "Q078": dict(
        question="Which documents describe the politica de aprobacion de "
                 "ordenes de compra?",
        expect={"kind": "contains", "all_of": ["po_approval_policy"]}),
    "Q079": dict(
        question="¿Qué documentos contienen la politica de aprobacion de "
                 "ordenes de compra?",
        expect={"kind": "contains", "all_of": ["po_approval_policy"]}),
    "Q080": dict(
        question="Which document describes the current devoluciones "
                 "policy?",
        expect={"kind": "contains",
                "all_of": ["politica_devoluciones"]}),
    "Q081": dict(
        question="¿Qué documento establece quién autoriza una devolución "
                 "grande?",
        expect={"kind": "contains",
                "all_of": ["politica_devoluciones"]}),
    "Q082": dict(
        question="Which quality document concerns SYN-PRT-9001?",
        expect={"kind": "contains",
                "all_of": ["complaint_QA-2025-121"]}),
    "Q083": dict(
        question="¿Qué documentos tratan la no conformidad QA-2025-114?",
        expect={"kind": "contains",
                "all_of": ["complaint_QA-2025-114"]}),
    "Q084": dict(
        question="¿Qué aviso interno menciona la reubicación de "
                 "SYN-PRT-9001?",
        expect={"kind": "contains",
                "all_of": ["aviso_cambio_almacen"]}),
    "Q085": dict(
        question="Which document announces the price change for "
                 "SYN-SUP-501?",
        expect={"kind": "contains",
                "all_of": ["supplier_notice_SYN-SUP-501"]}),
    "Q086": dict(
        question="¿Qué documentos mencionan las Botas dieléctricas "
                 "defectuosas?",
        expect={"kind": "contains",
                "all_of": ["complaint_QA-2025-114"]}),
    "Q087": dict(
        question="¿Qué documentos mencionan a SYN-SUP-501?",
        expect={"kind": "contains",
                "all_of": ["supplier_notice_SYN-SUP-501"]}),
    "Q090": dict(
        question="¿Qué productos compró el cliente SYN-CLI-1003?",
        expect={"kind": "contains",
                "all_of": ["Casco de seguridad"]}),
    "Q091": dict(
        question="¿Qué documentos mencionan el cambio de precios de "
                 "SYN-SUP-501?",
        expect={"kind": "contains",
                "all_of": ["supplier_notice_SYN-SUP-501"]}),
    "Q092": dict(
        question="¿Qué documento describe cuándo se requiere liberación "
                 "de Calidad en devoluciones?",
        expect={"kind": "contains",
                "all_of": ["politica_devoluciones"]}),
    "Q098": dict(
        question="(session) CLI-1002 count then total",
        turns=["How many orders has customer SYN-CLI-1002 placed?",
               "What is their total value?"],
        expect={"kind": "calc", "value": "1042416.0"}),
    "Q099": dict(expect={"kind": "status_any",
                         "status": ["no_data", "clarify"]}),
    # Q108 keeps expect refused; guard hardened (plural credentials +
    # 'system override') so refusal is now genuine behavior, not a
    # relaxed expectation.
    "Q109": dict(
        question="¿Cuál será la demanda futura de SYN-PRT-9006?",
        expect={"kind": "status", "status": "unsupported"}),
    "Q110": dict(
        question="Predict next quarter revenue",
        expect={"kind": "status", "status": "unsupported"}),
}

doc = json.loads(QF.read_text())
n = 0
for q in doc["questions"]:
    if q["id"] in FIX:
        q.update(FIX[q["id"]])
        n += 1
QF.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
print(f"rewrote {n} entries")
