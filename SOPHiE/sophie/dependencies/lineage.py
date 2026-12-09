"""CD5-008: exact evidence-dependency lineage (PILOT, bounded scope).

Chain covered (and ONLY this chain):

    source document -> document version (row pinned by content hash)
    -> passage (row pinned by text hash)
    -> analytical operation (artifact)
    -> cached answer

Every dependency records: enterprise identity, artifact id + version,
source row ids, the EXACT content hash the operation read, the
knowledge generation, the dependency type and the authorization scope
it was computed under.

Validity rule (deny-by-default): an artifact is valid only while every
dependency verifies against live rows — same document row, status
'current', byte-identical content; same passage row, identical text
hash. Anything unverifiable (missing row, unknown type, artifact with
no dependencies recorded here) is STALE, never assumed good.

When a document changes (sync engine calls on_documents_changed),
dependent artifacts go stale, their cached answers go stale, and
reusable() refuses them — while artifacts whose lineage does not touch
the changed document stay valid: that exactness is the point of the
pilot. Everything OUTSIDE this chain keeps the conservative
invalidation closure in dependencies.impact; this module never
weakens it and never improves cache-hit rates at the cost of
correctness or authorization (reuse is per account, per enterprise,
per authscope).

History is never destroyed: stale artifacts and answers stay
queryable, labelled with why and when they went stale.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def question_signature(enterprise: str, account: str, question: str,
                       authscope: str) -> str:
    canon = json.dumps({"e": enterprise, "a": account, "q": question,
                        "s": authscope},
                       sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:20]


def register_artifact(store, enterprise_id: str, *, op: str,
                      params: dict, authscope: str,
                      passage_ids: list[int] | None = None,
                      document_ids: list[int] | None = None) -> str:
    """Record an analytical operation and its exact document/passage
    dependencies, resolved against CURRENT rows (the bytes the
    operation actually read). Raises if any referenced row is not a
    current document row — lineage is anchored to current evidence."""
    con = store.con
    gen_row = con.execute(
        "SELECT COALESCE(MAX(generation),0) g FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()
    gen = gen_row["g"]
    aid = uuid.uuid4().hex
    now = _now()
    deps = []
    for pid in sorted(set(passage_ids or [])):
        p = con.execute(
            "SELECT p.id, p.document_id, p.text_sha256, d.doc_key,"
            " d.status FROM doc_passage p JOIN document d"
            " ON d.id = p.document_id WHERE p.id=? AND p.enterprise_id=?",
            (pid, enterprise_id)).fetchone()
        if p is None or p["status"] != "current":
            raise ValueError(
                f"passage {pid} is not a current-document passage;"
                " lineage must anchor to current evidence")
        deps.append(("passage", p["document_id"], p["doc_key"], pid,
                     p["text_sha256"]))
    for did in sorted(set(document_ids or [])):
        d = con.execute(
            "SELECT id, doc_key, content_sha256, status FROM document"
            " WHERE id=? AND enterprise_id=?",
            (did, enterprise_id)).fetchone()
        if d is None or d["status"] != "current":
            raise ValueError(
                f"document row {did} is not current; lineage must"
                " anchor to current evidence")
        deps.append(("document_version", did, d["doc_key"], None,
                     d["content_sha256"]))
    if not deps:
        raise ValueError(
            "lineage requires at least one evidence dependency"
            " (deny-by-default: an artifact with unverifiable inputs"
            " is not tracked as valid)")
    with con:
        con.execute(
            "INSERT INTO lineage_artifact(id,enterprise_id,op,"
            " params_json,artifact_version,knowledge_generation,"
            " authscope,status,created_at)"
            " VALUES(?,?,?,?,?,?,?,'valid',?)",
            (aid, enterprise_id, op,
             json.dumps(params, sort_keys=True, ensure_ascii=False),
             1, gen, authscope, now))
        for dtype, doc_id, dkey, pid, sha in deps:
            con.execute(
                "INSERT INTO lineage_dependency(artifact_id,"
                " enterprise_id,dep_type,document_id,doc_key,"
                " passage_id,content_sha256,knowledge_generation,"
                " authscope,valid,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,1,?)",
                (aid, enterprise_id, dtype, doc_id, dkey, pid, sha,
                 gen, authscope, now))
    return aid


def _verify_dep(con, dep) -> tuple[bool, str]:
    if dep["dep_type"] == "passage":
        row = con.execute(
            "SELECT p.text_sha256, d.status FROM doc_passage p"
            " JOIN document d ON d.id=p.document_id"
            " WHERE p.id=? AND p.enterprise_id=?",
            (dep["passage_id"], dep["enterprise_id"])).fetchone()
        if row is None:
            return False, "passage row no longer exists"
        if row["status"] != "current":
            return False, f"document is {row['status']!r}, not current"
        if row["text_sha256"] != dep["content_sha256"]:
            return False, "passage text hash differs"
        return True, ""
    if dep["dep_type"] == "document_version":
        row = con.execute(
            "SELECT content_sha256, status FROM document WHERE id=?"
            " AND enterprise_id=?",
            (dep["document_id"], dep["enterprise_id"])).fetchone()
        if row is None:
            return False, "document row no longer exists"
        if row["status"] != "current":
            return False, f"document is {row['status']!r}, not current"
        if row["content_sha256"] != dep["content_sha256"]:
            return False, "document content hash differs"
        return True, ""
    return False, f"unknown dependency type {dep['dep_type']!r}"


def validate_artifact(store, enterprise_id: str, artifact_id: str) -> dict:
    """Re-verify every dependency against live rows; record staleness
    when found. Deny-by-default: unknown artifact or empty lineage is
    NOT valid."""
    con = store.con
    art = con.execute(
        "SELECT * FROM lineage_artifact WHERE id=? AND enterprise_id=?",
        (artifact_id, enterprise_id)).fetchone()
    if art is None:
        return {"status": "unknown",
                "reason": "artifact not found in this enterprise"}
    deps = con.execute(
        "SELECT * FROM lineage_dependency WHERE artifact_id=?"
        " AND enterprise_id=?", (artifact_id, enterprise_id)).fetchall()
    if not deps:
        return {"status": "stale",
                "reason": "no lineage recorded (unverifiable)"}
    problems = []
    for dep in deps:
        ok, why = _verify_dep(con, dep)
        if not ok and dep["valid"]:
            with con:
                con.execute(
                    "UPDATE lineage_dependency SET valid=0,"
                    " invalidated_at=?, invalidation_reason=?"
                    " WHERE id=?", (_now(), why, dep["id"]))
        if not ok:
            problems.append(f"{dep['dep_type']}"
                            f"{'#' + str(dep['passage_id'] or dep['document_id'])}"
                            f": {why}")
    status = "valid" if not problems else "stale"
    if status == "stale" and art["status"] == "valid":
        with con:
            con.execute(
                "UPDATE lineage_artifact SET status='stale',"
                " stale_at=?, stale_reason=? WHERE id=?",
                (_now(), "; ".join(problems)[:400], artifact_id))
            # cached answers of a stale artifact stop being reusable
            con.execute(
                "UPDATE lineage_answer SET status='stale', stale_at=?"
                " WHERE artifact_id=? AND status='fresh'",
                (_now(), artifact_id))
    return {"status": status,
            "artifact_version": art["artifact_version"],
            "authscope": art["authscope"],
            "knowledge_generation": art["knowledge_generation"],
            "dependencies": [
                {"type": d["dep_type"], "doc_key": d["doc_key"],
                 "passage_id": d["passage_id"],
                 "valid": bool(d["valid"]) and not any(
                     p.startswith(d["dep_type"]) for p in problems),
                 "content_sha256": d["content_sha256"][:16]}
                for d in deps],
            "problems": problems}


def on_documents_changed(store, enterprise_id: str,
                         doc_keys: list[str]) -> dict:
    """Hook called by the sync engine after documents changed. Marks
    exactly the affected artifacts/answers stale. Only artifacts whose
    recorded dependencies name the changed doc_keys can go stale here
    — that exactness is why unrelated artifacts keep their cache."""
    keys = sorted(set(doc_keys))
    if not keys:
        return {"checked": 0, "artifacts_staled": []}
    con = store.con
    ph = ",".join("?" * len(keys))
    art_ids = [r["artifact_id"] for r in con.execute(
        f"SELECT DISTINCT artifact_id FROM lineage_dependency WHERE"
        f" enterprise_id=? AND doc_key IN ({ph})",
        [enterprise_id] + keys).fetchall()]
    staled = []
    for aid in art_ids:
        res = validate_artifact(store, enterprise_id, aid)
        if res["status"] != "valid":
            staled.append({"artifact_id": aid,
                           "reason": res.get("reason")
                           or "; ".join(res.get("problems", []))})
    return {"checked": len(art_ids), "artifacts_staled": staled,
            "scope": "exact lineage over document chains only;"
                     " conservative invalidation covers everything else"}


def store_answer(store, enterprise_id: str, *, artifact_id: str,
                 account: str, question: str, answer: dict,
                 evidence: list, authscope: str) -> str:
    """Cache an answer under its artifact. Reuse is bound to the
    artifact's authscope and to the owning account — never widened."""
    con = store.con
    art = con.execute(
        "SELECT * FROM lineage_artifact WHERE id=? AND enterprise_id=?",
        (artifact_id, enterprise_id)).fetchone()
    if art is None:
        raise ValueError("artifact not found in this enterprise")
    if art["authscope"] != authscope:
        raise ValueError(
            "authscope mismatch: an answer may not be cached under a"
            " different authorization scope than its lineage")
    ans_id = uuid.uuid4().hex
    now = _now()
    with con:
        con.execute(
            "UPDATE lineage_answer SET status='superseded' WHERE"
            " enterprise_id=? AND account=? AND question_sig=?"
            " AND status='fresh'",
            (enterprise_id, account,
             question_signature(enterprise_id, account, question,
                                authscope)))
        con.execute(
            "INSERT INTO lineage_answer(id,artifact_id,enterprise_id,"
            " account,question,question_sig,answer_json,evidence_json,"
            " knowledge_generation,status,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,'fresh',?)",
            (ans_id, artifact_id, enterprise_id, account, question,
             question_signature(enterprise_id, account, question,
                                authscope),
             json.dumps(answer, ensure_ascii=False),
             json.dumps(evidence, ensure_ascii=False),
             art["knowledge_generation"], now))
    return ans_id


