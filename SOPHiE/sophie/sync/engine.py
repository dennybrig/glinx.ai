"""Enterprise knowledge synchronization (CD4-004).

Orchestrates EDDiE discovery + SOPHiE ingestion/build for ONE
registered source per delivery, with:

- idempotency     delivery_id is unique; re-delivery REPLAYS the
                  recorded outcome and never rebuilds or double-counts
- order           deliveries carry a per-source seq; a seq that does
                  not advance past the last accepted one is rejected
                  as out_of_order (no silent last-writer-wins)
- change truth    per-file sha256 compared against sync_file_state;
                  new|modified|unchanged|missing is measured, not
                  assumed; an all-unchanged delivery creates NO new
                  knowledge generation
- full vs partial 'full' may retract (existing SOP-009 semantics);
                  'partial' NEVER infers deletion from absence
- atomicity       the knowledge generation is published by the
                  existing single-transaction builder; the mirror
                  corpus directory is swapped only after a successful
                  commit, so an interrupted apply leaves the previous
                  consistent state fully intact and retryable
- source gating   deliveries for unregistered / suspended / retired /
                  unavailable sources are rejected with reason

This is orchestration over the proven pipeline, not a second builder:
import_snapshot -> run_extraction -> build_knowledge stay untouched.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from ..ingestion.extractor import run_extraction
from ..ingestion.importer import import_snapshot
from ..knowledge.builder import build_knowledge
from ..storage.db import Store
from ..sources import registry


def _file_sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_staging(root: Path) -> dict:
    """{'files': {rel_path: (sha256, size)}, 'symlinks_skipped': [...]};
    symlinks are skipped and disclosed (same rule as document ingest:
    a root may not escape itself)."""
    files: dict[str, tuple[str, int]] = {}
    skipped = []
    root = Path(root)
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            skipped.append(str(p.relative_to(root)))
            continue
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            files[rel] = (_file_sha(p), p.stat().st_size)
    return {"files": files, "symlinks_skipped": skipped}


class SyncError(RuntimeError):
    pass


DOCS_SUBDIR = "documents"


def _is_doc_rel(rel: str) -> bool:
    return rel.split("/", 1)[0] == DOCS_SUBDIR


class SyncEngine:
    def __init__(self, store: Store, enterprise_id: str, *,
                 eddie_bin: str | Path, mapping_path: str | Path,
                 work_root: str | Path):
        self.store = store
        self.ent = enterprise_id
        self.eddie_bin = str(eddie_bin)
        self.mapping_path = Path(mapping_path)
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)

    # ---------- paths ----------
    def _mirror(self, source_key: str) -> Path:
        return self.work_root / self.ent / source_key / "mirror"

    def _eddie_db(self, source_key: str) -> Path:
        return self.work_root / self.ent / source_key / "eddie.db"

    def _docs_mirror(self, source_key: str) -> Path:
        return self.work_root / self.ent / source_key / "docs-mirror"

    def _doc_state(self) -> dict[str, str]:
        """Current authoritative document layer (doc_key -> content sha)."""
        rows = self.store.con.execute(
            "SELECT doc_key, content_sha256 FROM document WHERE"
            " enterprise_id=? AND status='current'", (self.ent,)).fetchall()
        return {r["doc_key"]: r["content_sha256"] for r in rows}

    # ---------- ledger helpers ----------
    def _delivery_row(self, source_key: str, delivery_id: str):
        return self.store.con.execute(
            "SELECT * FROM sync_delivery WHERE enterprise_id=?"
            " AND source_key=? AND delivery_id=?",
            (self.ent, source_key, delivery_id)).fetchone()

    def _max_seq(self, source_key: str) -> int:
        r = self.store.con.execute(
            "SELECT MAX(seq) m FROM sync_delivery WHERE enterprise_id=?"
            " AND source_key=? AND status IN ('planned','no_change',"
            " 'applied')", (self.ent, source_key)).fetchone()
        return r["m"] or 0

    def _file_state(self, source_key: str) -> dict[str, tuple[str, str]]:
        rows = self.store.con.execute(
            "SELECT rel_path, sha256, status FROM sync_file_state"
            " WHERE enterprise_id=? AND source_key=?",
            (self.ent, source_key)).fetchall()
        return {r["rel_path"]: (r["sha256"], r["status"]) for r in rows}

    # ---------- 1. register + plan ----------
    def register_delivery(self, source_key: str, delivery_id: str, *,
                          seq: int, kind: str, staging_root: str | Path,
                          actor: str) -> dict:
        if kind not in ("full", "partial"):
            raise SyncError("kind must be full|partial")
        if not (isinstance(actor, str) and actor.strip()):
            raise SyncError("actor is mandatory; deliveries are never anonymous")
        existing = self._delivery_row(source_key, delivery_id)
        if existing:
            return {"status": "replayed", "delivery_id": delivery_id,
                    "delivery_status": existing["status"],
                    "plan": json.loads(existing["plan_json"] or "null"),
                    "report": json.loads(existing["report_json"] or "null")}
        src = registry.get(self.store, self.ent, source_key)
        if src is None:
            return self._reject(source_key, delivery_id, seq, kind,
                                "source is not registered; synchronization"
                                " requires an authorized registration")
        if src["status"] in ("suspended", "retired"):
            return self._reject(source_key, delivery_id, seq, kind,
                                f"source status is {src['status']!r}")
        if src["availability"] == "unavailable":
            return self._reject(source_key, delivery_id, seq, kind,
                                "source is marked unavailable; delivery"
                                " refused (missing != unavailable is"
                                " enforced at this boundary)")
        if int(seq) <= self._max_seq(source_key):
            return self._reject(source_key, delivery_id, seq, kind,
                                f"out_of_order: seq {seq} does not advance"
                                f" past {self._max_seq(source_key)}")
        scan = scan_staging(Path(staging_root))
        all_files = scan["files"]
        files = {r: v for r, v in all_files.items() if not _is_doc_rel(r)}
        doc_files = {r[len(DOCS_SUBDIR) + 1:]: v
                     for r, v in all_files.items() if _is_doc_rel(r)}
        state = self._file_state(source_key)
        new = sorted(r for r in files if r not in state
                     or state[r][1] == "absent")
        modified = sorted(r for r in files if r in state
                          and state[r][1] == "present"
                          and state[r][0] != files[r][0])
        unchanged = sorted(r for r in files if r in state
                           and state[r][1] == "present"
                           and state[r][0] == files[r][0])
        missing = sorted(r for r, (sha, st) in state.items()
                         if st == "present" and r not in files)
        changed = bool(new or modified
                       or (missing if kind == "full" else False))
        # document layer delta (CD5-007): authoritative state is the
        # document table, not the data-file ledger
        dstate = self._doc_state()
        dnew = sorted(r for r in doc_files if r not in dstate)
        dmod = sorted(r for r in doc_files
                      if r in dstate and dstate[r] != doc_files[r][0])
        dunch = len(doc_files) - len(dnew) - len(dmod)
        dmissing = sorted(k for k in dstate if k not in doc_files)
        docs_changed = bool(dnew or dmod
                            or (dmissing if kind == "full" else False))
        changed = changed or docs_changed
        plan = {"kind": kind, "files_delivered": len(files),
                "new": _cap(new), "modified": _cap(modified),
                "unchanged": _cap(unchanged),
                "missing_in_delivery": _cap(missing),
                "symlinks_skipped": _cap(scan["symlinks_skipped"]),
                "retraction_possible": kind == "full",
                "changed": changed,
                "documents": {
                    "delivered": len(doc_files),
                    "new": _cap(dnew), "modified": _cap(dmod),
                    "unchanged": dunch,
                    "missing_in_delivery": _cap(dmissing),
                    "changed": docs_changed,
                    "note": (
                        "full delivery: documents absent from it will be"
                        " marked missing (versions and passages retained)"
                        if kind == "full" and dmissing else
                        "partial delivery: document absence proves"
                        " nothing" if dmissing else "")},
                "note": ("partial delivery: absence does NOT mean deletion"
                         if kind == "partial" and missing else
                         "full delivery: files missing from it will be"
                         " retracted at the next build"
                         if kind == "full" and missing else "")}
        status = "planned" if changed else "no_change"
        with self.store.con:
            self.store.con.execute(
                "INSERT INTO sync_delivery(enterprise_id,source_key,"
                "delivery_id,seq,kind,status,plan_json,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (self.ent, source_key, delivery_id, int(seq), kind, status,
                 json.dumps(plan), self.store.now()))
        return {"status": "ok", "delivery_id": delivery_id,
                "delivery_status": status, "plan": plan}

    def _reject(self, source_key, delivery_id, seq, kind, reason) -> dict:
        with self.store.con:
            self.store.con.execute(
                "INSERT INTO sync_delivery(enterprise_id,source_key,"
                "delivery_id,seq,kind,status,plan_json,error,created_at,"
                "completed_at) VALUES(?,?,?,?,?,'rejected',?,?,?,?)",
                (self.ent, source_key, delivery_id, int(seq), kind,
                 json.dumps({"reason": reason}), reason, self.store.now(),
                 self.store.now()))
        return {"status": "rejected", "delivery_id": delivery_id,
                "reason": reason}

    # ---------- 2. apply ----------
    def apply_delivery(self, source_key: str, delivery_id: str, *,
                       staging_root: str | Path | None = None,
                       force_retry: bool = False) -> dict:
        row = self._delivery_row(source_key, delivery_id)
        if row is None:
            raise SyncError(f"delivery {delivery_id!r} not registered")
        if row["status"] == "applied":
            return {"status": "replayed", "delivery_id": delivery_id,
                    "report": json.loads(row["report_json"] or "null")}
        if row["status"] == "no_change":
            return {"status": "no_change", "delivery_id": delivery_id,
                    "generation": None,
                    "note": "all files unchanged; no knowledge generation"
                            " was created"}
        if row["status"] == "rejected":
            return {"status": "rejected",
                    "reason": row["error"] or "rejected at intake"}
        if row["status"] == "failed" and not force_retry:
            raise SyncError(f"delivery previously failed ({row['error']});"
                            " pass force_retry=True to re-apply")
        plan = json.loads(row["plan_json"])
        kind = row["kind"]
        if staging_root is None:
            raise SyncError("staging_root required to apply")
        staging = Path(staging_root)
        mirror = self._mirror(source_key)
        candidate = mirror.with_name(mirror.name + f".new-{delivery_id}")
        t0 = time.monotonic()
        applied_gen = None
        try:
            # 1. build candidate corpus = current mirror + delivery
            if candidate.exists():
                shutil.rmtree(candidate)
            candidate.mkdir(parents=True)
            if mirror.exists():
                for p in mirror.rglob("*"):
                    if p.is_file() and not p.is_symlink() and not _is_doc_rel(
                            p.relative_to(mirror).as_posix()):
                        dst = candidate / p.relative_to(mirror)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(p, dst)
            for p in staging.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    relp = p.relative_to(staging).as_posix()
                    if _is_doc_rel(relp):
                        continue  # documents stage separately (CD5-007)
                    dst = candidate / relp
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dst)
            if kind == "full":
                for rel in plan["missing_in_delivery"]["items"]:
                    f = candidate / rel
                    if f.exists():
                        f.unlink()
            # 2. discovery over the merged corpus (EDDiE, via its CLI —
            #    the same public report contract every SOPHiE ingest uses;
            #    full pipeline so the report is complete, not metadata-only)
            eddie_db = self._eddie_db(source_key)
            report_dir = candidate.parent / f"report-{delivery_id}"
            for stage in (["discover", "--fresh"], ["analyze"],
                          ["classify"],
                          ["report", "--format", "json",
                           "--out", str(report_dir)]):
                r = subprocess.run(
                    [self.eddie_bin, "--db", str(eddie_db), "--quiet"]
                    + stage + ["--source", str(candidate)],
                    capture_output=True, text=True, timeout=300)
                if r.returncode != 0:
                    raise SyncError(
                        f"eddie {stage[0]} failed rc={r.returncode}:"
                        f" {r.stderr[-300:]}")
            reports = sorted(report_dir.glob("eddie_report_*.json"),
                             key=lambda p: p.stat().st_mtime)
            if not reports:
                raise SyncError("eddie produced no report file")
            report_path = reports[-1]
            # 3. ingest + build (existing atomic machinery)
            self.store.fault("sync:apply:before-build")
            snap = import_snapshot(self.store, report_path, candidate,
                                   self.ent, kind=kind)
            run = self.store.con.execute(
                "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
                " VALUES(?,?, 'running')",
                (snap, self.store.now())).lastrowid
            stats = run_extraction(self.store, snap, int(run), candidate)
            build = build_knowledge(self.store, snap, self.mapping_path)
            gen = build.get("generation")
            # 4. commit side effects: swap mirror, file state, registry
            old_mirror = None
            if mirror.exists():
                old_mirror = mirror.with_name(
                    mirror.name + f".old-{delivery_id}")
                mirror.rename(old_mirror)
            candidate.rename(mirror)
            if old_mirror is not None:
                shutil.rmtree(old_mirror)
            self._update_file_state(source_key, delivery_id, kind, staging,
                                    plan)
            registry.observe(self.store, self.ent, source_key, kind="sync",
                              actor="system:sophie-sync",
                              availability="available",
                              detail={"delivery_id": delivery_id,
                                      "generation": gen})
            applied_gen = gen
            # 4b. document layer (CD5-007): staged under documents/.
            # Full deliveries replace the docs-mirror (absent documents are
            # marked missing, versions retained); partial deliveries merge.
            # Never infer deletion from a partial export.
            doc_stage = [p for p in staging.rglob("*")
                         if p.is_file() and not p.is_symlink()
                         and _is_doc_rel(p.relative_to(staging).as_posix())]
            docs_report = self._apply_documents(
                source_key, delivery_id, kind, staging, doc_stage)
            report = {"delivery_id": delivery_id, "kind": kind,
                      "generation": gen, "snapshot_id": snap,
                      "plan": plan, "extraction_status": stats["status"],
                      "build_stats": {k: build.get(k) for k in (
                          "rows_processed", "facts_new",
                          "facts_retracted", "relationships_verified",
                          "status")},
                      "documents": docs_report,
                      "duration_s": round(time.monotonic() - t0, 2)}
            with self.store.con:
                self.store.con.execute(
                    "UPDATE sync_delivery SET status='applied',"
                    " report_json=?, generation=?, completed_at=?,"
                    " error=NULL WHERE id=?",
                    (json.dumps(report), gen, self.store.now(), row["id"]))
            from ..ops import emit
            emit(self.store, "sophie", "sync_applied",
                 enterprise_id=self.ent,
                 detail={"source_key": source_key,
                         "delivery_id": delivery_id, "kind": kind,
                         "generation": gen})
            return {"status": "applied", "delivery_id": delivery_id,
                    "generation": gen, "report": report}
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            if candidate.exists():
                shutil.rmtree(candidate, ignore_errors=True)
            with self.store.con:
                self.store.con.execute(
                    "UPDATE sync_delivery SET status='failed', error=?,"
                    " completed_at=? WHERE id=?",
                    (err, self.store.now(), row["id"]))
            from ..ops import emit
            emit(self.store, "sophie", "sync_failed",
                 enterprise_id=self.ent,
                 detail={"source_key": source_key,
                         "delivery_id": delivery_id,
                         "error": err[:300]})
            note = ("previous knowledge generation remains valid;"
                    " retry with force_retry=True")
            if applied_gen is not None:
                note = (f"dataset generation {applied_gen} was already"
                        " applied; the DOCUMENT stage failed and was rolled"
                        " back — the previous document versions remain"
                        " current and queryable; retry with"
                        " force_retry=True")
            return {"status": "failed", "delivery_id": delivery_id,
                    "error": err, "note": note}

    def _apply_documents(self, source_key: str, delivery_id: str,
                         kind: str, staging: Path,
                         doc_stage: list[Path]) -> dict | None:
        """Synchronize the document layer of a delivery (CD5-007).

        Returns None when the delivery carries no documents and the
        enterprise has no document layer to reconcile. Document ingest
        commits atomically; an interrupted run leaves the previous
        document generation intact. Invalidation bookkeeping is
        conservative (impact closure) and never breaks an applied sync."""
        if not doc_stage and not self._doc_state():
            return None
        from ..documents.ingest import ingest_documents
        docs_mirror = self._docs_mirror(source_key)
        self.store.fault("sync:apply:before-docs")
        if kind == "full":
            cand = docs_mirror.with_name(
                docs_mirror.name + f".new-{delivery_id}")
            if cand.exists():
                shutil.rmtree(cand)
            cand.mkdir(parents=True)
            for p in doc_stage:
                rel = p.relative_to(staging).as_posix()[
                    len(DOCS_SUBDIR) + 1:]
                dst = cand / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            old = None
            if docs_mirror.exists():
                old = docs_mirror.with_name(
                    docs_mirror.name + f".old-{delivery_id}")
                docs_mirror.rename(old)
            cand.rename(docs_mirror)
            if old is not None:
                shutil.rmtree(old)
            mode = "replace"
        else:
            docs_mirror.mkdir(parents=True, exist_ok=True)
            for p in doc_stage:
                rel = p.relative_to(staging).as_posix()[
                    len(DOCS_SUBDIR) + 1:]
                dst = docs_mirror / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            mode = "merge"
        stats = ingest_documents(self.store, self.ent, docs_mirror,
                                 full=(kind == "full"))
        changed_keys = sorted(stats.pop("changed_keys", []))
        impact = None
        lineage = None
        if changed_keys:
            try:
                from ..dependencies.impact import invalidate_for_paths
                impact = invalidate_for_paths(
                    self.store, self.ent, changed_keys,
                    actor="system:sophie-sync")
            except Exception as e:  # bookkeeping never breaks a sync
                impact = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            try:
                # CD5-008 pilot: EXACT invalidation for artifacts whose
                # recorded lineage names these documents. Coexists with
                # (never replaces) the conservative closure above.
                from ..dependencies import lineage
                lineage = lineage.on_documents_changed(
                    self.store, self.ent, changed_keys)
            except Exception as e:
                lineage = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return {"mode": mode, "delivered": len(doc_stage),
                "changed_keys": _cap(changed_keys), "ingest": stats,
                "impact": impact, "lineage": lineage}

    def _update_file_state(self, source_key, delivery_id, kind, staging,
                           plan):
        now = self.store.now()
        with self.store.con:
            for p in staging.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    rel = p.relative_to(staging).as_posix()
                    if _is_doc_rel(rel):
                        continue  # document ledger is the document table
                    sha, size = _file_sha(p), p.stat().st_size
                    prev = self.store.con.execute(
                        "SELECT 1 FROM sync_file_state WHERE enterprise_id=?"
                        " AND source_key=? AND rel_path=?",
                        (self.ent, source_key, rel)).fetchone()
                    if prev:
                        self.store.con.execute(
                            "UPDATE sync_file_state SET sha256=?, size=?,"
                            " status='present', last_delivery_id=?,"
                            " updated_at=? WHERE enterprise_id=?"
                            " AND source_key=? AND rel_path=?",
                            (sha, size, delivery_id, now, self.ent,
                             source_key, rel))
                    else:
                        self.store.con.execute(
                            "INSERT INTO sync_file_state(enterprise_id,"
                            "source_key,rel_path,sha256,size,status,"
                            "first_delivery_id,last_delivery_id,updated_at)"
                            " VALUES(?,?,?,?,?,'present',?,?,?)",
                            (self.ent, source_key, rel, sha, size,
                             delivery_id, delivery_id, now))
            if kind == "full":
                for rel in plan["missing_in_delivery"]["items"]:
                    self.store.con.execute(
                        "UPDATE sync_file_state SET status='absent',"
                        " last_delivery_id=?, updated_at=?"
                        " WHERE enterprise_id=? AND source_key=?"
                        " AND rel_path=?",
                        (delivery_id, now, self.ent, source_key, rel))

    # ---------- 3. status ----------
    def status(self, source_key: str | None = None) -> dict:
        args = [self.ent] + ([source_key] if source_key else [])
        dels = self.store.con.execute(
            "SELECT source_key, delivery_id, seq, kind, status, generation,"
            " error, created_at FROM sync_delivery WHERE enterprise_id=?"
            + (" AND source_key=?" if source_key else "")
            + " ORDER BY id DESC LIMIT 50", args).fetchall()
        files = self.store.con.execute(
            "SELECT source_key, status, COUNT(*) n FROM sync_file_state"
            " WHERE enterprise_id=?"
            + (" AND source_key=?" if source_key else "")
            + " GROUP BY source_key, status", args).fetchall()
        return {"deliveries": [dict(d) for d in dels],
                "file_state": [dict(f) for f in files]}


def _cap(items: list[str], n: int = 200) -> dict:
    return {"count": len(items), "items": items[:n],
            "truncated": len(items) > n}
