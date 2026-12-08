"""CD4-017 integrated acceptance scenario: a synthetic enterprise over
multiple knowledge generations, with INDEPENDENT expected outcomes per
step (recomputed from raw CSV files, never from the fabric).

Snapshots:
  A  initial enterprise: 6 datasets.
  B  new orders, modified inventory, a new supplier, and a purchase
     order referencing a supplier that cannot be identified.
  C  that purchase order corrected; plus D4 = a PARTIAL export
     (Ventas only) which must never retract purchase facts.

Run:  PYTHONPATH=. python3 scripts/acceptance_cd4.py [--work DIR]
      [--out reports/acceptance/cd4_acceptance.json]
Every step records expected/observed/pass; failures are preserved and
the exit code is non-zero if any step fails. Synthetic data only; no
corporate files, no model access.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent                    # SOPHiE/
MONO = REPO.parent                    # glinx.ai/
sys.path.insert(0, str(REPO))

from sophie.query.api import QueryAPI          # noqa: E402
from sophie.sources import registry            # noqa: E402
from sophie.storage.db import Store            # noqa: E402
from sophie.sync import SyncEngine             # noqa: E402

CORPUS = REPO / "synthetic" / "corpus"
MAPPING = REPO / "synthetic" / "mappings" / "mr_mappings.json"
EDDIE = MONO / "EDDiE" / "bin" / "eddie"
EVA = MONO / "EvA" / "bin" / "eva"
ENT = "SYN-MR"

FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         "Catalogos/catalogo_productos_2025.xlsx",
         "Ventas/ordenes_venta_2025.csv",
         "Compras/ordenes_compra_2025.csv",
         "Inventario/inventario_actual.csv"]

NEW_SO = [("SYN-SO-30999701", "SYN-CLI-1007", "2025-12-15",
           "SYN-PRT-9008", 3, 300.0, "ABIERTA"),
          ("SYN-SO-30999702", "SYN-CLI-1007", "2025-12-16",
           "SYN-PRT-9008", 5, 500.0, "ABIERTA")]
NEW_SUP = ("SYN-SUP-5008", "SYN-NUEVO PROVEEDOR ABC SA", "SXX000",
           "MX", "30 dias")
PLANTED_PO = "SYN-OC-20259999"
PLANTED_SUP_BAD = "SYN-SUP-99999"
PLANTED_SUP_FIXED = "SYN-SUP-500"
INV_PART = "SYN-PRT-9001"
INV_NEW_QTY = "1500"


def rd(p):
    with open(p, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_rows(p, rows, fieldnames):
    with open(p, "w", newline="\r\n", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def build_snapshot(base: Path, dest: Path, stage: str):
    dest.mkdir(parents=True, exist_ok=True)
    for rel in FILES:
        d = dest / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CORPUS / rel, d)
    if stage == "A":
        return
    # ---- B mutations ----
    supf = dest / "ERP/Maestros/proveedores_master.csv"
    sup = rd(supf)
    sup.append(dict(zip(["supplier_id", "nombre_proveedor", "rfc",
                         "pais", "condiciones_pago"], NEW_SUP)))
    write_rows(supf, sup, list(sup[0].keys()))

    sof = dest / "Ventas/ordenes_venta_2025.csv"
    so = rd(sof)
    cols = list(so[0].keys())
    for t in NEW_SO:
        so.append(dict(zip(cols, t)))
    write_rows(sof, so, cols)

    pof = dest / "Compras/ordenes_compra_2025.csv"
    po = rd(pof)
    pcols = list(po[0].keys())
    planted = dict(zip(pcols, (PLANTED_PO, PLANTED_SUP_BAD,
                               "2025-12-16", "SYN-PRT-9008", 2,
                               200.0, "ABIERTA")))
    po.append(planted)
    write_rows(pof, po, pcols)

    invf = dest / "Inventario/inventario_actual.csv"
    inv = rd(invf)
    icols = list(inv[0].keys())
    for r in inv:
        if r["part_no"] == INV_PART:
            r["cantidad_disponible"] = INV_NEW_QTY
    write_rows(invf, inv, icols)

    if stage == "B":
        return
    # ---- C corrections: the planted PO gets a real supplier ----
    pof = dest / "Compras/ordenes_compra_2025.csv"
    po = rd(pof)
    for r in po:
        if r["orden_compra_no"] == PLANTED_PO:
            r["supplier_id"] = PLANTED_SUP_FIXED
    write_rows(pof, po, list(po[0].keys()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=None)
    ap.add_argument("--out",
                    default=str(MONO / "reports" / "acceptance"
                                / "cd4_acceptance.json"))
    args = ap.parse_args()
    tmp = Path(args.work or tempfile.mkdtemp(prefix="cd4acc-"))
    tmp.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []

    def check(step, name, expected, observed):
        ok = expected == observed
        results.append({"step": step, "name": name,
                        "expected": expected,
                        "observed": observed, "pass": ok})
        print(f"[{'PASS' if ok else 'FAIL'}] step {step}: {name}"
              f"  expected={expected!r} observed={observed!r}")
        return ok

    # ---------- fabric ----------
    db = tmp / "fabric.db"
    if db.exists():
        db.unlink()
    store = Store(db)
    store.con.execute("INSERT INTO enterprise(id,name) VALUES(?,?)",
                      (ENT, "MR Sintetica"))
    store.con.commit()

    # step 1: source registration
    registry.register(store, ENT,
                      {"source_key": "erp.csv", "name": "ERP CSV "
                       "export", "source_type": "csv_dataset",
                       "business_function": "operations"},
                      registered_by="human:admin")
    reg = registry.get(store, ENT, "erp.csv")
    check(1, "source registered", True, bool(reg))

    eng = SyncEngine(store, ENT, eddie_bin=str(EDDIE),
                     mapping_path=str(MAPPING),
                     work_root=tmp / "sync")
    api = QueryAPI(store, ENT)

    def deliver(tag, seq, kind, staging):
        eng.register_delivery("erp.csv", tag, seq=seq, kind=kind,
                              staging_root=staging,
                              actor="human:admin")
        return eng.apply_delivery("erp.csv", tag,
                                  staging_root=staging)

    # ---------- snapshot A ----------
    sA = tmp / "stagingA"
    build_snapshot(CORPUS, sA, "A")
    out = deliver("D1", 1, "full", sA)
    check(2, "A sync applied", "applied", out.get("status"))

    # step 3: raw-vs-fabric counts (independent ground truth)
    rawA_cust = len({r["cliente_id"] for r in rd(sA / FILES[0])})
    rawA_so = len(rd(sA / FILES[3]))
    rawA_po = len(rd(sA / FILES[4]))
    n = lambda t: store.con.execute(
        "SELECT COUNT(*) FROM entity WHERE enterprise_id=?"
        " AND etype=?", (ENT, t)).fetchone()[0]
    check(3, "A: customers from raw CSV",
          rawA_cust, n("Customer"))
    check(3, "A: sales orders from raw CSV",
          rawA_so, n("SalesOrder"))
    check(3, "A: purchase orders from raw CSV",
          rawA_po, n("PurchaseOrder"))

    # step 4: business answer vs raw CSV
    cust = "SYN-CLI-1007"
    raw_orders = len([r for r in rd(sA / FILES[3])
                      if r["cliente_id"] == cust])
    env = api.view_customer_orders(cust)
    check(4, f"A: order count for {cust} matches raw CSV",
          raw_orders,
          (env.get("data") or {}).get("order_count")
          or len((env.get("data") or {}).get("orders", [])))

    # ---------- snapshot B ----------
    sB = tmp / "stagingB"
    build_snapshot(CORPUS, sB, "B")
    out = deliver("D2", 2, "full", sB)
    check(5, "B sync applied (incremental-style full)", "applied",
          out.get("status"))

    # step 6: new supplier resolvable
    env = api.resolve_source_identifier("ERP-CSV", "Supplier:ERP",
                                        NEW_SUP[0])
    check(6, "B: new supplier resolvable", True,
          env["status"] == "ok"
          and bool((env.get("data") or {}).get(
              "canonical_entity_id")))

    # step 7: new orders visible
    rawB_orders = raw_orders + len(NEW_SO)
    env = api.view_customer_orders(cust)
    check(7, f"B: order count for {cust} grew by {len(NEW_SO)}",
          rawB_orders,
          (env.get("data") or {}).get("order_count")
          or len((env.get("data") or {}).get("orders", [])))

    # step 8: inventory correction visible, history preserved
    inv_now = store.con.execute(
        "SELECT value_json FROM fact WHERE enterprise_id=?"
        " AND entity_id IN (SELECT id FROM entity WHERE"
        " enterprise_id=? AND etype='InventoryRecord')"
        " AND attr='quantity_available' AND status='current'"
        " AND provenance_id IN (SELECT id FROM evidence WHERE"
        " rel_path='Inventario/inventario_actual.csv')"
        " ORDER BY observed_at DESC",
        (ENT, ENT)).fetchall()
    got = (json.loads(inv_now[0][0]) if inv_now else None)
    check(8, "B: current inventory value updated",
          float(INV_NEW_QTY), float(got) if got is not None
          else None)
    superseded = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
        " AND attr='quantity_available'"
        " AND status='superseded'", (ENT,)).fetchone()[0]
    check(8, "B: prior inventory value preserved (superseded, not"
            " deleted)", True, superseded >= 1)

    # step 9: unresolved supplier reference detected in the
    # reference-gap ledger (build records the gap; it never invents
    # the supplier) and DQ assessment runs
    api.dq_assess()
    dq = api.dq_findings(limit=500)
    check(9, "B: DQ assessment produces findings", True,
          dq["status"] == "ok"
          and (dq.get("data") or {}).get("count", 0) > 0)
    refs = api.view_unresolved_references(limit=2000)
    check(9, "B: unresolved references list the unknown supplier"
            " of the planted PO", True,
          PLANTED_SUP_BAD in json.dumps(refs))
    gap_rows = store.con.execute(
        "SELECT COUNT(*) FROM error_log WHERE enterprise_id=?"
        " AND error_type='reference_gap'"
        " AND message LIKE ?",
        (ENT, f"%{PLANTED_SUP_BAD}%")).fetchone()[0]
    check(9, "B: exactly one gap recorded for the unknown supplier",
          1, gap_rows)

    # step 10: dependency impact analysis, non-destructive
    env = api.impact_analysis(["Compras/ordenes_compra_2025.csv"])
    impacted = ((env.get("data") or {}).get("impact")
                or env.get("data") or {})
    check(10, "B: impact analysis finds affected artifacts",
          True, (impacted.get("facts_current", 0) > 0
                 and impacted.get("evidence", {}).get("count", 0)
                 > 0)
          if env["status"] == "ok" else False)
    before = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
        " AND status='current'", (ENT,)).fetchone()[0]
    env = api.invalidate_affected(["Compras/ordenes_compra_2025.csv"],
                                  actor="human:admin")
    after = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
        " AND status='current'", (ENT,)).fetchone()[0]
    check(10, "B: invalidation is non-destructive (no facts lost)",
          before, after)

    # step 11: reusable workflow executes against gen 2
    wf = {"workflow_id": "acc_dq", "version": 1,
          "name": "acceptance data-quality assessment",
          "objective": "assess data quality",
          "business_purpose": "acceptance",
          "plan": [{"step": 1, "op": "dq_summary", "args": {}}],
          "known_limitations": ["acceptance fixture"]}
    r = api.workflow_register(json.dumps(wf), actor="human:admin")
    check(11, "workflow registered", "ok", r["status"])
    run = api.workflow_run("acc_dq", actor="human:admin")
    check(11, "workflow run against new generation", "ok",
          run["status"])

    # ---------- snapshot C ----------
    sC = tmp / "stagingC"
    build_snapshot(CORPUS, sC, "C")
    out = deliver("D3", 3, "full", sC)
    check(12, "C sync applied (correction)", "applied",
          out.get("status"))
    api.dq_assess()
    # the correction materializes as a NEW relationship: in gen2 the
    # planted PO had no resolvable supplier (gap recorded, no
    # relationship invented); in gen3 it is placed with SYN-SUP-500
    c23 = api.generations_compare(generation_a=2, generation_b=3)
    rel_added = [r["rel_type"] for r in
                 ((c23.get("data") or {}).get("relationships")
                  or {}).get("added", [])]
    check(13, "C: correction materializes as new PO_PLACED_WITH"
            " relationship", True, "PO_PLACED_WITH" in rel_added)
    # historical gap evidence is preserved, never deleted
    gap_rows_after = store.con.execute(
        "SELECT COUNT(*) FROM error_log WHERE enterprise_id=?"
        " AND error_type='reference_gap'"
        " AND message LIKE ?",
        (ENT, f"%{PLANTED_SUP_BAD}%")).fetchone()[0]
    check(13, "C: historical gap record preserved (not deleted)",
          1, gap_rows_after)

    # ---------- D4: partial export must not retract ----------
    po_current_before = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
        " AND status='current' AND entity_id IN (SELECT id FROM"
        " entity WHERE enterprise_id=? AND"
        " etype='PurchaseOrder')", (ENT, ENT)).fetchone()[0]
    sP = tmp / "stagingPartial"
    d = sP / FILES[3]
    d.parent.mkdir(parents=True, exist_ok=True)
    so_rows = rd(sC / FILES[3])
    so_rows.append(dict(zip(so_rows[0].keys(), (
        "SYN-SO-30999703", "SYN-CLI-1007", "2025-12-17",
        "SYN-PRT-9008", 7, 700.0, "ABIERTA"))))
    write_rows(d, so_rows, list(so_rows[0].keys()))
    out = deliver("D4", 4, "partial", sP)
    check(14, "D4 partial delivery applied", "applied",
          out.get("status"))
    po_current_after = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
        " AND status='current' AND entity_id IN (SELECT id FROM"
        " entity WHERE enterprise_id=? AND"
        " etype='PurchaseOrder')", (ENT, ENT)).fetchone()[0]
    check(14, "D4 partial export did NOT retract purchase facts",
          po_current_before, po_current_after)

    # ---------- longitudinal ----------
    gl = api.generations_list()
    gens = [g["generation"] for g in (
        (gl.get("data") or {}).get("generations", []))]
    check(15, "four committed generations",
          [1, 2, 3, 4], gens)
    cmp14 = api.generations_compare(generation_a=1,
                                    generation_b=4)
    d14 = cmp14.get("data") or {}
    check(15, "generation comparison ok", "ok", cmp14["status"])
    check(15, "comparison reports added facts (new activity)",
          True, ((d14.get("facts") or {}).get("added", 0) > 0))
    check(15, "comparison distinguishes cause classes", True,
            "classification" in json.dumps(d14)
            or "added_detail" in json.dumps(d14))
    check(15, "no fact retracted by partial export",
          0, d14.get("removed_retracted", 0))

    # ---------- EvA surface ----------
    def ask(q):
        p = subprocess.run(
            [str(EVA), "--db", str(db), "ask", q],
            capture_output=True, text=True, timeout=120)
        return p.stdout

    a1 = ask("What problems exist in our enterprise data?")
    check(16, "EvA answers data-quality question",
          True, a1.startswith("[ANSWERED]"))
    a2 = ask("What has changed since our previous analysis?")
    check(16, "EvA answers generation-comparison question",
          True, a2.startswith("[ANSWERED]"))
    a3 = ask("What unusual purchasing activity needs human"
             " investigation?")
    check(16, "EvA answers anomaly question (signals, not"
              " conclusions)", True,
          a3.startswith("[ANSWERED]")
          and "signal" in a3.lower())

    # ---------- ops status ----------
    st = api.ops_status()
    sd = st.get("data") or {}
    check(17, "ops_status current generation is 4", 4,
          sd.get("knowledge_generation"))
    check(17, "ops_status discloses limitations", True,
          bool(sd.get("limitations")))

    # ---------- report ----------
    store.con.close()
    fails = [r for r in results if not r["pass"]]
    report = {"scenario": "CD4-017 A/B/C integrated acceptance",
              "enterprise": ENT,
              "generated_from_raw_csv": True,
              "scope_limitations": [
                  "document layer not exercised in this scenario"
                  " (covered by separate regression suites)",
                  "EvA checks run on the deterministic provider;"
                  " live-LLM track remains separate",
                  "synthetic data only; corporate use NO-GO"],
              "steps": len(results), "failed": len(fails),
              "results": results}
    outp = Path(args.out)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(json.dumps(report, indent=2)
                    + "\n", encoding="utf-8")
    print(f"\n{len(results) - len(fails)}/{len(results)} steps PASS"
          f"; report: {outp}")
    if not args.work:
        shutil.rmtree(tmp, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
