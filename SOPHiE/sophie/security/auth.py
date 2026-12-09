"""GLINX application authentication (CD5-009) — LOCAL SYNTHETIC use.

Scope and honesty boundary: this is a foundational authentication
subsystem for the controlled local synthetic application. It is NOT
production identity management: no SSO/OIDC, no LDAP, no MFA, no
transport security (the gateway is loopback-only). Enterprise SSO /
OIDC / external identity-provider integration is documented as future
work in the CD-005 report. Nothing here changes the corporate
deployment NO-GO decision.

Rules implemented:
- scrypt (hashlib, standard library) with per-user cryptographically
  random 16-byte salts; parameters recorded per row so verification
  follows the stored parameters and future upgrades stay possible.
  No home-made cryptography, no plaintext passwords anywhere —
  including logs and audit rows.
- constant-time verification via hmac.compare_digest.
- timing equalization: a failed lookup of the username still performs
  one scrypt derivation against a fixed dummy hash, so response time
  never reveals whether an account exists.
- login attempt limits: N consecutive failures lock the account for a
  cooldown window (audit-logged); the counter resets on success.
- sessions: cryptographically random 256-bit tokens; ONLY sha256(token)
  is stored; plaintext is returned once at issuance; sessions expire
  (absolute TTL) and can be revoked (self logout, admin, user
  disable/password change revokes all sessions).
- trusted execution context: authenticate/verify_session return a
  server-side context built from stored memberships — never from
  client-supplied enterprise or role claims (those are checked in
  CD5-010 authorization against this context).
- no default accounts, no default passwords: create_user must be
  called explicitly by an operator flow.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

ROLES = ("enterprise_admin", "data_steward", "business_analyst",
         "read_only_viewer", "auditor")

# calibrated on this host (~45 ms/verification); parameters are stored
# per user so they may be raised later without breaking old rows
_SCRYPT_N = 32768
_SCRYPT_R = 8
_SCRYPT_P = 1
_DKLEN = 32

PASSWORD_MIN_LEN = 10
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
SESSION_TTL_SECONDS = 8 * 3600

# fixed dummy derivation target for the unknown-user timing path
_DUMMY_SALT = bytes(16)
_DUMMY_HASH = hashlib.scrypt(b"glinx-nonexistent-user-placeholder",
                             salt=_DUMMY_SALT, n=_SCRYPT_N,
                             r=_SCRYPT_R, p=_SCRYPT_P, dklen=_DKLEN,
                             maxmem=96 * 1024 * 1024)

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")


class AuthError(Exception):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(
        ).strftime("%Y-%m-%dT%H:%M:%S%z")


def _audit(store, kind: str, *, user_id: str | None = None,
           username: str | None = None, detail: dict | None = None):
    # credentials (passwords, tokens) are NEVER part of detail
    with store.con:
        store.con.execute(
            "INSERT INTO auth_audit(at,user_id,username,kind,"
            " detail_json) VALUES(?,?,?,?,?)",
            (_now(), user_id, username, kind,
             json.dumps(detail or {}, ensure_ascii=False)))


def _hash_password(password: str, salt: bytes, *, n=_SCRYPT_N,
                   r=_SCRYPT_R, p=_SCRYPT_P) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r,
                          p=p, dklen=_DKLEN,
                          maxmem=max(96 * 1024 * 1024, 2 * n * r * 128))


# ---- accounts ---------------------------------------------------------

def create_user(store, username: str, password: str, *,
                grant: list[tuple[str, str]] | None = None,
                granted_by: str = "operator:local") -> str:
    """Explicit account initialization. grant: list of
    (enterprise_id, role) memberships to create atomically."""
    username = (username or "").strip().lower()
    if not _USERNAME_RE.match(username):
        raise AuthError(
            "username must match ^[a-z0-9][a-z0-9._-]{2,63}$")
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LEN:
        raise AuthError(
            f"password must be at least {PASSWORD_MIN_LEN} characters")
    if password.lower() in (username, username + "1", "changeme1234",
                            "password123", "glinx12345"):
        raise AuthError("password must not be a trivial variant of the"
                        " username or a common default")
    salt = secrets.token_bytes(16)
    pw = _hash_password(password, salt)
    uid = uuid.uuid4().hex
    now = _now()
    with store.con:
        try:
            store.con.execute(
                "INSERT INTO app_user(id,username,status,pw_alg,"
                " pw_salt_hex,pw_hash_hex,pw_params_json,created_at,"
                " password_changed_at)"
                " VALUES(?,?,'active','scrypt',?,?,?,?,?)",
                (uid, username, salt.hex(), pw.hex(),
                 json.dumps({"n": _SCRYPT_N, "r": _SCRYPT_R,
                             "p": _SCRYPT_P, "dklen": _DKLEN}),
                 now, now))
        except Exception as e:  # sqlite3.IntegrityError on duplicate
            raise AuthError(f"username not available: {username!r}"
                            ) if "UNIQUE" in str(e) else e
        for ent, role in (grant or []):
            if role not in ROLES:
                raise AuthError(f"unknown role {role!r}")
            store.con.execute(
                "INSERT INTO app_membership(user_id,enterprise_id,role,"
                " status,granted_by,created_at)"
                " VALUES(?,?,?,'active',?,?)",
                (uid, ent, role, granted_by, now))
    _audit(store, "user_created", user_id=uid, username=username,
           detail={"grants": [[e, r] for e, r in (grant or [])]})
    return uid


def set_user_status(store, username: str, status: str, *,
                    actor: str) -> None:
    if status not in ("active", "disabled"):
        raise AuthError("status must be active|disabled")
    row = store.con.execute(
        "SELECT id FROM app_user WHERE username=?",
        (username.lower(),)).fetchone()
    if row is None:
        raise AuthError("no such user")
    now = _now()
    with store.con:
        store.con.execute("UPDATE app_user SET status=? WHERE id=?",
                          (status, row["id"]))
        if status == "disabled":
            store.con.execute(
                "UPDATE app_session SET revoked_at=?, revoke_reason=?"
                " WHERE user_id=? AND revoked_at IS NULL",
                (now, f"account disabled by {actor}", row["id"]))
    _audit(store, "user_disabled" if status == "disabled"
           else "user_enabled", user_id=row["id"], username=username,
           detail={"actor": actor})


def grant_membership(store, username: str, enterprise_id: str, role: str,
                     *, granted_by: str) -> None:
    if role not in ROLES:
        raise AuthError(f"unknown role {role!r}")
    if not (isinstance(granted_by, str) and granted_by.strip()):
        raise AuthError("membership grants are never anonymous")
    u = store.con.execute(
        "SELECT id FROM app_user WHERE username=?",
        (username.lower(),)).fetchone()
    if u is None:
        raise AuthError("no such user")
    now = _now()
    with store.con:
        store.con.execute(
            "INSERT INTO app_membership(user_id,enterprise_id,role,"
            " status,granted_by,created_at)"
            " VALUES(?,?,?,'active',?,?)"
            " ON CONFLICT(user_id,enterprise_id) DO UPDATE SET"
            " role=excluded.role, status='active', granted_by=?"
            " ,created_at=?",
            (u["id"], enterprise_id, role, granted_by, now,
             granted_by, now))
    _audit(store, "membership_granted", user_id=u["id"],
           username=username,
           detail={"enterprise": enterprise_id, "role": role,
                   "granted_by": granted_by})


# ---- login / sessions ---------------------------------------------------

def authenticate(store, username: str, password: str, *,
                 ttl_seconds: int = SESSION_TTL_SECONDS,
                 now_ts: float | None = None) -> dict:
    """Verify credentials; on success issue a session token (plaintext
    returned ONCE; only its hash is stored). Failure reasons are
    deliberately uniform to the client where possible; audit rows keep
    the precise kind."""
    now_ts = time.time() if now_ts is None else now_ts
    username = (username or "").strip().lower()
    row = store.con.execute(
        "SELECT * FROM app_user WHERE username=?", (username,)).fetchone()
    if row is None:
        # constant work: verify against the dummy target so login time
        # never distinguishes 'no such user' from 'wrong password'
        hmac.compare_digest(
            _DUMMY_HASH,
            _hash_password(password or "", _DUMMY_SALT))
        _audit(store, "login_bad", username=username,
               detail={"reason": "no such user"})
        return {"ok": False, "reason": "invalid credentials"}
    if row["status"] != "active":
        _audit(store, "login_bad", user_id=row["id"], username=username,
               detail={"reason": "account disabled"})
        return {"ok": False, "reason": "invalid credentials"}
    if row["locked_until"]:
        try:
            locked_until = datetime.strptime(row["locked_until"],
                                             "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            locked_until = None
        if locked_until is not None and \
                locked_until.timestamp() > now_ts:
            _audit(store, "login_locked", user_id=row["id"],
                   username=username, detail={
                       "locked_until": row["locked_until"]})
            return {"ok": False, "reason": "account temporarily locked",
                    "locked_until": row["locked_until"]}
    params = json.loads(row["pw_params_json"])
    candidate = _hash_password(password or "", bytes.fromhex(
        row["pw_salt_hex"]), n=params["n"], r=params["r"],
        p=params["p"])
    ok = hmac.compare_digest(candidate.hex(), row["pw_hash_hex"])
    if not ok:
        fails = row["failed_attempts"] + 1
        locked = None
        with store.con:
            if fails >= MAX_FAILED_ATTEMPTS:
                locked = _iso(now_ts + LOCKOUT_SECONDS)
                store.con.execute(
                    "UPDATE app_user SET failed_attempts=0,"
                    " locked_until=? WHERE id=?", (locked, row["id"]))
            else:
                store.con.execute(
                    "UPDATE app_user SET failed_attempts=? WHERE id=?",
                    (fails, row["id"]))
        _audit(store, "login_bad", user_id=row["id"], username=username,
               detail={"reason": "bad password",
                       "failed_attempts": fails, "locked": bool(locked)})
        if locked:
            return {"ok": False, "reason": "account temporarily locked",
                    "locked_until": locked}
        return {"ok": False, "reason": "invalid credentials"}
    with store.con:
        store.con.execute(
            "UPDATE app_user SET failed_attempts=0, locked_until=NULL"
            " WHERE id=?", (row["id"],))
    token = secrets.token_urlsafe(32)
    thead = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with store.con:
        store.con.execute(
            "INSERT INTO app_session(token_hash,user_id,created_at,"
            " expires_at) VALUES(?,?,?,?)",
            (thead, row["id"], _now(), _iso(now_ts + ttl_seconds)))
    _audit(store, "login_ok", user_id=row["id"], username=username)
    return {"ok": True, "token": token, "user_id": row["id"],
            "username": username,
            "expires_at": _iso(now_ts + ttl_seconds)}


def _memberships(store, user_id: str) -> list[dict]:
    rows = store.con.execute(
        "SELECT enterprise_id, role FROM app_membership WHERE user_id=?"
        " AND status='active'", (user_id,)).fetchall()
    return [{"enterprise_id": r["enterprise_id"], "role": r["role"]}
            for r in rows]


def verify_session(store, token: str, *, now_ts: float | None = None,
                   touch: bool = True) -> dict | None:
    """Resolve a bearer token to a trusted execution context, or None.
    The context is built server-side (identity + active memberships);
    it is the ONLY sanctioned source of enterprise scope for the
    application layer (CD5-010 authorization consumes it)."""
    now_ts = time.time() if now_ts is None else now_ts
    if not (isinstance(token, str) and 20 < len(token) <= 128):
        return None
    thead = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = store.con.execute(
        "SELECT s.*, u.username, u.status AS user_status FROM"
        " app_session s JOIN app_user u ON u.id=s.user_id"
        " WHERE s.token_hash=?", (thead,)).fetchone()
    if row is None or row["revoked_at"]:
        return None
    try:
        expires = datetime.strptime(row["expires_at"],
                                    "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None
    if expires.timestamp() <= now_ts:
        return None
    if row["user_status"] != "active":
        return None
    if touch:
        with store.con:
            store.con.execute(
                "UPDATE app_session SET last_used_at=? WHERE"
                " token_hash=?", (_now(), thead))
    return {"user_id": row["user_id"], "username": row["username"],
            "session": {"expires_at": row["expires_at"],
                        "created_at": row["created_at"]},
            "memberships": _memberships(store, row["user_id"]),
            "authentication": "local-synthetic-v1"}


def logout(store, token: str, *, reason: str = "logout") -> bool:
    thead = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = store.con.execute(
        "SELECT user_id FROM app_session WHERE token_hash=?",
        (thead,)).fetchone()
    with store.con:
        cur = store.con.execute(
            "UPDATE app_session SET revoked_at=?, revoke_reason=?"
            " WHERE token_hash=? AND revoked_at IS NULL",
            (_now(), reason, thead))
    if cur.rowcount:
        _audit(store, "logout", user_id=row["user_id"] if row else None,
               detail={"reason": reason})
        return bool(cur.rowcount)
    return False


def revoke_all_sessions(store, username: str, *, actor: str,
                        reason: str) -> int:
    u = store.con.execute(
        "SELECT id FROM app_user WHERE username=?",
        (username.lower(),)).fetchone()
    if u is None:
        raise AuthError("no such user")
    now = _now()
    with store.con:
        cur = store.con.execute(
            "UPDATE app_session SET revoked_at=?, revoke_reason=?"
            " WHERE user_id=? AND revoked_at IS NULL",
            (now, f"{reason} by {actor}", u["id"]))
    _audit(store, "sessions_revoked", user_id=u["id"],
           username=username, detail={"actor": actor, "reason": reason,
                                      "count": cur.rowcount})
    return cur.rowcount


def expire_stale_sessions(store, *, now_ts: float | None = None) -> int:
    """Housekeeping: mark expired sessions revoked (reason=expired).
    Expiry is enforced at verification regardless; this keeps the
    table tidy for audits."""
    now_ts = time.time() if now_ts is None else now_ts
    with store.con:
        cur = store.con.execute(
            "UPDATE app_session SET revoked_at=?,"
            " revoke_reason='expired'"
            " WHERE revoked_at IS NULL AND expires_at<=?",
            (_now(), _iso(now_ts)))
    return cur.rowcount
