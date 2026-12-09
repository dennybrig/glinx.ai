"""GLINX restricted application gateway (CD5-011).

Loopback-only HTTP gateway exposing an allowlist of operations over the
SOPHiE fabric and the EvA public CLI. It is DISABLED BY DEFAULT: the
process binds nothing until an operator explicitly runs it with a
fabric path and a port, and it refuses any non-loopback bind address.

Security posture (tested in tests/test_gateway_cd511.py):
  * binds 127.0.0.1 only (any other --host is refused at startup)
  * authentication via CD5-009 sessions; the session token travels
    ONLY in an HttpOnly SameSite=Strict cookie — never in a URL query,
    never readable by page JavaScript, never logged
  * every route maps to a stable permission id through the CD5-010
    authorization layer; unknown routes/permissions are DENIED
  * state-changing requests require a custom X-GLINX-Requested-With
    header (classic cross-site form posts cannot set custom headers)
    and a same-origin Origin/Sec-Fetch-Site check
  * request bodies capped (--max-body, default 64 KiB); JSON only
  * bounded concurrency (--max-concurrent, default 4) -> 503 beyond
  * responses carry CSP (no inline/external script or style), nosniff,
    DENY framing, no-referrer, no-store; a correlation id is returned
    on every response and in every gateway audit event
  * error envelopes never contain stack traces, filesystem paths or
    engine internals; the raw failure goes to the audit detail
    (redacted) and the operator's stderr only
  * EvA is invoked ONLY as the public CLI subprocess contract
    (EVA_MODE=synthetic, --json), never imported; conversation session
    ids are namespaced per authenticated user server-side, so one
    user can never address another user's EvA session.

Honest limits: local synthetic single-tenant development grade.
Application-level controls only — not an OS-enforced boundary, no TLS
(loopback http; tokens are host-local), no production identity
management. Corporate deployment remains NO-GO.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import socketserver
import subprocess
import sys
import threading
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

REPO = Path(__file__).resolve().parents[2]
SOPHIE_ROOT = REPO / "SOPHiE"
EVA_BIN = REPO / "EvA" / "bin" / "eva"
WEB_ROOT = (REPO / "app" / "web").resolve()
if str(SOPHIE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOPHIE_ROOT))

from sophie.storage.db import Store          # noqa: E402
from sophie.query.api import QueryAPI        # noqa: E402
from sophie.security import auth, authz      # noqa: E402
from sophie import ops                       # noqa: E402

COOKIE = "glinx_session"
CSRF_HEADER = "X-GLINX-Requested-With"
CORR_HEADER = "X-GLINX-Request-Id"
MAX_QUESTION = 4000
SESSION_NS = re.compile(r"^[\w.\-]{1,64}$")

# Allowlist: (method, path) -> permission id, or sentinels.
PUBLIC = "public"
AUTHED = "session.view"
ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/healthz"): PUBLIC,
    ("POST", "/api/login"): PUBLIC,
    ("POST", "/api/logout"): AUTHED,
    ("GET", "/api/session"): AUTHED,
    ("GET", "/api/overview"): "overview.view",
    ("GET", "/api/sources"): "overview.view",
    ("POST", "/api/ask"): "question.ask",
    ("GET", "/api/quality"): "evidence.view",
    ("GET", "/api/documents"): "document.view",
    ("GET", "/api/status"): "status.view",
    ("GET", "/api/audit"): "audit.view",
    # governed human review (CD5-014)
    ("GET", "/api/review/queue"): "evidence.view",
    ("POST", "/api/review/decide"): "candidate.decide",
    ("POST", "/api/quality/resolve"): "dq.resolve",
    ("POST", "/api/memory/decide"): "org_memory.approve",
    ("POST", "/api/conflicts/decide"): "conflict.decide",
    ("GET", "/api/memory"): "org_memory.approve",
}
GOVERNED_POSTS = ("/api/review/decide", "/api/quality/resolve",
                  "/api/memory/decide", "/api/conflicts/decide")
DECISIONS = {"confirmed", "rejected", "reopened"}
DQ_STATUSES = {"resolved", "accepted_risk", "reopened", "open"}
MEM_DECISIONS = {"approve", "reject"}
STATIC_EXT = {".html": "text/html; charset=utf-8",
              ".css": "text/css; charset=utf-8",
              ".js": "text/javascript; charset=utf-8",
              ".svg": "image/svg+xml",
              ".ico": "image/x-icon"}


class Cfg:
    def __init__(self, **kw):
        self.fabric = kw["fabric"]
        self.eva_bin = str(kw.get("eva_bin", EVA_BIN))
        self.web_root = Path(kw.get("web_root", WEB_ROOT)).resolve()
        self.max_body = int(kw.get("max_body", 65536))
        self.max_concurrent = int(kw.get("max_concurrent", 4))
        self.ask_timeout = int(kw.get("ask_timeout", 120))
        self._slots = threading.Semaphore(self.max_concurrent)


class Handler(BaseHTTPRequestHandler):
    server_version = "GLINXGateway/0.1"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # ---- plumbing -----------------------------------------------------
    def log_message(self, fmt, *args):  # pragma: no cover - quiet
        pass

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return  # client vanished: not an event, not a leak
        socketserver.BaseRequestHandler.handle_error(
            self, request, client_address)

    def finish(self):
        try:
            socketserver.StreamRequestHandler.finish(self)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client closed while we were flushing

    def _audit(self, kind: str, ent: str = "?", detail=None,
               **extra):
        try:
            st = Store(self.server.cfg.fabric)
            try:
                d = {"rid": self._rid, **(detail or {}), **extra}
                ops.emit(st, "gateway", kind,
                         enterprise_id=ent or "?",
                         detail={k: v for k, v in d.items()
                                 if v is not None})
            finally:
                st.close()
        except Exception:
            pass

    def _headers(self, code: int, body: bytes, ctype: str,
                 extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; "
                         "style-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'self'")
        self.send_header(CORR_HEADER, self._rid)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict, extra=None):
        self._headers(code, json.dumps(obj, ensure_ascii=False,
                                       default=str).encode("utf-8"),
                      "application/json; charset=utf-8", extra)

    def _err(self, code: int, reason: str, rid: str | None = None):
        rid = rid or self._rid
        self._json(code, {"ok": False, "status": "error",
                          "error": reason, "rid": rid})

    # ---- request pipeline ---------------------------------------------
    def _session_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            ck = SimpleCookie()
            ck.load(raw)
            m = ck.get(COOKIE)
            return m.value if m else None
        except Exception:
            return None

    def _same_origin(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        sfs = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if sfs:
            return sfs in ("same-origin", "none")
        origin = (self.headers.get("Origin") or "").lower()
        if not origin:
            return True  # curl/non-browser clients send neither
        return origin.removeprefix("http://").removeprefix(
            "https://") == host

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method: str):
        self._rid = secrets.token_hex(6)
        cfg: Cfg = self.server.cfg
        path = urlparse(self.path).path
        if not self._same_origin():
            self._audit("cross_origin_blocked",
                        detail={"path": path})
            return self._err(403, "cross-origin request rejected")
        if method == "POST":
            if not self.headers.get(CSRF_HEADER):
                self._audit("csrf_rejected",
                            detail={"path": path})
                return self._err(403, "missing request header")
        perm = ROUTES.get((method, path))
        if perm is None:
            if method == "GET" and (path == "/" or
                                    path.startswith("/assets/")):
                return self._static(path)
            self._audit("route_denied",
                        detail={"path": path, "method": method})
            return self._err(404, "no such route")
        if not cfg._slots.acquire(blocking=False):
            return self._err(503, "gateway busy, retry shortly")
        try:
            self._dispatch(method, path, perm)
        except BrokenPipeError:
            pass
        except authz.AuthzError as e:
            # authz layer already emitted the structured deny
            self._err(403, str(e))
        except auth.AuthError as e:
            self._err(401, str(e))
        except Exception as e:  # never leak internals to the client
            self._audit("internal_error",
                        detail={"path": path,
                                "err": str(e)[:300]})
            print(f"[gateway rid={self._rid}] {method} {path}: {e!r}",
                  file=sys.stderr)
            self._err(500, "internal error")
        finally:
            cfg._slots.release()

    def _dispatch(self, method: str, path: str, perm: str):
        cfg: Cfg = self.server.cfg
        store = Store(cfg.fabric)
        try:
            ctx = None
            if perm != PUBLIC:
                token = self._session_token()
                ctx = (auth.verify_session(store, token)
                       if token else None)
                if ctx is None:
                    return self._err(401, "authentication required")
            if method == "POST":
                body = self._read_json()
                if body is None:
                    return
                return self._post(path, perm, ctx, body, store)
            return self._get(path, perm, ctx, store)
        finally:
            store.close()

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 1 << 40
        if length > self.server.cfg.max_body:
            self._err(413, "request body too large")
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            self._err(400, "invalid JSON body")
            return None
        if not isinstance(obj, dict):
            self._err(400, "JSON object expected")
            return None
        return obj

    # ---- static -------------------------------------------------------
    def _static(self, path: str):
        rel = "index.html" if path == "/" else path[len("/assets/"):]
        candidate = (self.server.cfg.web_root / rel).resolve()
        if not str(candidate).startswith(str(self.server.cfg.web_root)
                                         + os.sep) and \
           candidate != self.server.cfg.web_root:
            self._audit("traversal_blocked", {"path": path})
            return self._err(404, "no such file")
        ext = candidate.suffix.lower()
        if (candidate.is_dir() or not candidate.is_file()
                or ext not in STATIC_EXT):
            return self._err(404, "no such file")
        data = candidate.read_bytes()
        self._headers(200, data, STATIC_EXT[ext])

    # ---- POST routes --------------------------------------------------
    def _post(self, path: str, perm: str, ctx, body: dict, store):
        cfg: Cfg = self.server.cfg
        if path == "/api/login":
            u = body.get("username")
            p = body.get("password")
            if not isinstance(u, str) or not isinstance(p, str):
                return self._err(400, "username and password required")
            res = auth.authenticate(store, u, p)
            if not res.get("ok"):
                self._audit("login_denied", user=u,
                            reason=res.get("reason", "?"))
                return self._err(401,
                                 res.get("reason",
                                         "invalid credentials"))
            tok = res["token"]
            ctx = auth.verify_session(store, tok)
            self._audit("login", user=u)
            return self._json(200, {"ok": True, "status": "ok",
                                    "user": res["username"],
                                    "memberships":
                                        ctx["memberships"]},
                              extra={"Set-Cookie":
                                     f"{COOKIE}={tok}; HttpOnly; "
                                     "SameSite=Strict; Path=/"})
        # everything below needs a session
        if path == "/api/logout":
            auth.logout(store, self._session_token(),
                        reason="ui-logout")
            self._audit("logout", user=ctx["username"])
            return self._json(200, {"ok": True, "status": "ok"},
                              extra={"Set-Cookie":
                                     f"{COOKIE}=; HttpOnly; "
                                     "SameSite=Strict; Path=/; "
                                     "Max-Age=0"})
        if path == "/api/ask":
            return self._ask(ctx, body, store)
        if path in GOVERNED_POSTS:
            return self._gov(path, ctx, body, store)
        return self._err(404, "no such route")

    # ---- governed human review (CD5-014) --------------------------------
    def _gov(self, path: str, ctx, body: dict, store):
        ent = authz.resolve_enterprise(store, ctx,
                                       body.get("enterprise"))
        authz.require(store, ctx, ent, ROUTES[("POST", path)])
        api = QueryAPI(store, ent)
        reason = body.get("reason")
        if not isinstance(reason, str) or not (3 <= len(
                reason.strip()) <= 500):
            return self._err(400,
                             "reason (3-500 chars) is mandatory:"
                             " accountable humans record WHY")
        reason = reason.strip()
        user = ctx["username"]
        if path == "/api/review/decide":
            rid = body.get("relationship_id")
            dec = body.get("decision")
            if not isinstance(rid, int) or isinstance(rid, bool):
                return self._err(400, "relationship_id (int)"
                                 " required")
            if dec not in DECISIONS:
                return self._err(400, "decision must be "
                                 "confirmed|rejected|reopened")
            res = api.candidate_decide(rid, dec,
                                       decided_by=user,
                                       reason=reason)
            target = f"relationship:{rid}"
        elif path == "/api/quality/resolve":
            fid = body.get("finding_id")
            stt = body.get("status")
            if not isinstance(fid, str) or not (
                    1 <= len(fid) <= 64):
                return self._err(400, "finding_id required")
            if stt not in DQ_STATUSES:
                return self._err(400, "status must be " +
                                 "|".join(sorted(DQ_STATUSES)))
            res = api.dq_resolve(fid, stt, actor=user,
                                 note=reason)
            target = f"finding:{fid}"
        elif path == "/api/memory/decide":
            mid = body.get("memory_id")
            dec = body.get("decision")
            if not isinstance(mid, int) or isinstance(mid, bool):
                return self._err(400, "memory_id (int) required")
            if dec not in MEM_DECISIONS:
                return self._err(400, "decision must be "
                                 "approve|reject")
            res = (api.memory_approve(mid, approved_by=user,
                                      note=reason)
                   if dec == "approve" else
                   api.memory_reject(mid, rejected_by=user,
                                     reason=reason))
            target = f"memory:{mid}"
        else:  # /api/conflicts/decide — record only
            eid = body.get("entity_id")
            attr = body.get("attr")
            policy = body.get("policy")
            if not isinstance(eid, int) or isinstance(eid, bool) \
                    or not isinstance(attr, str) or not attr \
                    or not isinstance(policy, str) or not policy:
                return self._err(400,
                                 "entity_id, attr and policy"
                                 " required")
            res = {"ok": True, "status": "recorded",
                   "data": None,
                   "limitations": [
                       "policy selection is a DECISION RECORD:"
                       " applied by conflict-aware rebuilds, not"
                       " retroactively rewritten by the gateway"]}
            target = f"conflict:{eid}:{attr[:64]}"
        self._audit("decision." + path.split("/")[2], ent=ent,
                    user=user, target=target,
                    decision=str(body.get("decision")
                                 or body.get("status")
                                 or body.get("policy")),
                    reason=reason,
                    engine_status=str(res.get("status")))
        code = 200 if res.get("ok") else 422
        return self._json(code, {
            "ok": bool(res.get("ok")), "rid": self._rid,
            "status": res.get("status"),
            "data": _unwrap(res),
            "limitations": res.get("limitations", [])})

    def _ask(self, ctx, body: dict, store):
        cfg: Cfg = self.server.cfg
        q = body.get("question")
        if not isinstance(q, str) or not q.strip():
            return self._err(400, "question required")
        q = q.strip()[:MAX_QUESTION]
        ent = authz.resolve_enterprise(store, ctx,
                                       body.get("enterprise"))
        authz.require(store, ctx, ent, "question.ask")
        # Conversation continuity: the CLIENT keeps its own stable
        # session id; the gateway maps it (per authenticated user) to
        # the engine's opaque session uuid in a local state db. The
        # engine independently partitions sessions by (enterprise,
        # user), so a guessed id can never read another user's turns.
        raw_sid = body.get("session_id")
        if raw_sid is not None and (
                not isinstance(raw_sid, str) or
                not SESSION_NS.match(raw_sid)):
            return self._err(400, "invalid session_id")
        eng_sid = self._engine_session(ctx["username"], raw_sid)
        env = dict(os.environ)
        env.update({"EVA_MODE": "synthetic",
                    "EVA_SOPHIE_DB": str(cfg.fabric),
                    "EVA_SOPHIE_ROOT": str(SOPHIE_ROOT),
                    "EVA_SESSION_DB": str(Path(cfg.fabric).parent
                                          / "eva-sessions.db"),
                    "EVA_AUDIT_PATH": str(Path(cfg.fabric).parent
                                          / "eva-audit.jsonl")})
        cmd = [cfg.eva_bin, "--json", "--db", str(cfg.fabric),
               "--user", ctx["username"]]
        if eng_sid:
            cmd += ["--session", eng_sid]
        cmd += ["ask", q]
        try:
            proc = subprocess.run(cmd, capture_output=True,
                                  text=True, timeout=cfg.ask_timeout,
                                  env=env)
        except subprocess.TimeoutExpired:
            self._audit("ask_timeout", ent=ent, user=ctx["username"])
            return self._err(504, "engine timeout")
        except FileNotFoundError:
            return self._err(500, "engine unavailable")
        try:
            payload = json.loads(proc.stdout)
        except Exception:
            self._audit("ask_bad_engine_output", ent=ent,
                        out=proc.stdout[:200],
                        err=proc.stderr[:200])
            return self._err(502, "engine output unreadable")
        if raw_sid and payload.get("session_id"):
            self._remember_session(ctx["username"], raw_sid,
                                   str(payload["session_id"]))
        self._audit("ask", ent=ent, user=ctx["username"],
                    status=str(payload.get("answer_status") or
                               payload.get("status") or "?"))
        return self._json(200, {"ok": True, "rid": self._rid,
                                "engine_exit": proc.returncode,
                                "answer": payload})

    def _state_db(self):
        import sqlite3
        srv = self.server
        assert isinstance(srv, Server)
        path = str(Path(srv.cfg.fabric).parent / "gateway-state.db")
        con = sqlite3.connect(path, timeout=10)
        con.execute("CREATE TABLE IF NOT EXISTS gw_session("
                    "user TEXT, client TEXT, engine TEXT,"
                    "PRIMARY KEY(user, client))")
        return con

    def _engine_session(self, user: str, client_sid):
        if not client_sid:
            return None
        con = self._state_db()
        try:
            row = con.execute(
                "SELECT engine FROM gw_session WHERE user=? AND"
                " client=?", (user, client_sid)).fetchone()
            if row:
                return row[0]
        finally:
            con.close()
        # first contact with this client id: hand the engine a
        # user-namespaced seed; the engine creates its own uuid and
        # an unknown foreign id can never belong to another user
        return f"{user}@{client_sid}"

    def _remember_session(self, user, client_sid, engine_sid):
        if engine_sid == f"{user}@{client_sid}":
            return  # engine echoed/failed; nothing new learned
        con = self._state_db()
        try:
            con.execute("INSERT OR REPLACE INTO gw_session"
                        "(user,client,engine) VALUES(?,?,?)",
                        (user, client_sid, engine_sid))
            con.commit()
        finally:
            con.close()

    # ---- GET routes ---------------------------------------------------
    def _get(self, path: str, perm: str, ctx, store):
        cfg: Cfg = self.server.cfg
        qs = parse_qs(urlparse(self.path).query)
        if path == "/api/healthz":
            return self._json(200, {"ok": True, "status": "alive",
                                    "mode": "synthetic"})
        if path == "/api/session":
            return self._json(200, {"ok": True,
                                    "user": ctx["username"],
                                    "memberships":
                                        ctx["memberships"]})
        ent = authz.resolve_enterprise(
            store, ctx, (qs.get("enterprise") or [None])[0])
        authz.require(store, ctx, ent, perm)
        api = QueryAPI(store, ent)
        if path == "/api/overview":
            caps = _unwrap(api.capabilities())
            return self._json(200, {"ok": True, "data": {
                "counts": _counts(store, ent),
                "capabilities": {
                    "operations": (caps or {}).get(
                        "operations", []),
                    "limitations": _env_limits(
                        api.capabilities())},
                "coverage": _unwrap(api.coverage()),
                "freshness": _unwrap(api.freshness()),
                "dq": _unwrap(api.dq_summary()),
            }})
        if path == "/api/sources":
            return self._json(200, {"ok": True,
                                    "data": _unwrap(
                                        api.ops_status())})
        if path == "/api/quality":
            return self._json(200, {"ok": True, "data": {
                "summary": _unwrap(api.dq_summary()),
                "findings": _unwrap(api.dq_findings(
                    limit=_qs_int(qs, "limit", 50))),
            }})
        if path == "/api/documents":
            q = (qs.get("q") or [""])[0][:200]
            if not q:
                return self._err(400, "q parameter required")
            return self._json(200, api.search_documents(
                q, limit=_qs_int(qs, "limit", 10)))
        if path == "/api/status":
            return self._json(200, {"ok": True, "data": {
                "ops": _unwrap(api.ops_status()),
                "generations": _unwrap(
                    api.generations_list()),
            }})
        if path == "/api/review/queue":
            return self._json(200, {"ok": True, "data": _unwrap(
                api.view_review_queue(
                    limit=_qs_int(qs, "limit", 50)))})
        if path == "/api/memory":
            return self._json(200, {"ok": True, "data": _unwrap(
                api.memory_list())})
        if path == "/api/audit":
            return self._json(200, {"ok": True,
                                    "data": _unwrap(api.ops_events(
                                        limit=_qs_int(qs, "limit",
                                                      100)))})
        return self._err(404, "no such route")


def _unwrap(env):
    """SOPHiE envelopes carry payloads under 'data'; the UI gets
    plain payloads (single unwrap point, server-side)."""
    if isinstance(env, dict) and "data" in env and "ok" in env:
        return env["data"]
    return env


def _env_limits(env):
    if isinstance(env, dict):
        lim = env.get("limitations")
        if isinstance(lim, list):
            return lim
    return []


def _counts(store, ent: str) -> dict:
    out = {}
    for key, table in (("entities", "entity"),
                       ("relationships", "relationship"),
                       ("documents", "document"),
                       ("passages", "doc_passage")):
        try:
            out[key] = store.con.execute(
                f"SELECT COUNT(*) FROM {table}"
                " WHERE enterprise_id=?", (ent,)).fetchone()[0]
        except Exception:
            out[key] = None
    return out


def _qs_int(qs, key, default):
    try:
        v = int((qs.get(key) or [default])[0])
        return max(1, min(v, 500))
    except Exception:
        return default


class Server(ThreadingHTTPServer):
    """Threading server whose error path ignores client-vanished noise."""

    cfg: Cfg

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def make_server(host: str, port: int, cfg: Cfg):
    if host not in ("127.0.0.1", "localhost"):
        raise SystemExit("gateway refuses non-loopback bind: "
                         f"{host!r} (loopback-only by policy)")
    srv = Server((host, port), Handler)
    srv.daemon_threads = True
    srv.cfg = cfg
    return srv


def start(fabric: str, port: int, *, host="127.0.0.1",
          **cfg_kw) -> tuple:
    """Programmatic start (tests, acceptance): returns (server,
    thread). The server thread runs serve_forever and is daemonized."""
    cfg = Cfg(fabric=fabric, **cfg_kw)
    srv = make_server(host, port, cfg)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, th


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="GLINX loopback application gateway "
                    "(synthetic; disabled by default)")
    ap.add_argument("cmd", choices=["serve", "adduser"])
    ap.add_argument("--fabric", required=True,
                    help="SOPHiE knowledge fabric path")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8434)
    ap.add_argument("--max-body", type=int, default=65536)
    ap.add_argument("--max-concurrent", type=int, default=4)
    ap.add_argument("--username")
    ap.add_argument("--role")
    ap.add_argument("--enterprise")
    args = ap.parse_args(argv)
    if args.cmd == "adduser":
        if not (args.username and args.role and args.enterprise):
            print("adduser needs --username --role --enterprise")
            return 3
        pw = getpass.getpass("password: ")
        st = Store(args.fabric)
        try:
            auth.create_user(st, args.username, pw,
                             grant=[(args.enterprise, args.role)])
        finally:
            st.close()
        print(f"user {args.username!r} created "
              f"({args.role}@{args.enterprise})")
        return 0
    cfg = Cfg(fabric=args.fabric, max_body=args.max_body,
              max_concurrent=args.max_concurrent)
    srv = make_server(args.host, args.port, cfg)
    print(f"GLINX gateway (synthetic) listening on "
          f"http://{args.host}:{srv.server_address[1]} "
          f"(loopback-only; Ctrl-C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
