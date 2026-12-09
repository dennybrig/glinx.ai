"""CD5-016: integrated 23-step synthetic application acceptance.

Real processes end to end: SyncEngine deliveries (with the document
layer), the loopback gateway over real HTTP, the EvA engine through
its public CLI, role-gated governed decisions, and the audit trail.
Expected values are recomputed from RAW CSVs / the DB — never from
the thing under test. Synthetic data only; no corporate files, no
model access. Exit code non-zero if any step fails.

Run: python3 app/tests/acceptance_cd516.py [--out FILE]
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MONO = HERE.parent.parent
SOPHIE = MONO / "SOPHiE"
sys.path.insert(0, str(SOPHIE))
sys.path.insert(0, str(SOPHIE / "scripts"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(MONO / "app" / "gateway"))

import gateway as gw                                     # noqa: E402
from sophie.storage.db import Store                      # noqa: E402
from sophie.sources import registry                      # noqa: E402
from sophie.sync import SyncEngine                       # noqa: E402
from sophie.security import auth                         # noqa: E402
from acceptance_cd4 import build_snapshot, rd, FILES, EDDIE  # noqa: E402

ENT = "SYN-MR"
PW = "accept-pass-99!"
ADMIN = "acc.admin"
VIEWER = "acc.viewer"
results = []


def check(step, name, expected, observed):
    ok = expected == observed
    results.append({"step": step, "name": name,
                    "expected": expected, "observed": observed,
                    "pass": ok})
    print(f"[{'PASS' if ok else 'FAIL'}] step {step:>2}: {name} "
          f"expected={expected!r} observed={observed!r}")
    return ok


def req(port, method, path, body=None, cookie=None, csrf=True,
        origin=None, raw_body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
    headers = {}
    if csrf and method == "POST":
        headers["X-GLINX-Requested-With"] = "glinx-app"
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    data = None
    if raw_body is not None:
        data = raw_body
        headers["Content-Type"] = "application/json"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    payload = r.read()
    out = (r.status, dict(r.getheaders()), payload)
    conn.close()
    return out


def jbody(p):
    try:
        return json.loads(p.decode())
    except Exception:
        return {}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="acc-cd516-"))
    store_path = tmp / "fabric.db"
    store = Store(store_path)
    store.con.execute(
        "INSERT INTO enterprise(id,name) VALUES(?,?)",
        (ENT, "MR Sintetica"))
    store.con.commit()
    registry.register(store, ENT, {"source_key": "erp.csv",
                                   "name": "ERP CSV export",
                                   "source_type": "csv_dataset",
                                   "business_function": "ops"},
                      registered_by="human:admin")
    eng = SyncEngine(store, ENT, eddie_bin=str(EDDIE),
                     mapping_path=str(SOPHIE / "synthetic" /
                                      "mappings" /
                                      "mr_mappings.json"),
                     work_root=tmp / "sync")

    # step 1: full delivery with datasets AND documents applies
    sA = tmp / "stagingA"
    build_snapshot(SOPHIE / "synthetic" / "corpus", sA, "A")
    (sA / "documents").mkdir(parents=True, exist_ok=True)
    (sA / "documents" / "aviso_cd516.md").write_text(
        "# Aviso CD516\n\nUmbral especial CD516: 777.25 MXN\n"
        "token OMEGA-44411\n", encoding="utf-8")
    out1 = (eng.register_delivery("erp.csv", "D1", seq=1,
                                  kind="full", staging_root=sA,
                                  actor="human:admin"),
            eng.apply_delivery("erp.csv", "D1", staging_root=sA))[1]
    check(1, "full sync (data + documents) applied",
          "applied", out1.get("status"))

    n_ent = store.con.execute(
        "SELECT COUNT(*) FROM entity WHERE enterprise_id=?",
        (ENT,)).fetchone()[0]
    check(2, "fabric populated (entities > 100)", True, n_ent > 100)

    # gateway up
    auth.create_user(store, ADMIN, PW,
                     grant=[(ENT, "enterprise_admin")])
    auth.create_user(store, VIEWER, PW,
                     grant=[(ENT, "read_only_viewer")])
    srv, _ = gw.start(str(store_path), 0)
    port = srv.server_address[1]

    st, hdr, _ = req(port, "GET", "/api/healthz")
    check(3, "healthz 200 with CSP",
          (200, True),
          (st, "Content-Security-Policy" in hdr))
    st, _, _ = req(port, "GET", "/api/overview")
    check(4, "protected route unauthenticated -> 401", 401, st)

    st, hdr, _ = req(port, "POST", "/api/login",
                     {"username": ADMIN, "password": "wrong"})
    check(5, "wrong password -> 401, no cookie",
          (401, False), (st, "Set-Cookie" in hdr))
    st, hdr, body = req(port, "POST", "/api/login",
                        {"username": ADMIN, "password": PW})
    cookie = hdr.get("Set-Cookie", "").split(";")[0]
    check(6, "admin login sets HttpOnly cookie",
          (200, True),
          (st, "HttpOnly" in hdr.get("Set-Cookie", "")))
    st, _, body = req(port, "GET", "/api/session", cookie=cookie)
    j = jbody(body)
    check(7, "session identity + role",
          (ADMIN, ["enterprise_admin"]),
          (j.get("user"), [m["role"] for m in
                           j.get("memberships", [])]))
    st, _, body = req(port, "GET", "/api/overview", cookie=cookie)
    counts = jbody(body)["data"]["counts"]
    check(8, "overview counts match DB (server truth)",
          n_ent, counts["entities"])

    # asked business question vs RAW CSV ground truth
    raw_orders = len([r for r in rd(sA / FILES[3])
                      if r["cliente_id"] == "SYN-CLI-1007"])
    st, _, body = req(port, "POST", "/api/ask",
                      {"question": "How many orders has customer "
                                   "SYN-CLI-1007 placed?",
                       "session_id": "acc-1"}, cookie=cookie)
    a = jbody(body).get("answer", {})
    check(9, "ask answered; count matches raw CSV",
          (200, "answered", 1),
          (st, a.get("answer_status"),
           int(str(raw_orders) in (a.get("direct_answer") or ""))))

    st, _, body = req(port, "POST", "/api/ask",
                      {"question": "What will sales be next year?",
                       "session_id": "acc-1"}, cookie=cookie)
    a = jbody(body).get("answer", {})
    check(10, "forecasting refuses honestly (not answered)",
          True, a.get("answer_status") in ("clarify", "abstain"))

    st, _, body = req(port, "POST", "/api/ask",
                      {"question": "What is their total value?",
                       "session_id": "acc-1"}, cookie=cookie)
    check(11, "anaphoric follow-up on same session answers",
          (200, "answered"),
          (st, jbody(body).get("answer", {})
           .get("answer_status")))

    st, _, body = req(port, "GET", "/api/quality", cookie=cookie)
    j = jbody(body)
    check(12, "DQ endpoint returns summary+findings", True,
          "summary" in j.get("data", {}) and
          "findings" in j.get("data", {}))

    st, _, body = req(port, "GET",
                      "/api/documents?q=OMEGA-44411",
                      cookie=cookie)
    hits = (jbody(body).get("data") or {}).get("results", [])
    check(13, "delivered document searchable (token)",
          True, any("aviso_cd516" in json.dumps(h) for h in hits))

    # partial delivery revises the document
    sB = tmp / "stagingB"
    (sB / "documents").mkdir(parents=True, exist_ok=True)
    (sB / "documents" / "aviso_cd516.md").write_text(
        "# Aviso CD516 rev2\n\nUmbral especial CD516: 999.75 MXN\n"
        "token SIGMA-55522 (reemplaza OMEGA-44411)\n",
        encoding="utf-8")
    eng.register_delivery("erp.csv", "D2", seq=2, kind="partial",
                          staging_root=sB, actor="human:admin")
    out2 = eng.apply_delivery("erp.csv", "D2", staging_root=sB)
    st, _, body = req(port, "GET",
                      "/api/documents?q=SIGMA-55522",
                      cookie=cookie)
    hits2 = (jbody(body).get("data") or {}).get("results", [])
    check(14, "revised document searchable after partial sync",
          ("applied", True),
          (out2.get("status"),
           any("SIGMA-55522" in json.dumps(h) for h in hits2)))

    st, hdr, _ = req(port, "POST", "/api/login",
                     {"username": VIEWER, "password": PW})
    vck = hdr.get("Set-Cookie", "").split(";")[0]
    st, _, _ = req(port, "GET", "/api/review/queue", cookie=vck)
    check(15, "viewer may read review queue", 200, st)
    st, _, _ = req(port, "POST", "/api/review/decide",
                   {"relationship_id": 1,
                    "decision": "confirmed",
                    "reason": "viewer should be denied here"},
                   cookie=vck)
    check(16, "viewer denied candidate decision -> 403", 403, st)
    st, _, _ = req(port, "POST", "/api/conflicts/decide",
                   {"entity_id": 1, "attr": "x",
                    "policy": "authority",
                    "reason": "viewer denied conflict decision"},
                   cookie=vck)
    check(17, "viewer denied conflict decision -> 403", 403, st)

    st, _, body = req(port, "POST", "/api/conflicts/decide",
                      {"entity_id": 7, "attr": "country",
                       "policy": "authority",
                       "reason": "acceptance: manifest is authority"},
                      cookie=cookie)
    check(18, "admin conflict decision recorded", (200, "recorded"),
          (st, jbody(body).get("status")))
    row = store.con.execute(
        "SELECT detail_json FROM op_event WHERE "
        "kind='decision.conflicts' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    d = json.loads(row[0]) if row else {}
    check(19, "decision audit has actor + reason",
          (ADMIN, "acceptance: manifest is authority"),
          (d.get("user"), d.get("reason")))

    st, _, _ = req(port, "POST", "/api/login",
                   {"username": ADMIN, "password": PW},
                   csrf=False)
    check(20, "POST without CSRF header -> 403", 403, st)
    st, _, _ = req(port, "POST", "/api/ask",
                   {"question": "x", "session_id": "acc-1"},
                   cookie=cookie, origin="http://evil.example")
    check(21, "cross-origin POST -> 403", 403, st)
    st, _, _ = req(port, "POST", "/api/login",
                   raw_body=b'{"username":"' + b"a" * 100000 +
                   b'"}')
    check(22, "oversize body -> 413", 413, st)

    st, _, _ = req(port, "POST", "/api/logout", {}, cookie=cookie)
    st2, _, _ = req(port, "GET", "/api/session", cookie=cookie)
    n_events = store.con.execute(
        "SELECT COUNT(*) FROM op_event").fetchone()[0]
    check(23, "logout kills session; audit trail non-trivial",
          (200, 401, True),
          (st, st2, n_events >= 10))

    srv.shutdown()
    srv.server_close()
    store.con.close()
    passed = sum(1 for r in results if r["pass"])
    print(f"\nCD5-016 acceptance: {passed}/{len(results)} steps")
    out = tmp / "cd516_acceptance.json" if "--out" not in sys.argv \
        else Path(sys.argv[sys.argv.index("--out") + 1])
    out.write_text(json.dumps(
        {"date": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
         "passed": passed, "total": len(results),
         "results": results}, indent=2))
    print("report:", out)
    shutil.copy(out, MONO / "reports" / "cd516_acceptance.json")
    print("copied to reports/cd516_acceptance.json")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
