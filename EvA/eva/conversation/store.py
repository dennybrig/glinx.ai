"""Conversation state store (EVA-010).

SQLite, partitioned by (enterprise, user). Session memory is separate
from enterprise knowledge: nothing here is ever cited as a verified
business fact. Text is scrubbed of credential-shaped strings before
storage; retention is bounded.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, enterprise TEXT NOT NULL, user TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT);
CREATE TABLE IF NOT EXISTS turns(
  session_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL,
  text_scrubbed TEXT, intent TEXT, answer_status TEXT,
  referenced_json TEXT, created_at TEXT NOT NULL,
  PRIMARY KEY(session_id, seq));
CREATE INDEX IF NOT EXISTS ix_sess_owner
  ON sessions(enterprise, user, updated_at);
"""

RETENTION_TURNS = 200

import re
_SCRUB = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
                r"-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED:key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:access_key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
                r"\.?[A-Za-z0-9_-]*\b"), "[REDACTED:jwt]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_ -]?key|token)"
                r"\b(\s*[:=]\s*)(\S+)"), r"\1\2[REDACTED]"),
]


def scrub(text: str) -> str:
    for pat, rep in _SCRUB:
        text = pat.sub(rep, text)
    return text[:2000]


class SessionStore:
    def __init__(self, path):
        self.path = str(path)
        self.con = sqlite3.connect(self.path)
        self.con.executescript(_SCHEMA)
        self.con.commit()

    # ------------------------------------------------------------------
    def create(self, enterprise: str, user: str) -> str:
        sid = uuid.uuid4().hex
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?)",
            (sid, enterprise, user, now, now, None))
        self.con.commit()
        return sid

    def owned(self, sid: str, enterprise: str, user: str) -> bool:
        return self.con.execute(
            "SELECT 1 FROM sessions WHERE id=? AND enterprise=? AND user=?",
            (sid, enterprise, user)).fetchone() is not None

    def append_turn(self, sid: str, enterprise: str, user: str,
                    role: str, text: str, intent=None,
                    answer_status=None, referenced: dict | None = None):
        if not self.owned(sid, enterprise, user):
            raise PermissionError("session not owned by this scope")
        seq = (self.con.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM turns WHERE session_id=?",
            (sid,)).fetchone()[0])
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "INSERT INTO turns VALUES(?,?,?,?,?,?,?,?)",
            (sid, seq, role, scrub(text or ""), intent, answer_status,
             json.dumps(referenced or {}, ensure_ascii=False), now))
        self.con.execute(
            "UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        self._enforce_retention(sid)
        self.con.commit()

    def context(self, sid: str, enterprise: str,
                user: str) -> dict | None:
        """Reconstruction of ModelRequest.context for follow-ups.
        Returns None (and no oracle) if session foreign."""
        if not self.owned(sid, enterprise, user):
            return None
        rows = self.con.execute(
            "SELECT role, text_scrubbed, intent, referenced_json "
            "FROM turns WHERE session_id=? ORDER BY seq DESC LIMIT 20",
            (sid,)).fetchall()
        referenced: dict = {}
        last_question = last_intent = None
        for role, text, intent, refj in rows:   # newest first
            try:
                ref = json.loads(refj or "{}")
            except json.JSONDecodeError:
                ref = {}
            for k in ("customer_id", "supplier_id", "part_no"):
                if k not in referenced and ref.get(k):
                    referenced[k] = ref[k]
            if role == "user" and last_question is None:
                last_question, last_intent = text, intent
        # single-order tracking: only adopt an order for anaphora when the
        # last discussed intent was about that one order
        single_order = None
        if last_intent == "order_total":
            for _, _, _, refj in rows:
                ref = json.loads(refj or "{}")
                if ref.get("sales_order_no"):
                    single_order = ref["sales_order_no"]
                    break
            referenced["sales_order_no_single"] = single_order
        return {"referenced": referenced,
                "last_question": last_question,
                "last_intent": last_intent, "summary": None}

    def list_sessions(self, enterprise: str, user: str, limit=20):
        rows = self.con.execute(
            "SELECT id, created_at, updated_at FROM sessions "
            "WHERE enterprise=? AND user=? "
            "ORDER BY updated_at DESC LIMIT ?",
            (enterprise, user, limit)).fetchall()
        return [{"id": r[0], "created_at": r[1], "updated_at": r[2]}
                for r in rows]

    def transcript(self, sid: str, enterprise: str, user: str):
        if not self.owned(sid, enterprise, user):
            return []
        rows = self.con.execute(
            "SELECT seq, role, text_scrubbed, intent, answer_status, "
            "created_at FROM turns WHERE session_id=? ORDER BY seq",
            (sid,)).fetchall()
        return [dict(zip(("seq", "role", "text", "intent",
                          "answer_status", "created_at"), r))
                for r in rows]

    def _enforce_retention(self, sid: str):
        n = self.con.execute(
            "SELECT COUNT(*) FROM turns WHERE session_id=?",
            (sid,)).fetchone()[0]
        excess = n - RETENTION_TURNS
        if excess > 0:
            # seq is never reused (gaps after prunes), so delete the
            # OLDEST `excess` rows by seq, not by a seq threshold.
            self.con.execute(
                "DELETE FROM turns WHERE session_id=? AND seq IN "
                "(SELECT seq FROM turns WHERE session_id=? "
                "ORDER BY seq LIMIT ?)", (sid, sid, excess))

    def close(self):
        con, self._con_closed = getattr(self, "con", None), True
        if con is not None:
            try:
                con.close()
            except Exception:      # already closed elsewhere: idempotent
                pass

    def __del__(self):
        # deterministically release the sqlite handle when the store is
        # collected (guards against ResourceWarning leaks in embedded use)
        try:
            self.close()
        except Exception:
            pass