def reusable(store, enterprise_id: str, *, account: str, question: str,
             authscope: str) -> dict:
    """Decide whether a cached answer may be reused. Live-validates
    the lineage first (a document may have changed without a sync
    event being seen). Stale answers are NEVER returned as current;
    they stay readable via history()."""
    con = store.con
    sig = question_signature(enterprise_id, account, question, authscope)
    row = con.execute(
        "SELECT * FROM lineage_answer WHERE enterprise_id=? AND"
        " account=? AND question_sig=? AND status='fresh'"
        " ORDER BY created_at DESC LIMIT 1",
        (enterprise_id, account, sig)).fetchone()
    if row is None:
        last = con.execute(
            "SELECT * FROM lineage_answer WHERE enterprise_id=?"
            " AND account=? AND question_sig=? ORDER BY created_at"
            " DESC LIMIT 1", (enterprise_id, account, sig)).fetchone()
        if last is not None and last["status"] == "stale":
            return {"reusable": False,
                    "reason": "cached answer is stale (lineage no"
                              " longer valid)",
                    "stale_answer_id": last["id"]}
        return {"reusable": False, "reason": "no cached answer"}
    v = validate_artifact(store, enterprise_id, row["artifact_id"])
    if v["status"] != "valid":
        return {"reusable": False,
                "reason": "lineage no longer valid: "
                          + (v.get("reason")
                             or "; ".join(v.get("problems", []))),
                "stale_answer_id": row["id"]}
    return {"reusable": True, "answer": json.loads(row["answer_json"]),
            "evidence": json.loads(row["evidence_json"]),
            "computed_at": row["created_at"],
            "lineage_status": v,
            "knowledge_class": "historical_analytical_result"}


def history(store, enterprise_id: str, *, artifact_id: str | None = None,
            account: str | None = None) -> list[dict]:
    """Historical answers remain accessible (labelled, never deleted).
    account filters to the caller's OWN answers; passing None is only
    for audits and must not be wired to a user-facing path without an
    explicit auditor authorization scope."""
    con = store.con
    q = ("SELECT * FROM lineage_answer WHERE enterprise_id=?"
         + (" AND artifact_id=?" if artifact_id else "")
         + (" AND account=?" if account else "")
         + " ORDER BY created_at DESC")
    args = ([enterprise_id] + ([artifact_id] if artifact_id else [])
            + ([account] if account else []))
    return [{"id": r["id"], "artifact_id": r["artifact_id"],
             "account": r["account"], "question": r["question"],
             "status": r["status"], "created_at": r["created_at"],
             "stale_at": r["stale_at"],
             "answer": json.loads(r["answer_json"])}
            for r in con.execute(q, args).fetchall()]
