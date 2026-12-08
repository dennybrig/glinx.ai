"""CD4-006 data-quality intelligence tests: deterministic rules produce
evidenced findings, idempotently, without touching source data;
resolution is explicit and accountable."""
import json
import os
import shutil
import tempfile
import unittest

from sophie.quality import RULES, assess, findings, set_status, summary
from sophie.sources import registry
from sophie.storage.db import Store

ENT = "SYN-MR"


class QualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sophie-dq-")
        cls.store = Store(os.path.join(cls.tmp, "fabric.db"))
        c = cls.store.con
        c.execute("INSERT INTO enterprise(id,name) VALUES(?,?)",
                  (ENT, "MR"))
        # one committed generation so findings stamp a real gen
        c.execute("INSERT INTO knowledge_generation(stage,generation,"
                  "status,started_at) VALUES('build',1,'committed',"
                  "'2026-01-01')")
        # --- entities: PO-1 orphan, PO-2 linked; SO-1/2/3 mixed cur
        def ent(i, t, k):
            c.execute("INSERT INTO entity(id,enterprise_id,etype,"
                      "canonical_key) VALUES(?,?,?,?)", (i, ENT, t, k))
        ent(1, "PurchaseOrder", "PO-1")
        ent(2, "PurchaseOrder", "PO-2")
        ent(3, "SalesOrder", "SO-1")
        ent(4, "SalesOrder", "SO-2")
        ent(5, "Supplier", "SUP-9")
        ent(6, "Customer", "CUST-1")
        ent(7, "Invoice", "INV-7")     # no INVOICE_FOR_ORDER -> orphan
        c.execute("INSERT INTO relationship(enterprise_id,rel_type,"
                  "src_entity,dst_entity,status,method,generation)"
                  " VALUES(?,'PO_PLACED_WITH',2,5,'verified','test',1)",
                  (ENT,))
        # --- facts: mixed currency on SalesOrder.amount_total
        def fact(eid, attr, val, vstat="value", cur=None, vtype="text"):
            c.execute("INSERT INTO fact(enterprise_id,entity_id,attr,"
                      "value_json,value_type,value_status,currency,"
                      "generation) VALUES(?,?,?,?,?,?,?,1)",
                      (ENT, eid, attr, json.dumps(val), vtype, vstat,
                       cur))
        fact(3, "amount_total", 100.0, cur="MXN")
        fact(4, "amount_total", 50.0, cur="USD")
        fact(6, "city", None, vstat="null")
        fact(6, "registration_date", "not-a-date", vtype="date")
        # --- dataset with duplicate extracted rows + an empty dataset
        c.execute("INSERT INTO source_snapshot(id,enterprise_id,kind,"
                  "corpus_digest,eddie_scan_id,discovery_status,taken_at)"
                  " VALUES(1,?,'full','d',1,'completed','2026-01-01')",
                  (ENT,))
        c.execute("INSERT INTO dataset(id,snapshot_id,rel_path,"
                  "detected_type,sha256,size,status)"
                  " VALUES(1,1,'a.csv','csv','h1',10,'ok')")
        c.execute("INSERT INTO dataset(id,snapshot_id,rel_path,"
                  "detected_type,sha256,size,status)"
                  " VALUES(2,1,'empty.csv','csv','h2',0,'ok')")
        for i, h in ((1, "dup-hash"), (2, "dup-hash"), (3, "uniq")):
            c.execute("INSERT INTO extracted_record(dataset_id,run_id,"
                      "record_no,row_hash,payload_json,status)"
                      " VALUES(1,NULL,?,?, '{}','ok')", (i, h))
        # --- unresolved conflict
        c.execute("INSERT INTO conflict_resolution(enterprise_id,"
                  "entity_id,attr,winner_value_json,"
                  "winner_evidence_id,resolved,rationale_json,"
                  "policy_digest,generation,created_at)"
                  " VALUES(?,6,'city','\"X\"',NULL,0,'{}','p',1,"
                  "'2026-01-01')", (ENT,))
        # --- stale source: daily cadence, last sync long ago
        registry.register(cls.store, ENT,
                          {"source_key": "erp.slow", "name": "slow",
                           "source_type": "csv_dataset",
                           "refresh_frequency": "daily"},
                          registered_by="human:admin")
        c.execute("UPDATE source_registration SET last_sync_at="
                  "'2020-01-01T00:00:00' WHERE enterprise_id=?"
                  " AND source_key='erp.slow'", (ENT,))
        c.commit()

    @classmethod
    def tearDownClass(cls):
        cls.store.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_01_assess_detects_planted_defects(self):
        res = assess(self.store, ENT)
        by = res["by_rule"]
        self.assertGreaterEqual(by.get("orphan_relationship", 0), 2)
        self.assertGreaterEqual(by.get("duplicate_records", 0), 1)
        self.assertGreaterEqual(by.get("empty_dataset", 0), 1)
        self.assertGreaterEqual(by.get("mixed_currency", 0), 1)
        self.assertGreaterEqual(by.get("stale_source", 0), 1)
        self.assertGreaterEqual(by.get("unresolved_conflict", 0), 1)
        self.assertGreaterEqual(by.get("null_empty_fact", 0), 1)
        self.assertGreaterEqual(by.get("invalid_date", 0), 1)

    def test_02_findings_carry_evidence_and_ids(self):
        fs = findings(self.store, ENT, rule_id="orphan_relationship")
        self.assertGreater(fs["count"], 0)
        f = fs["findings"][0]
        self.assertIn("canonical_key", f["evidence"])
        self.assertIn("missing_relationship", f["evidence"])
        self.assertEqual(f["rule_version"], RULES["orphan_relationship"][0])
        self.assertEqual(f["status"], "open")
        self.assertEqual(f["generation"], 1)

    def test_03_linked_entities_not_flagged(self):
        fs = findings(self.store, ENT, rule_id="orphan_relationship")
        flagged = {f["record_ref"] for f in fs["findings"]}
        self.assertIn("PO-1", flagged)
        self.assertNotIn("PO-2", flagged)   # has PO_PLACED_WITH

    def test_04_idempotent_reassessment(self):
        n1 = findings(self.store, ENT)["count"]
        r2 = assess(self.store, ENT)
        self.assertEqual(r2["findings_new"], 0)
        self.assertEqual(findings(self.store, ENT)["count"], n1)

    def test_05_resolution_is_accountable_and_keeps_history(self):
        f = findings(self.store, ENT, rule_id="duplicate_records",
                     )["findings"][0]
        with self.assertRaises(ValueError):
            set_status(self.store, ENT, f["finding_id"], "resolved",
                       actor="  ")
        with self.assertRaises(ValueError):
            set_status(self.store, ENT, f["finding_id"], "deleted",
                       actor="human:a")
        res = set_status(self.store, ENT, f["finding_id"], "resolved",
                         actor="human:analyst", note="dedupe upstream")
        self.assertTrue(res["ok"])
        row = self.store.con.execute(
            "SELECT status, resolution_note FROM dq_finding WHERE"
            " finding_id=?", (f["finding_id"],)).fetchone()
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["resolution_note"], "dedupe upstream")

    def test_06_disabled_rule_skipped(self):
        self.store.con.execute(
            "UPDATE dq_rule SET enabled=0 WHERE rule_id='empty_dataset'")
        self.store.con.commit()
        res = assess(self.store, ENT)
        self.assertIn("empty_dataset", res["skipped_disabled"])
        self.assertNotIn("empty_dataset", res["by_rule"])
        self.store.con.execute(
            "UPDATE dq_rule SET enabled=1 WHERE rule_id='empty_dataset'")
        self.store.con.commit()

    def test_07_summary_contract(self):
        s = summary(self.store, ENT)
        self.assertGreaterEqual(s["open_total"], 5)
        self.assertIn("orphan_relationship", s["rules_available"])
        self.assertEqual(s["generation"], 1)

    def test_08_api_surface(self):
        from sophie.query.api import QueryAPI
        api = QueryAPI(self.store, ENT)
        r = api.dq_assess()
        self.assertEqual(r["status"], "ok")
        r2 = api.dq_summary()
        self.assertGreaterEqual(r2["data"]["open_total"], 1)
        r3 = api.dq_findings(severity="high")
        self.assertTrue(all(f["severity"] == "high"
                            for f in r3["data"]["findings"]))


if __name__ == "__main__":
    unittest.main()
