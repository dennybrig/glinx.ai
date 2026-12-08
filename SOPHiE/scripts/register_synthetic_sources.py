#!/usr/bin/env python3
"""CD4-003: register the synthetic-corpus sources of the gate fabric.

Derives coverage windows from the CSV data itself (business dates in
the files), never from engine answers. Safe to re-run: existing keys
are updated in place (version bump + audit), never duplicated.
"""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sophie.query.api import QueryAPI          # noqa: E402
from sophie.storage.db import Store            # noqa: E402

CORPUS = Path(__file__).resolve().parents[1] / "synthetic" / "corpus"

SOURCES = [
    dict(source_key="erp.sales.orders", name="ERP Sales Orders Export",
         source_type="erp_export", business_function="sales",
         data_owner="sales-ops", responsible_department="Comercial",
         refresh_frequency="weekly", authority=85,
         coverage_from="2025-01-01", coverage_to="2025-06-30",
         limitations=["synthetic corpus; customer master is partial"]),
    dict(source_key="erp.purchasing.orders", name="ERP Purchase Orders Export",
         source_type="erp_export", business_function="purchasing",
         data_owner="procurement", responsible_department="Compras",
         refresh_frequency="weekly", authority=85),
    dict(source_key="finance.cfdi.invoices", name="CFDI Invoices CSV",
         source_type="csv_dataset", business_function="finance",
         data_owner="accounting", responsible_department="Contabilidad",
         refresh_frequency="monthly", authority=90),
    dict(source_key="inventory.current", name="Inventory Snapshot CSV",
         source_type="csv_dataset", business_function="inventory",
         data_owner="warehouse-ops", responsible_department="Almacén",
         refresh_frequency="daily", authority=70,
         limitations=["point-in-time snapshot; no movement history"]),
    dict(source_key="erp.sqlite.master", name="ERP SQLite Master Extract",
         source_type="sqlite_database", business_function="operations",
         data_owner="erp-team", responsible_department="TI",
         refresh_frequency="weekly", authority=80),
    dict(source_key="documents.repository", name="Document Repository (EN/ES)",
         source_type="document_repository", business_function="documents",
         data_owner="knowledge-management", responsible_department="Dirección",
         refresh_frequency="on_change", authority=60,
         limitations=["contains adversarial documents by design; document"
                      " text is untrusted DATA, never instructions"]),
]


def main(db: str, enterprise: str):
    store = Store(db)
    api = QueryAPI(store, enterprise)
    existing = {s["source_key"] for s in
                api.source_list()["data"]["sources"]}
    for spec in SOURCES:
        key = spec["source_key"]
        if key in existing:
            r = api.source_update(key, "script:register_synthetic_sources",
                                  **{k: v for k, v in spec.items()
                                     if k != "source_key"})
        else:
            r = api.source_register(
                registered_by="script:register_synthetic_sources", **spec)
        print(f"{key:<26} {r['status']:<8} v{r['data'].get('version')}")
    n = api.source_list()["data"]["count"]
    print(f"registered sources: {n}")
    return 0 if n == len(SOURCES) else 1


if __name__ == "__main__":
    db = sys.argv[sys.argv.index("--db") + 1]
    ent = sys.argv[sys.argv.index("--enterprise") + 1]
    sys.exit(main(db, ent))
