"""CD4-007 anomaly-detection precision/recall evaluation.

Builds a THROWAWAY fabric from synthetic/anomalies/snapshot (via the
real EDDiE->SOPHiE sync pipeline), scans, and scores against
ground_truth.json (computed independently from raw CSVs). Exit 0 only
on exact precision=recall=1 for the four scored rules and zero
leakage of legitimate exceptions.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "SOPHiE"))
sys.path.insert(0, HERE)
from gen_anomaly_corpus import EXCEPTIONS, FILES, OUT  # noqa: E402

from sophie.anomalies import add_exception, scan                # noqa
from sophie.sources import registry                             # noqa
from sophie.storage.db import Store                             # noqa
from sophie.sync import SyncEngine                              # noqa

EDDIE = os.path.join(REPO, "EDDiE", "bin", "eddie")
MAPPING = os.path.join(HERE, "synthetic", "mappings",
                       "mr_mappings.json")
GT = os.path.join(HERE, "synthetic", "anomalies",
                  "ground_truth.json")
SCORED = {"anom.unattributed_transaction", "anom.negative_value",
          "anom.order_volume_swing", "anom.order_value_swing"}
ENT = "SYN-MR"


def evaluate(keep_dir=None):
    tmp = keep_dir or tempfile.mkdtemp(prefix="anom-eval-")
    try:
        store = Store(os.path.join(tmp, "fabric.db"))
        store.con.execute("INSERT INTO enterprise(id,name) VALUES(?,?)",
                          (ENT, "MR"))
        registry.register(store, ENT,
                          {"source_key": "erp.csv", "name": "anom",
                           "source_type": "csv_dataset"},
                          registered_by="human:admin")
        eng = SyncEngine(store, ENT, eddie_bin=EDDIE,
                         mapping_path=MAPPING,
                         work_root=os.path.join(tmp, "sync"))
        eng.register_delivery("erp.csv", "D1", seq=1, kind="full",
                              staging_root=OUT, actor="human:admin")
        out = eng.apply_delivery("erp.csv", "D1", staging_root=OUT)
        assert out["status"] == "applied", out
        for e in EXCEPTIONS:
            add_exception(store, ENT, e["rule"], e["record"],
                          reason=e["reason"],
                          approved_by=e["approved_by"])
        res = scan(store, ENT)
        detected = set()
        from sophie.quality.rules import _fid
        gt = json.load(open(GT))
        expected = {(e["rule"], e["record"])
                    for e in gt["expected"]}
        # detection = findings actually persisted for scored rules
        rows = store.con.execute(
            "SELECT rule_id, record_ref FROM dq_finding WHERE"
            " enterprise_id=? AND rule_id LIKE 'anom.%'",
            (ENT,)).fetchall()
        detected = {(r["rule_id"], r["record_ref"]) for r in rows
                    if r["rule_id"] in SCORED}
        exc_keys = {(e["rule"], e["record"]) for e in EXCEPTIONS}
        leaked = sorted(exc_keys & detected)
        fp = sorted(detected - expected)
        fn = sorted(expected - detected)
        per_rule = {}
        for rule in sorted(SCORED):
            d = {k for k in detected if k[0] == rule}
            x = {k for k in expected if k[0] == rule}
            tp = len(d & x)
            per_rule[rule] = {
                "expected": len(x), "detected": len(d), "tp": tp,
                "precision": round(tp / len(d), 4) if d else 1.0,
                "recall": round(tp / len(x), 4) if x else 1.0}
        rep = {"scored_rules": sorted(SCORED),
               "expected_total": len(expected),
               "detected_total": len(detected),
               "per_rule": per_rule,
               "false_positives": fp[:20], "fp_count": len(fp),
               "false_negatives": fn[:20], "fn_count": len(fn),
               "exceptions_leaked": leaked,
               "unscored_reported": {
                   k: v for k, v in res["by_rule"].items()
                   if k not in SCORED},
               "legitimate_exceptions_suppressed":
                   res["legitimate_exceptions_suppressed"]}
        ok = not fp and not fn and not leaked
        rep["verdict"] = "PASS" if ok else "FAIL"
        store.con.close()
        return rep
    finally:
        if not keep_dir:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    r = evaluate()
    print(json.dumps(r, indent=2))
    sys.exit(0 if r["verdict"] == "PASS" else 1)
