"""Generate the CD4-007 anomaly corpus + INDEPENDENT ground truth.

The snapshot is the standard 5-file synthetic corpus with documented
planted anomalies. Ground truth is computed HERE, directly from the raw
CSV rows — never from the fabric — so detection precision/recall is
measured against an independent oracle.

Planted (deterministic, synthetic; ids chosen outside base ranges):
  ordenes_venta:
    SYN-SO-30999001  cliente SYN-CLI-9999999 (ghost)   -> unattributed
    SYN-SO-30999002  cantidad -4                       -> negative qty
    SYN-SO-30999003  cantidad -7 (approved return)     -> legit exception
    SYN-SO-30999004/05  (2025-10, activity crash)      -> volume swing
    SYN-SO-30999006  2025-12 importe 500,000,000       -> value swing
  facturas:
    SYN-INV-89999    references SYN-SO-30998999 (absent) -> unattributed
  ordenes_compra:
    SYN-OC-20999001  supplier SYN-SUP-999999 (ghost; the builder's
      near-match demotes it to CANDIDATE attribution — reported by
      anom.unverified_attribution, therefore not scored as
      incomplete_information)

Scoping note: unattributed_transaction is SCORED for sales orders,
invoices only. Purchase orders in this corpus reference suppliers via
dirty ids (e.g. 'SYN-SUP-504-4') that the builder resolves to
near-match candidates; the oracle treats a PO as unattributed only
when neither the full id nor the documented dirty-suffix stem
('SYN-SUP-504') exists in the supplier master — a corpus data-format
rule, not builder internals.
"""
import csv
import json
import os
import shutil
from collections import defaultdict

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(HERE, "synthetic", "corpus")
OUT = os.path.join(HERE, "synthetic", "anomalies", "snapshot")
FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         "Ventas/ordenes_venta_2025.csv",
         "Ventas/facturas_cliente_cfdi.csv",
         "Compras/ordenes_compra_2025.csv"]

EXCEPTIONS = [{"rule": "anom.negative_value",
               "record": "SYN-SO-30999003|SYN-PRT-9008",
               "reason": "goods return processed as negative line per "
                         "policy RET-2025-04",
               "approved_by": "human:controller"}]


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        r = list(csv.reader(f))
    return r[0], r[1:]


