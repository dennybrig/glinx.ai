import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from test_governed_knowledge import ROOT, Store, auth, QueryAPI
from project_snapshot import project


class ProjectionTests(unittest.TestCase):
    def test_snapshot_is_pinned_read_only_and_idempotent(self):
        mapping = ROOT / "SOPHiE/synthetic/mappings/governed_mr.json"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "v13.db"
            import sqlite3
            from sophie.storage.db import SCHEMA
            from sophie.storage.governed import SCHEMA_V14, SCHEMA_V15

            con = sqlite3.connect(src)
            con.executescript(SCHEMA.removesuffix(SCHEMA_V15).removesuffix(SCHEMA_V14))
            con.executescript("""
                PRAGMA user_version=13;
                INSERT INTO enterprise(id,name) VALUES('SYN-MR','Synthetic');
                INSERT INTO source_snapshot(id,enterprise_id,kind,discovery_status) VALUES(1,'SYN-MR','full','completed');
                INSERT INTO dataset(id,snapshot_id,rel_path,detected_type,sha256,size,status)
                  VALUES(1,1,'Ventas/ordenes_venta_2025.csv','csv','test-hash',164,'ok');
                INSERT INTO coverage(stage,dataset_id,status,extracted) VALUES('extract',1,'complete',1);
            """)
            native = {
                "sales_order_no": "OR-83",
                "cliente_id": "C9",
                "fecha_orden": "2026-01-02",
                "importe_total": "4992.00",
                "status": "open",
            }
            con.execute(
                "INSERT INTO extracted_record(dataset_id,record_no,locator,row_hash,payload_json,status)"
                " VALUES(1,0,'Ventas/ordenes_venta_2025.csv#row0','test-row',?,'ok')",
                (json.dumps(native),),
            )
            con.commit()
            con.close()
            source_hash = hashlib.sha256(src.read_bytes()).digest()
            target = root / "projected.db"
            output = project(src, target, mapping, 1)
            self.assertEqual([s["state"] for s in output], ["inaccessible", "ready"])
            project(src, target, mapping, 1)
            self.assertEqual(hashlib.sha256(src.read_bytes()).digest(), source_hash)
            with self.assertRaises(ValueError):
                project(src, src, mapping, 1)
            with self.assertRaisesRegex(ValueError, "snapshot unavailable"):
                project(src, target, mapping, 2)
            st = Store(target)
            self.addCleanup(st.close)
            self.assertEqual(
                st.con.execute("SELECT COUNT(*) FROM governed_record").fetchone()[0], 1
            )
            auth.create_user(
                st,
                "analyst",
                "fixture-test-432",
                grant=[("SYN-MR", "business_analyst")],
            )
            token = auth.authenticate(st, "analyst", "fixture-test-432")["token"]
            k = QueryAPI(st, "SYN-MR").governed(
                lambda: auth.verify_session(st, token, touch=False)
            )
            with k.view() as view:
                result = view.execute(
                    {
                        "op": "query",
                        "dataset": "sales",
                        "aggregate": {"fn": "sum", "field": "amount"},
                    }
                )
                self.assertEqual(
                    (result["rows"][0]["value"], result["unit"]),
                    ("4992.00", "unspecified currency"),
                )
                record = view.execute({"op": "query", "dataset": "sales"})["rows"][0]
                self.assertEqual(
                    view.record(record["_ref"])["locator"],
                    "Ventas/ordenes_venta_2025.csv#row0",
                )
