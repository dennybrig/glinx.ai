"""GLINX authorization architecture (CD5-010) — deny by default.

Built on the CD5-009 trusted execution context: an authenticated
session resolves to (user, active enterprise memberships, roles).
EVERY authorization decision is derived from that SERVER-SIDE state.
An enterprise identifier supplied by a user, URL parameter, model
output or request body is NEVER proof of authorization — it is at most
a request that must match a stored membership.

Versioned model (POLICY_VERSION changes whenever the role/permission
matrix changes; recorded in decision audits so a later reviewer can
tell WHICH policy authorized an action):

  roles: enterprise_admin > data_steward / business_analyst >
         read_only_viewer; auditor is orthogonal (audit + lineage
         reading, no mutation).

  permissions are stable operation ids (see PERMISSIONS); unknown
  permission => DENY (deny by default, tested).

Honesty boundary: this is APPLICATION-level authorization for the
local synthetic gateway. It does NOT create an OS-enforced isolation
boundary, and the lower-level engine APIs (SOPHiE/EvA CLIs and Python
surfaces) still accept synthetic trusted contexts directly — the
direct-access risk against a hostile LOCAL process remains and is
documented in the CD-005 report. Corporate deployment remains NO-GO.
"""
from __future__ import annotations

POLICY_VERSION = "glinx-authz-v2"

ROLES = ("enterprise_admin", "data_steward", "business_analyst",
         "read_only_viewer", "auditor")

PERMISSIONS = {
    # reading the fabric / asking questions
    "question.ask":            "ask EvA business questions",
    "overview.view":           "enterprise overview / capability status",
    "metrics.view":            "governed metric and financial results",
    "evidence.view":           "evidence and data-quality findings",
    "document.view":           "document/passage retrieval",
    "lineage.view":            "dependency lineage and staleness",
    "status.view":             "operational status reports",
    "audit.view":              "audit events",
    "session.view":            "own sessions and analytical artifacts",
    # governance mutations (kept OFF the UI until CD5-014 governs them)
    "candidate.decide":        "confirm/reject candidate relationships",
    "conflict.decide":         "select conflict policies / decisions",
    "org_memory.approve":      "approve/reject organizational memory",
    # data-quality governance (v2)
    "dq.resolve":              "resolve/accept DQ findings",
    # administration
    "source.register":         "register/retire sources",
    "sync.admin":              "deliver/apply synchronizations",
    "user.admin":              "create users / grant memberships",
}

_MATRIX: dict[str, set[str]] = {
    "read_only_viewer": {
        "question.ask", "overview.view", "metrics.view",
        "evidence.view", "document.view", "status.view",
        "session.view"},
    "business_analyst": {
        "question.ask", "overview.view", "metrics.view",
        "evidence.view", "document.view", "lineage.view",
        "status.view", "session.view"},
    "auditor": {
        "overview.view", "evidence.view", "document.view",
        "lineage.view", "status.view", "audit.view", "session.view"},
    "data_steward": {
        "question.ask", "overview.view", "metrics.view",
        "evidence.view", "document.view", "lineage.view",
        "status.view", "audit.view", "session.view",
        "candidate.decide", "conflict.decide", "org_memory.approve",
        "dq.resolve", "source.register"},
    "enterprise_admin": set(PERMISSIONS),
}


class AuthzError(Exception):
    pass


def _emit_deny(store, ctx, enterprise_id: str, permission: str,
               reason: str):
    try:
        from ..ops import emit
        emit(store, "authz", "deny",
             enterprise_id=enterprise_id or "?",
             detail={"policy": POLICY_VERSION,
                     "user_id": (ctx or {}).get("user_id"),
                     "username": (ctx or {}).get("username"),
                     "permission": permission, "reason": reason})
    except Exception:
        pass  # audit must never mask the deny itself


def roles_for(store, ctx: dict, enterprise_id: str) -> list[str]:
    """Active roles for this session IN ONE ENTERPRISE (server-side
    membership is the only accepted source)."""
    if not ctx:
        return []
    if not store.con.execute(
            "SELECT 1 FROM app_membership WHERE user_id=?"
            " AND enterprise_id=? AND status='active'",
            (ctx["user_id"], enterprise_id)).fetchone():
        return []
    return [ctxm["role"] for ctxm in ctx.get("memberships", [])
            if ctxm["enterprise_id"] == enterprise_id]


def allowed(store, ctx: dict | None, enterprise_id: str,
            permission: str) -> tuple[bool, str]:
    """The one decision function. Deny by default; every deny carries
    a machine-readable reason and is audit-emitted."""
    if permission not in PERMISSIONS:
        _emit_deny(store, ctx, enterprise_id, permission,
                   "unknown permission")
        return False, "unknown permission"
    if not ctx or not isinstance(ctx, dict) or "user_id" not in ctx:
        _emit_deny(store, ctx, enterprise_id, permission,
                   "no authenticated context")
        return False, "no authenticated context"
    roles = roles_for(store, ctx, enterprise_id)
    if not roles:
        _emit_deny(store, ctx, enterprise_id, permission,
                   "not a member of this enterprise")
        return False, "not a member of this enterprise"
    for role in roles:
        if permission in _MATRIX.get(role, set()):
            return True, ""
    _emit_deny(store, ctx, enterprise_id, permission,
               f"roles {roles} do not grant {permission}")
    return False, "role does not grant permission"


def require(store, ctx: dict | None, enterprise_id: str,
            permission: str) -> None:
    ok, why = allowed(store, ctx, enterprise_id, permission)
    if not ok:
        raise AuthzError(f"authorization denied: {why}")


def resolve_enterprise(store, ctx: dict | None,
                       requested: str | None) -> str:
    """Derive the working enterprise from the authenticated context.
    A requested id is only a PREFERENCE: it must equal a stored active
    membership, otherwise DENY. No membership -> deny. Ambiguity
    (multiple memberships, no preference) -> error demanding an
    explicit, member-validated choice."""
    if not ctx or "user_id" not in ctx:
        raise AuthzError("authorization denied: no authenticated"
                         " context")
    ents = sorted({m["enterprise_id"]
                   for m in ctx.get("memberships", [])})
    if requested:
        if requested not in ents:
            _emit_deny(store, ctx, requested, "*",
                       "requested enterprise not in memberships")
            raise AuthzError(
                "authorization denied: not a member of the requested"
                " enterprise")
        return requested
    if len(ents) == 1:
        return ents[0]
    raise AuthzError(
        "enterprise scope ambiguous: supply an enterprise you are a"
        " member of" if ents else
        "authorization denied: no enterprise membership")


def owned_session(ctx: dict, session_owner_user_id: str) -> bool:
    """Sessions and analytical memory are user-owned: another user's
    session id is never accessible, even inside the same enterprise."""
    return bool(ctx) and ctx.get("user_id") == session_owner_user_id
