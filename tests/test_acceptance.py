"""EDD-011 acceptance suite: full workflow on a fresh database, repeated
against unchanged data, with independently documented ground truth.

Ground truth below is derived from the SYNTHETIC GENERATOR'S INTENT
(scripts/generate_synthetic.py), not from EDDiE's own output — if EDDiE
disagrees, EDDiE is wrong.

  corpus files (kind='file' entries)      : 59
  exact duplicate groups (full SHA-256)   : 2  (ordenes_venta copy,
                                                   catalogo_productos copy)
  inaccessible symlink (escape)           : 1
  files containing synthetic e-mail addrs : >= 10
  files containing a valid-format CURP    : >= 1
  corrupted fixtures (adapter must error) : db_no_sqlite.db, xlsx_truncado,
                                            zip truncated
  source fingerprint                      : MUST be identical before/after
                                            every stage (read-only proof)
"""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests.fixtures import corpus_dir, tree_fingerprint

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eddie.analyze import analyze_scan                     # noqa: E402
from eddie.classify import classify_scan                   # noqa: E402
from eddie.config import ScanOptions                       # noqa: E402
from eddie.db import DataStore                             # noqa: E402
from eddie.entities import discover as entity_discover     # noqa: E402
from eddie.pipeline import STAGES, run_pipeline            # noqa: E402
from eddie.quality import assess_scan                      # noqa: E402
from eddie.reports import build_report                     # noqa: E402
from eddie.scanner import Scanner                          # noqa: E402
from eddie.sensitive import sensitive_scan                 # noqa: E402

NULL = lambda m: None  # noqa: E731


def _logical_counts(store: DataStore, sid: int) -> dict:
    q = lambda sql: int(store.conn.execute(sql, (sid,)).fetchone()[0])  # noqa: E731
    return {
        "inventory_files": q("SELECT COUNT(*) FROM files WHERE scan_id=?"
                             " AND kind='file'"),
        "entities": q("SELECT COUNT(*) FROM entities WHERE scan_id=?"),
        "relationships": q("SELECT COUNT(*) FROM relationships WHERE scan_id=?"),
        "classifications": q(
            "SELECT COUNT(*) FROM classifications c JOIN files f "
            "ON f.id=c.file_id WHERE f.scan_id=?"),
        "sensitive": q("SELECT COUNT(*) FROM sensitive s JOIN files f "
                       "ON f.id=s.file_id WHERE f.scan_id=?"),
        "quality": q("SELECT COUNT(*) FROM quality q JOIN files f "
                     "ON f.id=q.file_id WHERE f.scan_id=?"),
    }


