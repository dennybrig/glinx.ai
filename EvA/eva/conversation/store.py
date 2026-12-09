"""Conversation state store (EVA-010) + persistent conversational
memory (CD3-002).

SQLite, partitioned by (enterprise, user). Session memory is separate
from enterprise knowledge: nothing here is ever cited as a verified
business fact. Text is scrubbed of credential-shaped strings before
storage; retention is bounded.

CD3-002 layers, all scope-enforced (enterprise + user):

  turns         verbatim-ish transcript (secret-scrubbed, capped)
  memory_items  typed, salience-scored working set: entities discussed,
                active analytical objective, filters and metrics applied
  summary       structured session digest (turns/intents/entity counts)

Salience is deterministic: score = mentions * 0.5 ** (age_turns /
HALF_LIFE), age measured in TURN units (not wall-clock), so
restorations and tests are reproducible. When the top two candidates
of a kind are within TIE_RATIO of each other, the kind is reported
AMBIGUOUS and interpretation must clarify rather than silently resolve
a pronoun.

Staleness: each session remembers the fabric knowledge generation it
last saw; if the fabric advanced, ingest() reports fabric_changed and
the answer discloses it. Memory items are hints for ENTITY SELECTION
only, so a stale item can mis-route a follow-up but can never inject a
stale FACT into an answer — facts always come from the tool contract.

Schema v2 is additive over v1 (new tables + sessions.generation via
guarded ALTER); old session files keep working.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, enterprise TEXT NOT NULL, user TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT,
  generation INTEGER);
CREATE TABLE IF NOT EXISTS turns(
  session_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL,
  text_scrubbed TEXT, intent TEXT, answer_status TEXT,
  referenced_json TEXT, created_at TEXT NOT NULL,
  PRIMARY KEY(session_id, seq));
CREATE INDEX IF NOT EXISTS ix_sess_owner
  ON sessions(enterprise, user, updated_at);
CREATE TABLE IF NOT EXISTS memory_items(
  session_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  mentions INTEGER NOT NULL DEFAULT 1,
  first_seq INTEGER NOT NULL, last_seq INTEGER NOT NULL,
  PRIMARY KEY(session_id, kind, key));
CREATE INDEX IF NOT EXISTS ix_mem_scope
  ON memory_items(session_id, kind);
"""

RETENTION_TURNS = 200

# salience tuning (documented, deterministic):
SALIENCE_HALF_LIFE_TURNS = 6
TIE_RATIO = 0.75          # 2nd score >= 0.75 * top  => ambiguous
MAX_WORKING_ITEMS = 12
MAX_RENDERED_CHARS = 1200

