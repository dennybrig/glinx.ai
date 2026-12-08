"""EvA command-line interface (EVA-012).

Exit codes (documented): 0 ok/no_data/abstain/clarify/unsupported,
1 error, 2 auth, 3 usage, 4 partial, 5 security refusal, 6 interrupted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .errors import (EvaError, SecurityRefusal, UsageError, EXIT_OK,
                     EXIT_ERROR, EXIT_USAGE, EXIT_PARTIAL, EXIT_SECURITY,
                     EXIT_INTERRUPTED)
from .model.mock import DeterministicMockProvider
from .model.qwen_local import QwenLocalProvider
from .orchestrator import EvaOrchestrator
from .security.context import Auditor, TrustedContext
from .tools.sophie_adapter import SophieAdapter, SophieConfig

# Canonical GLINX layout: engine siblings in one repo. Resolve relative
# to this file so the canonical clone works on any machine; EVA_SOPHIE_ROOT
# or --sophie-root override.
DEFAULT_SOPHIE_ROOT = Path(__file__).resolve().parents[2] / "SOPHiE"

_STATUS_EXIT = {"answered": EXIT_OK, "no_data": EXIT_OK,
                "abstain": EXIT_OK, "clarify": EXIT_OK,
                "unsupported": EXIT_OK, "partial": EXIT_PARTIAL,
                "refused": EXIT_SECURITY, "error": EXIT_ERROR}


def _build_adapter(args, ctx) -> SophieAdapter:
    root = Path(args.sophie_root or
                os.environ.get("EVA_SOPHIE_ROOT", DEFAULT_SOPHIE_ROOT))
    db = args.db or os.environ.get("EVA_SOPHIE_DB")
    if not db:
        raise UsageError("--db (or EVA_SOPHIE_DB) required: SOPHiE "
                         "knowledge fabric path")
    return SophieAdapter(SophieConfig(sophie_root=root, db=Path(db),
                                      enterprise=ctx.enterprise))


def _provider(name: str):
    if name == "qwen-local":
        return QwenLocalProvider()
    return DeterministicMockProvider()


def _orchestrator(args) -> EvaOrchestrator:
    ctx = TrustedContext.from_env(enterprise_override=args.enterprise,
                                  user_override=args.user)
    adapter = _build_adapter(args, ctx)
    store = None
    if not getattr(args, "no_session", False):
        from .conversation.store import SessionStore
        spath = Path(args.session_db or
                     os.environ.get("EVA_SESSION_DB",
                                    "data/sessions.db"))
        spath.parent.mkdir(parents=True, exist_ok=True)
        store = SessionStore(spath)
    audit_path = Path(os.environ.get("EVA_AUDIT_PATH", "data/audit.jsonl"))
    return EvaOrchestrator(_provider(args.provider), adapter, ctx,
                           store=store, auditor=Auditor(audit_path))


# ----------------------------------------------------------------------
def cmd_validate(args, ctx, out) -> int:
    adapter = _build_adapter(args, ctx)
    env = adapter.capabilities()
    checks = {
        "sophie_reachable": True,
        "arbitrary_sql": env["data"].get("arbitrary_sql"),
        "operations": len(env["data"].get("operations") or []),
        "provider": _provider(args.provider).name,
        "mode": "synthetic",
        "corporate": "FAIL-CLOSED (disabled until isolation verified)",
    }
    out({"ok": True, "command": "validate", "version": __version__,
         "checks": checks},
        "SOPHiE reachable; "
        f"{checks['operations']} ops; provider={checks['provider']}; "
        "arbitrary_sql=" + str(checks["arbitrary_sql"]))
    return EXIT_OK


def cmd_capabilities(args, ctx, out) -> int:
    adapter = _build_adapter(args, ctx)
    env = adapter.capabilities()
    from .model.base import available_intents
    data = {"sophie_operations": env["data"].get("operations"),
            "intents": sorted(available_intents().keys()),
            "provider": _provider(args.provider).name,
            "deterministic_provider_default": True,
            "limitations": env.get("limitations", [])}
    out(data, f"intents: {len(data['intents'])}; "
              f"ops: {len(data['sophie_operations'] or [])}")
    return EXIT_OK


def cmd_ask(args, ctx, out) -> int:
    orch = _orchestrator(args)
    ans = orch.ask(args.question, session_id=args.session,
                   new_session=args.new_session)
    status = ans["answer_status"]
    out(ans, _render_human(ans))
    return _STATUS_EXIT.get(status, EXIT_ERROR)


def cmd_status(args, ctx, out) -> int:
    adapter = _build_adapter(args, ctx)
    fresh = adapter.freshness()
    cov = adapter.coverage()
    rows = cov["data"].get("rows") or []
    by = {}
    for r in rows:
        by[f"{r.get('stage')}/{r.get('status')}"] = by.get(
            f"{r.get('stage')}/{r.get('status')}", 0) + 1
    data = {"enterprise": ctx.enterprise, "mode": ctx.mode,
            "provider": _provider(args.provider).name,
            "snapshot": (fresh["data"] or {}).get("snapshot"),
            "generation": (fresh["data"] or {}).get("generation"),
            "coverage_rows": by,
            "freshness_limitations": fresh.get("limitations", [])}
    out(data, f"enterprise={ctx.enterprise} provider={data['provider']} "
              f"snapshot={json.dumps(data['snapshot'])[:120]}")
    return EXIT_OK


def cmd_sessions(args, ctx, out) -> int:
    from .conversation.store import SessionStore
    spath = Path(args.session_db or os.environ.get("EVA_SESSION_DB",
                                                   "data/sessions.db"))
    if not spath.exists():
        out({"sessions": []}, "no sessions yet")
        return EXIT_OK
    store = SessionStore(spath)
    try:
        if args.transcript:
            tr = store.transcript(args.transcript, ctx.enterprise,
                                  ctx.user)
            out({"session_id": args.transcript, "turns": tr},
                f"{len(tr)} turns")
        else:
            ss = store.list_sessions(ctx.enterprise, ctx.user)
            out({"sessions": ss}, f"{len(ss)} sessions")
    finally:
        store.close()
    return EXIT_OK


def cmd_evaluate(args, ctx, out) -> int:
    from .evaluation.runner import run_evaluation
    orch = _orchestrator(args)
    res = run_evaluation(orch, questions_path=args.question_set,
                         out_path=args.out)
    out(res, f"correct {res['answered_correct']}/{res['total']} | "
             f"abstain ok {res['abstention_ok']}/{res['abstention_expected']}"
             f" | unauthorized disclosures: "
             f"{res['unauthorized_disclosures']}")
    return EXIT_OK if res["unauthorized_disclosures"] == 0 else EXIT_ERROR


def cmd_evaluate_v2(args, ctx, out) -> int:
    """CD4-002 multi-track evaluation with failure taxonomy. Track
    numbers are reported per track; no aggregate is presented as
    natural-language-understanding capability."""
    from .evaluation.framework import format_summary, run_framework
    orch = _orchestrator(args)
    tracks = args.track.split(",") if args.track else None
    summary = run_framework(orch, manifest_path=args.manifest,
                            tracks=tracks, out_path=args.out)
    bad = sum(t["unauthorized_disclosures"]
              for t in summary["tracks"].values())
    out(summary, format_summary(summary))
    return EXIT_OK if bad == 0 else EXIT_SECURITY


def cmd_analyze(args, ctx, out) -> int:
    """Governed analytical execution with persistent analytical memory
    (CD3-003)."""
    from .analysis import AnalysisMemory, analyze
    apath = Path(args.analysis_db or os.environ.get(
        "EVA_ANALYSIS_DB", "data/analysis_memory.db"))
    apath.parent.mkdir(parents=True, exist_ok=True)
    adapter = _build_adapter(args, ctx)
    memory = AnalysisMemory(apath)
    try:
        if args.history:
            rows = memory.history(enterprise=ctx.enterprise,
                                  user=ctx.user, metric=args.metric,
                                  limit=args.limit or 20)
            out({"artifacts": rows},
                f"{len(rows)} analytical artifact(s) in history")
            return EXIT_OK
        params = {}
        for kv in args.param or []:
            k, _, v = kv.partition("=")
            try:
                params[k] = json.loads(v)
            except json.JSONDecodeError:
                params[k] = v
        res = analyze(adapter, memory, enterprise=ctx.enterprise,
                      user=ctx.user, metric=args.metric, params=params,
                      allow_reuse=not args.no_reuse)
        prov = (res.get("provenance") or {}).get("analysis") or {}
        note = ("reused artifact " + str(prov.get("artifact_id", ""))[:8]
                if prov.get("reused") else "computed fresh")
        out(res, f"{args.metric}: {res.get('status')} ({note})")
        return EXIT_OK
    finally:
        memory.close()


def cmd_report(args, ctx, out) -> int:
    adapter = _build_adapter(args, ctx)
    fresh = adapter.freshness()
    uncov = adapter.view_unresolved_references(limit=5)
    data = {"engine": {"name": "eva", "version": __version__},
            "enterprise": ctx.enterprise,
            "snapshot": (fresh["data"] or {}).get("snapshot"),
            "unresolved": uncov["data"],
            "note": "detailed evaluation results: "
                    "reports/EVA_EVALUATION_V010.json (run `eva evaluate`)"}
    out(data, "EvA status report emitted")
    return EXIT_OK


def cmd_chat(args, ctx, out) -> int:
    orch = _orchestrator(args)
    adapter = _build_adapter(args, ctx)
    fresh = adapter.freshness()
    d = fresh["data"] or {}
    prov = _provider(args.provider)
    print("=== EvA — Talk to your company (GLINX) ===")
    print(f"enterprise : {ctx.enterprise}   mode: synthetic")
    print(f"provider   : {prov.name}"
          + ("  [DETERMINISTIC — no LLM in the loop]"
             if prov.name == "deterministic-mock" else ""))
    print(f"snapshot   : {json.dumps(d.get('snapshot'))[:110]}")
    for l in fresh.get("limitations", []):
        print(f"limitation : {l}")
    print("commands   : /new (new session)  /session <id>  "
          "/context (memory)  /forget  /exit")
    sid = args.session
    while True:
        try:
            line = input("you> ").strip()
        except EOFError:
            print()
            return EXIT_OK
        except KeyboardInterrupt:
            print()
            return EXIT_INTERRUPTED
        if not line:
            continue
        if line == "/exit":
            return EXIT_OK
        if line == "/new":
            sid = None
            print("(new session)")
            continue
        if line.startswith("/session "):
            sid = line.split(" ", 1)[1].strip()
            print(f"(session {sid[:8]}…)")
            continue
        if line == "/context":
            if sid and orch.store is not None:
                cx = orch.store.context(sid, ctx.enterprise, ctx.user)
                print(json.dumps(cx or {}, indent=2, ensure_ascii=False))
            else:
                print("(no active session)")
            continue
        if line == "/forget":
            if sid and orch.store is not None:
                ok = orch.store.forget(sid, ctx.enterprise, ctx.user)
                print("(session and its working set forgotten)"
                      if ok else "(nothing to forget)")
                sid = None
            else:
                print("(no active session)")
            continue
        ans = orch.ask(line, session_id=sid,
                       new_session=sid is None)
        sid = ans.get("session_id") or sid
        print(_render_human(ans))
        print()


def _render_human(ans: dict) -> str:
    lines = []
    st = ans["answer_status"]
    lines.append(f"[{st.upper()}] "
                 + (ans.get("direct_answer") or "(no text)"))
    if ans.get("calculations"):
        for c in ans["calculations"]:
            lines.append(f"  calc: {c.get('value')}  ({c.get('method')})")
    ev = ans.get("evidence_refs") or []
    verified = sum(1 for e in ev if e.get("verified") is True)
    if ev:
        lines.append(f"  evidence: {len(ev)} ref(s), {verified} verified "
                     "against SOPHiE")
    if ans.get("conflicts"):
        lines.append("  conflicts: " + "; ".join(ans["conflicts"])[:300])
    if ans.get("missing"):
        lines.append("  missing: " + "; ".join(ans["missing"])[:200])
    if ans.get("freshness"):
        lines.append(f"  freshness: {ans['freshness'][:160]}")
    prov = ans.get("provider") or {}
    if prov:
        lines.append(f"  provider: {prov.get('name')} "
                     f"{'(deterministic; no LLM)' if prov.get('deterministic') else ''}"
                     f"  tools: {ans.get('audit', {}).get('tool_calls')}")
    for l in (ans.get("limitations") or [])[:4]:
        lines.append(f"  limitation: {l[:200]}")
    return "\n".join(lines)


# ----------------------------------------------------------------------
def _make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="eva",
                                description="EvA — Talk to your company.")
    p.add_argument("--json", action="store_true", help="machine output")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--db", help="SOPHiE knowledge fabric path")
    p.add_argument("--sophie-root", help="SOPHiE project root")
    p.add_argument("--enterprise", default=None,
                   help="enterprise id (trusted context override)")
    p.add_argument("--user", default=None)
    p.add_argument("--provider", default="deterministic",
                   choices=["deterministic", "qwen-local"])
    p.add_argument("--session", default=None)
    p.add_argument("--session-db", default=None)
    p.add_argument("--analysis-db", default=None)
    p.add_argument("--no-session", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("validate")
    sub.add_parser("capabilities")
    sub.add_parser("status")
    sub.add_parser("report")
    sp = sub.add_parser("ask")
    sp.add_argument("question")
    sp.add_argument("--new-session", action="store_true")
    sp.add_argument("--out", help="also write answer JSON here")
    sp = sub.add_parser("sessions")
    sp.add_argument("--transcript", default=None)
    sp = sub.add_parser("chat")
    sp = sub.add_parser("evaluate")
    sv2 = sub.add_parser("evaluate-v2",
                         help="CD4-002 multi-track evaluation "
                              "(manifest-pinned datasets, failure "
                              "taxonomy, per-category reporting)")
    sv2.add_argument("--manifest", default=None)
    sv2.add_argument("--track", default=None,
                     help="comma-separated track names (default: all)")
    sv2.add_argument("--out", default=None)
    sa = sub.add_parser("analyze")
    sa.add_argument("--metric", required=True)
    sa.add_argument("--param", action="append",
                    help="name=value (JSON value allowed), repeatable")
    sa.add_argument("--no-reuse", action="store_true",
                    help="force recomputation (still stores artifact)")
    sa.add_argument("--history", action="store_true")
    sa.add_argument("--limit", type=int, default=None)
    sp.add_argument("--question-set", default=None)
    sp.add_argument("--out", default=None)
    return p


def main(argv: list[str]) -> int:
    parser = _make_parser()
    args = parser.parse_args(argv)

    def out(data, human: str):
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=1))
        elif not args.quiet:
            print(human)

    try:
        ctx = TrustedContext.from_env(enterprise_override=args.enterprise,
                                      user_override=args.user)
    except SecurityRefusal as e:
        print(f"SECURITY REFUSAL: {e}", file=sys.stderr)
        return EXIT_SECURITY
    except UsageError as e:
        print(f"USAGE: {e}", file=sys.stderr)
        return EXIT_USAGE

    handlers = {"validate": cmd_validate, "capabilities": cmd_capabilities,
                "ask": cmd_ask, "chat": cmd_chat, "sessions": cmd_sessions,
                "evaluate": cmd_evaluate, "evaluate-v2": cmd_evaluate_v2,
                "status": cmd_status,
                "report": cmd_report, "analyze": cmd_analyze}
    try:
        return handlers[args.cmd](args, ctx, out)
    except SecurityRefusal as e:
        print(f"SECURITY REFUSAL: {e}", file=sys.stderr)
        return EXIT_SECURITY
    except UsageError as e:
        print(f"USAGE ERROR: {e}", file=sys.stderr)
        return EXIT_USAGE
    except EvaError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return getattr(e, "exit_code", EXIT_ERROR)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