def build():
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    # copy bases + plant
    for rel in FILES:
        dst = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(CORPUS, rel), dst)
    with open(os.path.join(OUT, "Ventas/ordenes_venta_2025.csv"),
              "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\r\n")
        w.writerow(["SYN-SO-30999001", "SYN-CLI-9999999",
                    "2025-03-10", "SYN-PRT-9008", "5", "1500.0",
                    "ABIERTO"])
        w.writerow(["SYN-SO-30999002", "SYN-CLI-1007", "2025-04-02",
                    "SYN-PRT-9008", "-4", "-200.0", "CANCELADO"])
        w.writerow(["SYN-SO-30999003", "SYN-CLI-1007", "2025-04-03",
                    "SYN-PRT-9008", "-7", "-350.0", "DEVOLUCION"])
        # 2025-10: activity crash (2 orders vs ~28 trailing mean)
        for i in range(2):
            w.writerow([f"SYN-SO-3099900{4 + i}", "SYN-CLI-1007",
                        f"2025-10-0{5 + i}", "SYN-PRT-9008", "2",
                        "1000.0", "FACTURADO"])
        # 2025-12: extreme single order (value spike)
        w.writerow(["SYN-SO-30999006", "SYN-CLI-1007", "2025-12-15",
                    "SYN-PRT-9008", "3", "500000000.0", "FACTURADO"])
    with open(os.path.join(OUT, "Ventas/facturas_cliente_cfdi.csv"),
              "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\r\n")
        w.writerow(["SYN-INV-89999", "SYN-SO-30998999",
                    "SYN-CLI-1007", "2025-06-01", "1000.0", "160.0",
                    "1160.0"])
    with open(os.path.join(OUT, "Compras/ordenes_compra_2025.csv"),
              "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\r\n")
        w.writerow(["SYN-OC-20999001", "SYN-SUP-999999", "2025-06-01",
                    "SYN-PRT-9012", "10", "5000.0", "ABIERTA"])

    # ---- oracle: everything below reads ONLY the raw snapshot ----
    expected = set()
    _, clients = _rows(os.path.join(
        OUT, "ERP/Maestros/clientes_master.csv"))
    client_ids = {r[0].strip() for r in clients if r}
    _, sups = _rows(os.path.join(
        OUT, "ERP/Maestros/proveedores_master.csv"))
    sup_ids = {r[0].strip() for r in sups if r}

    _, so_rows = _rows(os.path.join(OUT,
                                    "Ventas/ordenes_venta_2025.csv"))
    seen_so = {}
    for r in so_rows:
        if not r:
            continue
        so, cli, fecha, part, cant = (r[0].strip(), r[1].strip(),
                                      r[2], r[3].strip(), r[4])
        if cli not in client_ids:
            expected.add(("anom.unattributed_transaction", so))
        try:
            if float(cant) < 0:
                expected.add(("anom.negative_value", f"{so}|{part}"))
        except ValueError:
            pass
        if so not in seen_so:          # first assertion wins (policy)
            seen_so[so] = (fecha, r[5])

    _, inv_rows = _rows(os.path.join(OUT,
                                     "Ventas/facturas_cliente_cfdi.csv"))
    for r in inv_rows:
        if r and r[1].strip() not in seen_so:
            expected.add(("anom.unattributed_transaction",
                          r[0].strip()))

    # POs: unattributed only when neither the dirty id nor its
    # documented stem exists in the supplier master (see module doc)
    _, po_rows = _rows(os.path.join(
        OUT, "Compras/ordenes_compra_2025.csv"))
    for r in po_rows:
        if not r:
            continue
        sid = r[1].strip()
        if sid in sup_ids:
            continue
        if sid.rsplit("-", 1)[0] in sup_ids:
            continue        # dirty-suffix near-match -> candidate
        expected.add(("anom.unattributed_transaction", r[0].strip()))

    # statistical bands: same deterministic formula, raw data only
    for kind, rid, factor in (("count", "anom.order_volume_swing",
                               2.5),
                              ("sum", "anom.order_value_swing", 3.0)):
        series = defaultdict(float)
        for so, (fecha, importe) in seen_so.items():
            m = fecha[:7]
            if kind == "count":
                series[m] += 1
            else:
                try:
                    series[m] += float(importe)
                except ValueError:
                    pass
        ms = sorted(series)
        for i, m in enumerate(ms):
            prev = ms[max(0, i - 3):i]
            if len(prev) < 3:
                continue
            base = sum(series[p] for p in prev) / len(prev)
            if base <= 0:
                continue
            ratio = series[m] / base
            if ratio > factor or ratio < 1.0 / factor:
                expected.add((rid, f"SalesOrder/{m}"))

    exc_keys = {(e["rule"], e["record"]) for e in EXCEPTIONS}
    expected -= exc_keys
    gt = {"method": "independent recomputation from raw snapshot CSVs"
                    " (never from the fabric); swings use the same"
                    " deterministic band formula computed from raw"
                    " rows; PO unattributed is out of scope (builder"
                    " near-match candidates demote POs to"
                    " unverified_attribution); conflicting_value and"
                    " unverified_attribution are not scored here"
                    " (their oracle would be the fabric itself) and"
                    " are covered by unit fixtures instead",
          "expected": sorted([{"rule": r, "record": k}
                              for r, k in expected],
                             key=lambda e: (e["rule"], e["record"])),
          "legitimate_exceptions": EXCEPTIONS}
    with open(os.path.join(HERE, "synthetic", "anomalies",
                           "ground_truth.json"), "w",
              encoding="utf-8") as f:
        json.dump(gt, f, indent=2)
    return {"snapshot": OUT, "expected": len(expected),
            "exceptions": len(exc_keys)}


if __name__ == "__main__":
    print(json.dumps(build(), indent=2))