ENTITY_ARG_KINDS = {
    "customer_id": "entity:customer",
    "supplier_id": "entity:supplier",
    "part_no": "entity:part",
    "sales_order_no": "entity:order",
}
# CD5-003: kinds a renderer may harvest from THIS turn's fabric results
# (product identifiers carried by documents that were actually
# returned). Deliberately narrow: adding customers/suppliers from
# document prose could silently change salience for later questions.
_DISCOVERABLE_KINDS = frozenset({"entity:part"})
KIND_LABELS = {
    "entity:customer": "customer", "entity:supplier": "supplier",
    "entity:part": "product", "entity:order": "sales order",
}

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
        self._migrate_v1()
        self.con.commit()

    def _migrate_v1(self):
        """Additive v1 -> v2: sessions.generation column (older v1
        files carry 6-column sessions rows)."""
        cols = [r[1] for r in self.con.execute(
            "PRAGMA table_info(sessions)")]
        if "generation" not in cols:
            self.con.execute(
                "ALTER TABLE sessions ADD COLUMN generation INTEGER")

    # ------------------------------------------------------------------
    def create(self, enterprise: str, user: str) -> str:
        sid = uuid.uuid4().hex
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "INSERT INTO sessions(id,enterprise,user,created_at,"
            "updated_at,summary,generation) VALUES(?,?,?,?,?,?,?)",
            (sid, enterprise, user, now, now, None, None))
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
        self._update_summary(sid)
        self.con.commit()

    # -- working set (CD3-002) ------------------------------------------
    def ingest(self, sid: str, enterprise: str, user: str, *,
               intent: str | None = None,
               args: dict | None = None,
               generation: int | None = None,
               discovered: list[dict] | None = None) -> dict:
        """Update the typed working set from a processed question/plan.

        Only STRUCTURED, already-validated plan arguments are stored —
        never free text, never model prose. Returns
        {"fabric_changed": bool}: True when the knowledge generation
        moved since this session last saw the fabric.

        CD5-003: `discovered` accepts typed {kind,key} items that a
        renderer harvested from FABRIC RESULTS of this very turn (e.g.
        product identifiers carried by documents the search actually
        returned) — still never free text. Only allowlisted kinds are
        stored; these remain entity-selection hints, never evidence."""
        if not self.owned(sid, enterprise, user):
            raise PermissionError("session not owned by this scope")
        args = args or {}
        cur = self.con.execute(
            "SELECT COALESCE(MAX(seq),0) FROM turns WHERE session_id=?",
            (sid,)).fetchone()[0]

        def up(kind: str, key):
            if key is None:
                return
            self.con.execute(
                "INSERT INTO memory_items(session_id,kind,key,mentions,"
                "first_seq,last_seq) VALUES(?,?,?,1,?,?) "
                "ON CONFLICT(session_id,kind,key) DO UPDATE SET "
                "mentions=mentions+1, last_seq=excluded.last_seq",
                (sid, kind, str(key), cur, cur))

        for arg, kind in ENTITY_ARG_KINDS.items():
            up(kind, args.get(arg))
        for d in (discovered or []):
            if (isinstance(d, dict) and d.get("kind") in
                    _DISCOVERABLE_KINDS and d.get("key")):
                up(d["kind"], str(d["key"])[:200])
        if intent:
            up("objective", intent)
        for f in ("date_from", "date_to", "period"):
            if args.get(f) is not None:
                up("filter", f"{f}={args[f]}")
        if args.get("metric") is not None:
            up("metric", str(args["metric"]))
        fabric_changed = False
        if generation is not None:
            row = self.con.execute(
                "SELECT generation FROM sessions WHERE id=?",
                (sid,)).fetchone()
            if row and row[0] is not None and row[0] != generation:
                fabric_changed = True
            self.con.execute(
                "UPDATE sessions SET generation=? WHERE id=?",
                (generation, sid))
        self._update_summary(sid)
        self.con.commit()
        return {"fabric_changed": fabric_changed}

    def _update_summary(self, sid: str):
        """Structured digest (counts, not prose)."""
        turns = self.con.execute(
            "SELECT COUNT(*) FROM turns WHERE session_id=?",
            (sid,)).fetchone()[0]
        items = self.con.execute(
            "SELECT kind, COUNT(*) FROM memory_items WHERE session_id=?"
            " GROUP BY kind", (sid,)).fetchall()
        summary = {"turns": turns,
                   "digest": {k: n for k, n in items}}
        self.con.execute(
            "UPDATE sessions SET summary=? WHERE id=?",
            (json.dumps(summary, sort_keys=True), sid))

    def working_set(self, sid: str) -> dict:
        """Salience-ranked items (caller must have checked scope)."""
        cur = self.con.execute(
            "SELECT COALESCE(MAX(seq),0) FROM turns WHERE session_id=?",
            (sid,)).fetchone()[0]
        rows = self.con.execute(
            "SELECT kind, key, mentions, last_seq FROM memory_items "
            "WHERE session_id=?", (sid,)).fetchall()
        items = []
        for kind, key, mentions, last_seq in rows:
            age = max(0, cur - last_seq)
            score = mentions * (0.5 ** (age / SALIENCE_HALF_LIFE_TURNS))
            items.append({"kind": kind, "key": key,
                          "mentions": mentions, "age_turns": age,
                          "score": round(score, 6)})
        items.sort(key=lambda it: (-it["score"], it["kind"], it["key"]))
        entities = [it for it in items
                    if it["kind"].startswith("entity:")]
        # ambiguity: same kind, second candidate close enough that a
        # pronoun MUST NOT be resolved silently
        ambiguous: dict[str, list[str]] = {}
        by_kind: dict[str, list[dict]] = {}
        for it in entities:
            by_kind.setdefault(it["kind"], []).append(it)
        for kind, lst in by_kind.items():
            if (len(lst) > 1
                    and lst[1]["score"] >= TIE_RATIO * lst[0]["score"]):
                ambiguous[kind] = [x["key"] for x in lst
                                   if x["score"]
                                   >= TIE_RATIO * lst[0]["score"]]
        objectives = [it for it in items if it["kind"] == "objective"]
        return {
            "entities": entities[:MAX_WORKING_ITEMS],
            "filters": [it["key"] for it in items
                        if it["kind"] == "filter"][:10],
            "metrics": [it["key"] for it in items
                        if it["kind"] == "metric"][:5],
            "objective": objectives[0]["key"] if objectives else None,
            "ambiguous": ambiguous,
        }

    # ------------------------------------------------------------------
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
        ws = self.working_set(sid)
        sess = self.con.execute(
            "SELECT summary, generation FROM sessions WHERE id=?",
            (sid,)).fetchone()
        return {"referenced": referenced,
                "last_question": last_question,
                "last_intent": last_intent,
                "summary": sess[0] if sess else None,
                "working_set": ws,
                "ambiguous": ws["ambiguous"],
                "generation": sess[1] if sess else None,
                "rendered": self._render(ws)}

    @staticmethod
    def _render(ws: dict) -> str:
        """Budgeted, deterministic text rendering of the working set
        (for provider prompts). The memory is labeled NON-AUTHORITATIVE
        so no consumer can mistake it for enterprise facts."""
        parts = ["[conversation memory - NON-AUTHORITATIVE, used only "
                 "to resolve follow-up references; all facts are read "
                 "from the knowledge fabric]"]
        if ws.get("objective"):
            parts.append(f"objective: {ws['objective']}")
        for it in ws.get("entities", []):
            parts.append(f"{KIND_LABELS.get(it['kind'], it['kind'])}: "
                         f"{it['key']} (mentions={it['mentions']})")
        if ws.get("filters"):
            parts.append("filters: " + ", ".join(ws["filters"]))
        if ws.get("metrics"):
            parts.append("metrics: " + ", ".join(ws["metrics"]))
        if ws.get("ambiguous"):
            parts.append("AMBIGUOUS (must clarify): " + "; ".join(
                f"{KIND_LABELS.get(k, k)}={','.join(v)}"
                for k, v in ws["ambiguous"].items()))
        return "\n".join(parts)[:MAX_RENDERED_CHARS]

    def clear_working_set(self, sid: str) -> None:
        """CD5-005: explicit topic change drops the typed working set
        (entity-selection hints only; turns/audit history are kept)."""
        self.con.execute(
            "DELETE FROM memory_items WHERE session_id=?", (sid,))
        self._update_summary(sid)
        self.con.commit()

    def forget(self, sid: str, enterprise: str, user: str) -> bool:
        """Explicit context invalidation for one scope-owned session."""
        if not self.owned(sid, enterprise, user):
            return False
        self.con.execute(
            "DELETE FROM memory_items WHERE session_id=?", (sid,))
        self.con.execute("DELETE FROM turns WHERE session_id=?", (sid,))
        self.con.execute("DELETE FROM sessions WHERE id=?", (sid,))
        self.con.commit()
        return True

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
            # the working set is bounded separately (MAX_WORKING_ITEMS);
            # items for entities never mentioned again decay by salience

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
