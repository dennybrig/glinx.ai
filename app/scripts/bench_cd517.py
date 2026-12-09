"""CD5-017: bounded application-layer benchmarks (synthetic data).

Measures the gateway + engine surfaces the GUI actually uses, against
a COPY of the gate fabric in a scratch dir (audit writes never touch
the gate artifact). Deterministic provider only — no model calls.
Numbers are local single-machine measurements, not capacity claims.

Run: python3 app/scripts/bench_cd517.py
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MONO = HERE.parent.parent
sys.path.insert(0, str(MONO / "SOPHiE"))
sys.path.insert(0, str(MONO / "app" / "gateway"))

import gateway as gw                                        # noqa: E402
from sophie.security import auth                            # noqa: E402

GATE = Path.home() / ".hermes/cache/scratch/cd309_gate/fabric.db"
PW = "bench-pass-99!"
USER = "bench"


def timed(fn, n=50, warmup=3):
    xs = []
    for i in range(n + warmup):
        t0 = time.perf_counter()
        fn()
        dt = (time.perf_counter() - t0) * 1000.0
        if i >= warmup:
            xs.append(dt)
    xs.sort()
    return {"n": n, "p50_ms": round(statistics.median(xs), 2),
            "p95_ms": round(xs[max(0, int(len(xs) * 0.95) - 1)], 2),
            "max_ms": round(xs[-1], 2)}


class C:
    def __init__(self, port):
        self.port = port
        self.cookie = None

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=120)
        h = {}
        if self.cookie:
            h["Cookie"] = self.cookie
        if body is not None:
            h["Content-Type"] = "application/json"
            h["X-GLINX-Requested-With"] = "glinx-app"
        conn.request(method, path,
                     body=json.dumps(body).encode()
                     if body is not None else None,
                     headers=h)
        r = conn.getresponse()
        r.read()
        sc = r.getheader("Set-Cookie")
        if r.status == 200 and sc and not self.cookie:
            self.cookie = sc.split(";")[0]
        conn.close()
        return r.status


def main() -> int:
    if not GATE.exists():
        print("gate fabric missing:", GATE)
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="bench-cd517-"))
    fabric = tmp / "fabric.db"
    shutil.copy(GATE, fabric)
    store_conn = __import__("sqlite3").connect(fabric)
    store = None
    from sophie.storage.db import Store
    store = Store(fabric)
    try:
        auth.create_user(store, USER, PW,
                         grant=[("SYN-MR", "enterprise_admin")])
    except Exception:
        pass
    srv, _ = gw.start(str(fabric), 0)
    port = srv.server_address[1]
    c = C(port)
    c.req("POST", "/api/login",
          {"username": USER, "password": PW})

    # sanity: every timed route must actually succeed (a silent 401
    # would benchmark nothing and look fast)
    for m, path, body in (
            ("GET", "/api/overview", None),
            ("GET", "/api/documents?q=entregas", None),
            ("GET", "/api/quality", None),
            ("POST", "/api/ask",
             {"question": "How much stock of SYN-PRT-9001 exists "
                          "in ALM-VZ warehouse?",
              "session_id": "bench-s"})):
        st = c.req(m, path, body)
        if st != 200:
            print(f"sanity FAIL {m} {path} -> {st}")
            return 1
    res = {}
    res["login_bcrypt"] = timed(
        lambda: C(port).req("POST", "/api/login",
                            {"username": USER, "password": PW}),
        n=10, warmup=1)
    res["overview_http"] = timed(
        lambda: c.req("GET", "/api/overview"), n=100)
    res["documents_search_http"] = timed(
        lambda: c.req("GET", "/api/documents?q=entregas"), n=50)
    res["quality_http"] = timed(
        lambda: c.req("GET", "/api/quality"), n=50)
    res["ask_inventory_http"] = timed(
        lambda: c.req("POST", "/api/ask",
                      {"question":
                       "How much stock of SYN-PRT-9001 exists in "
                       "ALM-VZ warehouse?",
                       "session_id": "bench-s"}), n=30, warmup=2)

    # concurrency: 8 threads on read routes
    def burn():
        cc = C(port)
        cc.req("POST", "/api/login",
               {"username": USER, "password": PW})
        end = time.time() + 5.0
        n = 0
        while time.time() < end:
            if cc.req("GET", "/api/overview") == 200:
                n += 1
        counts.append(n)
    counts = []
    ts = [threading.Thread(target=burn) for _ in range(8)]
    t0 = time.time()
    [t.start() for t in ts]
    [t.join() for t in ts]
    wall = time.time() - t0
    res["concurrent_reads"] = {
        "threads": 8, "wall_s": round(wall, 2),
        "total_requests": sum(counts),
        "req_per_s": round(sum(counts) / wall, 1)}

    srv.shutdown()
    srv.server_close()
    store.con.close()
    store_conn.close()
    out = {"date": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "fabric": str(GATE),
           "note": "local single-machine synthetic measurements; "
                   "bcrypt login is intentionally expensive; ask "
                   "includes full CLI subprocess startup",
           "results": res}
    txt = json.dumps(out, indent=2)
    (MONO / "reports" / "cd517_bench.json").write_text(txt)
    shutil.rmtree(tmp, ignore_errors=True)
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
