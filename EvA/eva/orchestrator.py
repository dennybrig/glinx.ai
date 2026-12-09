"""EvA orchestrator: question -> screened -> interpreted -> planned ->
executed -> answered -> evidence-verified, in one deterministic flow.
"""
from __future__ import annotations

import time

from .errors import EvaError, PlanValidationError, SecurityRefusal
from .knowledge.answer import build_answer, verify_answer_evidence
from .model.base import ModelRequest, validate_response
from .planner.plan import build_plan
from .security.context import Auditor, TrustedContext, sha16, \
    screen_question
from .tools.executor import Executor

ABSTAIN_TEXT = ("I do not have sufficient verified information to answer "
                "that question.")


class EvaOrchestrator:
    def __init__(self, provider, adapter, ctx: TrustedContext,
                 store=None, auditor: Auditor | None = None):
        self.provider = provider
        self.adapter = adapter
        self.ctx = ctx
        self.store = store
        self.auditor = auditor

    # ------------------------------------------------------------------
    def ask(self, question: str, session_id: str | None = None,
            new_session: bool = False) -> dict:
        t0 = time.monotonic()
        qd = sha16(question)
        provider_info = {"name": getattr(self.provider, "name", "?"),
                         "model": None, "deterministic":
                         getattr(self.provider, "name", "")
                         == "deterministic-mock"}

        # 0) session scope (enterprise+user partition enforced)
        sid = session_id
        if self.store is not None:
            if new_session or sid is None:
                sid = self.store.create(self.ctx.enterprise, self.ctx.user)
            elif not self.store.owned(sid, self.ctx.enterprise,
                                      self.ctx.user):
                # no oracle: treat foreign session as a fresh one
                sid = self.store.create(self.ctx.enterprise, self.ctx.user)
        context = (self.store.context(sid, self.ctx.enterprise,
                                      self.ctx.user)
                   if self.store and sid else None) or {}

        # 1) security screening BEFORE interpretation
        scr = screen_question(question)
        if scr.refused:
            self._audit("refused", qd, rule=scr.rule, session=sid)
            ans = self._terminal("refused", scr.reason, provider_info,
                                 sid, qd)
            return ans

        # 1a) CD5-005: explicit topic change clears the typed working
        # set so historical salience cannot leak into the new topic.
        from .interpretation.slots import TOPIC_SWITCH
        from .interpretation.rules import norm as _nq
        if (self.store is not None and sid is not None
                and TOPIC_SWITCH.search(_nq(question or ""))):
            self.store.clear_working_set(sid)
            context = {}

        # 2) interpretation (model provider) + validation gate
        req = ModelRequest(request_id=qd, question=question,
                           context=context)
        try:
            mres = self.provider.interpret(req)
            provider_info["model"] = mres.model
            validate_response(mres)
        except ValueError as e:
            self._audit("model_output_rejected", qd, session=sid)
            ans = self._terminal("abstain",
                                 ABSTAIN_TEXT + f" (model output failed "
                                 f"validation: {e})", provider_info, sid,
                                 qd)
            return ans
        except EvaError as e:
            ans = self._terminal("error", f"provider error: {e}",
                                 provider_info, sid, qd)
            return ans

        if mres.clarify:
            self._audit("clarify", qd, session=sid)
            ans = self._terminal("clarify",
                                 mres.clarify or ABSTAIN_TEXT,
                                 provider_info, sid, qd)
            self._record_turns(sid, question, ans)
            return ans
        if mres.unsupported:
            self._audit("unsupported", qd, session=sid)
            ans = self._terminal("unsupported",
                                 "This question requires capabilities "
                                 f"beyond EvA v0.1.0. {mres.unsupported}",
                                 provider_info, sid, qd)
            self._record_turns(sid, question, ans)
            return ans

        # 3) plan + 4) execute
        try:
            plan = build_plan(mres.intent, mres.args)
        except PlanValidationError as e:
            ans = self._terminal("error", f"plan rejected: {e}",
                                 provider_info, sid, qd)
            return ans
        executor = Executor(self.adapter)
        execres = executor.execute(plan)

        # 5) freshness snapshot for provenance envelope
        try:
            fresh = self.adapter.freshness()
        except EvaError:
            fresh = {"data": {}, "limitations":
                     ["freshness unavailable"]}

        locale = "en"
        from .interpretation.rules import _ES_MARKERS, norm as _norm
        if _ES_MARKERS.search(_norm(question)):
            locale = "es"
        ans = build_answer(mres.intent, mres.args, execres, fresh,
                           provider_info, usage=mres.usage,
                           session_id=sid, question_digest=qd,
                           locale=locale)
        # 6) evidence verification (existence re-check)
        verify_answer_evidence(ans, self.adapter)
        ans["limitations"].extend(mres.limitations)
        # CD3-002: update the typed working set from VALIDATED plan args
        # only (never free text), and disclose if the fabric advanced
        # since this session's last turn (memory is entity-selection
        # hint only; facts were just re-read from the fabric).
        if self.store is not None and sid is not None:
            gen = (fresh.get("provenance") or {}).get("generation")
            try:
                ing = self.store.ingest(
                    sid, self.ctx.enterprise, self.ctx.user,
                    intent=ans.get("intent"),
                    args=ans.get("intent_args") or {},
                    generation=gen,
                    discovered=ans.get("discovered_entities"))
                if ing["fabric_changed"]:
                    ans["limitations"].append(
                        "the knowledge fabric advanced (new generation) "
                        "since this conversation's previous turn; "
                        "entities recalled from memory were re-read "
                        "against the current fabric")
            except PermissionError:
                pass
        self._audit("answered", qd, status=ans["answer_status"],
                    intent=mres.intent, tool_calls=execres.tool_calls,
                    session=sid)
        self._record_turns(sid, question, ans)
        ans["audit"]["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return ans

    # ------------------------------------------------------------------
    def _terminal(self, status: str, text: str, provider_info, sid,
                  qd) -> dict:
        return {"answer_status": status, "direct_answer": text,
                "facts": [], "entities": [], "calculations": [],
                "evidence_refs": [], "snapshot": None, "generation": None,
                "freshness": None, "coverage_notes": [], "conflicts": [],
                "missing": [],
                "limitations": ["terminal answer: no tool calls executed"],
                "provider": provider_info, "usage": None,
                "session_id": sid,
                "audit": {"question_digest": qd, "tool_calls": 0,
                          "duration_ms": 0},
                "intent": None, "intent_args": {}}

    def _record_turns(self, sid, question: str, ans: dict):
        if self.store is None or sid is None:
            return
        ref = {"customer_id": None, "supplier_id": None, "part_no": None,
               "sales_order_no": None}
        for k in ref:
            v = (ans.get("intent_args") or {}).get(k)
            if v:
                ref[k] = v
        self.store.append_turn(sid, self.ctx.enterprise, self.ctx.user,
                               "user", question, ans.get("intent"),
                               ans.get("answer_status"), ref)
        self.store.append_turn(
            sid, self.ctx.enterprise, self.ctx.user, "assistant",
            (ans.get("direct_answer") or "")[:500], ans.get("intent"),
            ans.get("answer_status"), ref)

    def _audit(self, event: str, qd: str, **fields):
        if self.auditor:
            self.auditor.log(event, self.ctx, **fields)