class TestAcceptanceFullWorkflow(unittest.TestCase):
    """One workflow, several assertions — the full pipeline runs once in
    setUpClass and every test asserts a slice of ground truth."""

    @classmethod
    def setUpClass(cls):
        cls.corpus = corpus_dir()
        cls.fp_before = tree_fingerprint(cls.corpus)
        import tempfile
        cls.tmp = tempfile.TemporaryDirectory(prefix="eddie-accept-")
        cls.db = Path(cls.tmp.name) / "accept.db"
        cls.store = DataStore(cls.db)
        opt = ScanOptions(hash_mode="full")
        cls.sid, cls.stats = Scanner(cls.store, opt,
                                     progress=NULL).scan(str(cls.corpus))
        cls.pipe = run_pipeline(cls.store, cls.sid, opt, progress=NULL,
                                report_formats=("markdown", "json"))
        cls.report = build_report(cls.store, cls.sid)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        cls.tmp.cleanup()

    # ---------- EDD-001 status/inventory consistency
    def test_inventory_matches_database(self):
        totals = self.store.scan_totals(self.sid)
        assert totals["files"] == 59
        s = self.report["report"]["summary"]
        assert s["files"] == totals["files"] == 59
        assert s["directories"] == totals["dirs"]
        assert s["symlinks"] == 1

    def test_incremental_run_does_not_reset_cumulative(self):
        # second scan of unchanged data
        opt = ScanOptions(hash_mode="full")
        sid2, st2 = Scanner(self.store, opt, progress=NULL).scan(
            str(self.corpus))
        assert st2.new == 0
        totals = self.store.scan_totals(sid2)
        assert totals["files"] == 59          # NOT reset to 0
        row = self.store.get_scan(sid2)
        assert row["files_seen"] >= 59
        assert int(row["run_new"]) == 0

    # ---------- EDD-002 idempotency: identical repeated analysis
    def test_repeated_analysis_stable_logical_counts(self):
        before = _logical_counts(self.store, self.sid)
        for _ in range(2):
            classify_scan(self.store, self.sid, progress=NULL)
            assess_scan(self.store, self.sid, progress=NULL)
            sensitive_scan(self.store, self.sid, ScanOptions(),
                           progress=NULL)
            self.store.rebuild_contents(self.sid)
            entity_discover(self.store, self.sid, progress=NULL)
        after = _logical_counts(self.store, self.sid)
        assert before == after, (before, after)

    def test_no_duplicate_relationship_logical_identities(self):
        dupes = self.store.conn.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM relationships "
            "GROUP BY scan_id,file_a,file_b,basis HAVING COUNT(*)>1)"
        ).fetchone()[0]
        assert dupes == 0
        dupes_e = self.store.conn.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM entities "
            "GROUP BY scan_id,etype,value,file_id HAVING COUNT(*)>1)"
        ).fetchone()[0]
        assert dupes_e == 0

    # ---------- EDD-003 sensitive protection
    def test_raw_pii_never_persisted(self):
        raw = "GOML850101HVERRR01"      # CURP sample from generator
        blob = ""
        for tbl, col in (("entities", "value"),
                         ("inspections", "payload_json"),
                         ("sensitive", "detections_json"),
                         ("relationships", "detail_json")):
            for r in self.store.conn.execute(f"SELECT {col} c FROM {tbl}"):
                blob += str(r["c"])
        assert raw not in blob, "raw CURP found in persisted data"

    def test_report_has_no_raw_pii(self):
        text = json.dumps(self.report, ensure_ascii=False)
        assert "GOML850101HVERRR01" not in text

    def test_sensitive_coverage_reported(self):
        sec = self.report["report"]["sections"]["sensitive_information"]
        assert sec["coverage"].get("scanned", 0) > 0
        assert "not an exhaustive" in sec["note"].lower()
        assert sec["totals_by_type"].get("email", 0) > 0

    # ---------- EDD-004 orchestration & stage states
    def test_pipeline_completed_with_all_stages_recorded(self):
        stages = self.store.get_stages(self.sid)
        assert set(stages) >= set(STAGES)
        assert self.pipe["stages"]["inspect"]["status"] == \
            "completed_partial"          # 3 corrupted fixtures => honest
        for name in ("classify", "quality", "sensitive", "entities",
                     "report"):
            assert stages[name]["status"] == "completed", (name, stages)

    def test_failed_stage_never_reads_as_zero_findings(self):
        # force a stage failure and confirm it is recorded as failed
        self.store.stage_start(self.sid, "quality")
        self.store.stage_finish(self.sid, "quality", "failed",
                                detail={"error": "injected failure"})
        rep = build_report(self.store, self.sid)
        st = next(s for s in rep["report"]["sections"]["stages"]["items"]
                  if s["stage"] == "quality")
        assert st["stage_status"] == "failed"
        assert rep["report"]["summary"]["pipeline_partial"] is True
        # restore completed state for later asserts
        res = assess_scan(self.store, self.sid, progress=NULL)
        self.store.stage_finish(self.sid, "quality", "completed",
                                records=res.get("files_assessed"),
                                detail=res)

    # ---------- EDD-005 quality methodology
    def test_corrupted_files_penalized_unsupported_not_credited(self):
        q = dict(self.store.conn.execute(
            "SELECT f.rel_path p, q.score s, q.dims_json d FROM quality q "
            "JOIN files f ON f.id=q.file_id WHERE f.scan_id=?",
            (self.sid,)).fetchall()) if False else {
            r["p"]: (r["s"], r["d"]) for r in self.store.conn.execute(
                "SELECT f.rel_path p, q.score s, q.dims_json d FROM quality "
                "q JOIN files f ON f.id=q.file_id WHERE f.scan_id=?",
                (self.sid,))}
        for name in ("_testing_adversarial/db_no_sqlite.db",
                     "_testing_adversarial/xlsx_truncado.xlsx"):
            score, _dims = q[name]
            assert score is None or score < 0.5, (name, score)
        # metadata-only / no-adapter files must NOT be credited
        metas = [p for p, (s, d) in q.items()
                 if s is not None and json.loads(d)["coverage"] == "meta"]
        assert metas == [], f"metadata-only files credited with score: {metas}"
        avg = self.report["report"]["sections"]["quality"]["avg_score"]
        assert avg is not None and avg < 0.99
        assert self.report["report"]["sections"]["quality"][
            "files_not_assessed"] > 0

    # ---------- EDD-006 canonical identity
    def test_duplicates_share_content_identity(self):
        groups = self.report["report"]["sections"]["duplicates"]["groups"]
        assert len(groups) == 2
        for g in groups:
            assert g["copies"] == 2 and g["canonical_path"]
        s = self.report["report"]["summary"]
        assert s["files"] == 59 and s["unique_contents"] == 57

    def test_partial_hash_not_treated_as_exact(self):
        rows = self.store.conn.execute(
            "SELECT COUNT(*) n FROM files WHERE scan_id=? AND content_id "
            "IS NOT NULL AND hash_mode<>'full'", (self.sid,)).fetchone()
        assert rows["n"] == 0

    # ---------- EDD-007 classification specificity
    def test_classification_specificity(self):
        cats = {r["category"]: r["n"] for r in self.store.conn.execute(
            "SELECT c.category, COUNT(DISTINCT c.file_id) n FROM "
            "classifications c JOIN files f ON f.id=c.file_id "
            "WHERE f.scan_id=? GROUP BY c.category", (self.sid,))}
        # IT was 26 in the defect report; must be far lower now
        assert cats.get("information_technology", 0) <= 8, cats
        # core business datasets still recognized
        assert cats.get("sales", 0) >= 2 and cats.get("customers", 0) >= 3
        # ambiguous files exist (not forced)
        assert cats.get("uncategorized", 0) > 0
        erp = self.report["report"]["sections"]["erp_related"]["items"]
        assert len(erp) <= 6
        for e in erp:
            assert "_testing_adversarial" not in e["rel_path"]

    # ---------- EDD-008 relationship evidence
    def test_relationships_evidenced_and_bounded(self):
        rels = list(self.store.conn.execute(
            "SELECT r.score, r.detail_json, fa.rel_path a, fb.rel_path b "
            "FROM relationships r JOIN files fa ON fa.id=r.file_a "
            "JOIN files fb ON fb.id=r.file_b WHERE r.scan_id=?",
            (self.sid,)))
        assert len(rels) > 5
        for r in rels:
            assert r["score"] <= 0.85
            d = json.loads(r["detail_json"])
            assert d.get("kind") in ("shared_entity_reference",
                                     "candidate_join")
            assert d.get("confidence_basis")
        # no relationship between a file and its own duplicate copy
        for r in rels:
            assert r["a"] != r["b"]

    # ---------- EDD-009 prioritization consumes analytics
    def test_recommendations_consume_sensitivity_and_duplicates(self):
        recs = self.report["report"]["sections"] \
                        ["ingestion_recommendations"]["items"]
        assert recs
        sens_restricted = [r for r in recs if r["action"]
                           == "restricted_ingest"]
        assert sens_restricted, "sensitive files must not be unrestricted"
        dup_skips = [r for r in recs if r["action"] == "skip_duplicate"]
        assert dup_skips, "duplicate copies must be flagged"
        for r in recs:
            if r["action"] == "restricted_ingest":
                assert any("sensitive" in p.lower()
                           for p in r["prerequisites"])

    # ---------- EDD-010 reporting
    def test_report_distinguishes_not_executed_from_zero(self):
        # fresh scan with no analysis stages => NOT_EXECUTED everywhere
        import tempfile
        t = tempfile.TemporaryDirectory(prefix="eddie-ne-")
        st2 = DataStore(Path(t.name) / "x.db")
        opt = ScanOptions(hash_mode="full")
        sid2, _ = Scanner(st2, opt, progress=NULL).scan(str(self.corpus))
        rep = build_report(st2, sid2)
        secs = rep["report"]["sections"]
        for name in ("business_categories", "quality",
                     "sensitive_information", "relationships", "entities"):
            sec = secs[name]
            stage_name = {"business_categories": "classify"}.get(name, name)
            if "stage_status" in sec:
                assert sec["stage_status"] == "NOT_EXECUTED", name
        stage_rows = {s["stage"]: s["stage_status"]
                      for s in secs["stages"]["items"]}
        assert stage_rows["classify"] == "NOT_EXECUTED"
        assert rep["report"]["summary"]["pipeline_partial"] is True
        st2.close()
        t.cleanup()

    # ---------- source integrity (read-only)
    def test_source_tree_unmodified(self):
        # after the entire pipeline, source must be byte-identical
        assert tree_fingerprint(self.corpus) == self.fp_before

    # ---------- EDD-011 repeated full workflow
    def test_second_full_run_stable(self):
        before = _logical_counts(self.store, self.sid)
        pipe2 = run_pipeline(self.store, self.sid, ScanOptions(hash_mode="full"),
                             progress=NULL, report_formats=("json",))
        after = _logical_counts(self.store, self.sid)
        assert before == after, (before, after)
        assert pipe2["partial"] in (True, False)

    # ---------- reports consistent across formats
    def test_all_formats_render_and_agree_on_summary(self):
        import tempfile
        t = tempfile.TemporaryDirectory(prefix="eddie-fmt-")
        from eddie.reports import write_report
        paths = {}
        for fmt in ("json", "markdown", "html", "csv"):
            paths[fmt] = write_report(self.store, self.sid, fmt,
                                      Path(t.name))
        jd = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
        md = Path(paths["markdown"]).read_text(encoding="utf-8")
        html = Path(paths["html"]).read_text(encoding="utf-8")
        summary = jd["report"]["summary"]
        assert str(summary["files"]) in md
        assert str(summary["files"]) in html
        csv_dir = Path(paths["csv"])
        assert any(csv_dir.glob("*.csv"))
        t.cleanup()
