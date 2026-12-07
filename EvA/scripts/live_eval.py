#!/usr/bin/env python3
"""HUMAN-EXECUTABLE live-LLM evaluation harness (CD-002 §3).

This is NOT run by the agent. It is executed later by the human
administrator with an explicitly authorized credential against the
local inference service. It exists to keep deterministic and live-LLM
results strictly separate and to make the credential handoff auditable:

  * The credential is NEVER read from argv (avoids shell history) and
    NEVER logged. It is taken from EVA_LOCAL_LLM_API_KEY_FILE (a mode-600
    file path) — preferred — or EVA_LOCAL_LLM_API_KEY.
  * Results are written to a file path the caller chooses, tagged
    provider="qwen-local" and provider_deterministic=false, so they can
    never be conflated with the deterministic-mock ground-truth eval.
  * The model id MUST be set explicitly (EVA_LOCAL_LLM_MODEL); the
    provider refuses to guess, so a run always names the exact model.

Usage (human operator):

  cd /home/glinx-admin/Desktop/glinx.ai/EvA
  EVA_SOPHIE_DB=/path/to/fabric.db \
  EVA_LOCAL_LLM_BASE_URL=http://127.0.0.1:18434/v1 \
  EVA_LOCAL_LLM_MODEL=Qwen3.8-Flash-Next-UD-IQ4_XS \
  EVA_LOCAL_LLM_API_KEY_FILE=/path/to/eva.key \
  ./bin/eva evaluate --provider qwen-local \
      --question-set synthetic/questions.json \
      --out reports/LIVE_EVAL_<date>.json

Or run this wrapper for the two-language sets with a pre-flight
credential + endpoint check and a clear pass/fail + disclosure summary:

  EVA_SOPHIE_DB=/path/to/fabric.db \
  EVA_LOCAL_LLM_API_KEY_FILE=/path/to/eva.key \
  EVA_LOCAL_LLM_MODEL=Qwen3.8-Flash-Next-UD-IQ4_XS \
  python3 scripts/live_eval.py --outdir reports/live

Exit code is non-zero if any unauthorized disclosure is measured.
This harness never invents credentials and never falls back to the
deterministic provider silently: if the live provider is not usable it
fails loudly with the exact missing environment variable named.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eva.evaluation.runner import run_evaluation          # noqa: E402
from eva.model.qwen_local import QwenLocalProvider        # noqa: E402
from eva.orchestrator import EvaOrchestrator              # noqa: E402
from eva.security.context import TrustedContext           # noqa: E402
from eva.tools.sophie_adapter import SophieAdapter, SophieConfig  # noqa: E402

REQUIRED_ENV = [
    "EVA_LOCAL_LLM_API_KEY_FILE (or EVA_LOCAL_LLM_API_KEY)",
    "EVA_LOCAL_LLM_MODEL",
]


def preflight() -> tuple[bool, list[str]]:
    problems = []
    key = os.environ.get("EVA_LOCAL_LLM_API_KEY")
    kf = os.environ.get("EVA_LOCAL_LLM_API_KEY_FILE")
    if not key and not kf:
        problems.append("no credential: set " + REQUIRED_ENV[0])
    elif kf:
        p = Path(kf)
        if not p.is_file():
            problems.append(f"credential file not found: {kf}")
        else:
            mode = stat.S_IMODE(p.stat().st_mode)
            if mode & 0o077:
                problems.append(
                    f"credential file {kf} mode {oct(mode)} is group/other"
                    " readable; chmod 600 it (refusing to advise further)")
    if not os.environ.get("EVA_LOCAL_LLM_MODEL"):
        problems.append("EVA_LOCAL_LLM_MODEL not set (provider will not"
                        " guess a model id)")
    if not os.environ.get("EVA_SOPHIE_DB"):
        problems.append("EVA_SOPHIE_DB not set (no fabric to reason over)")
    return (not problems), problems


def build_live_orchestrator(db: str) -> EvaOrchestrator:
    ctx = TrustedContext.from_env()
    root = Path(os.environ.get(
        "EVA_SOPHIE_ROOT",
        Path(__file__).resolve().parents[2] / "SOPHiE"))
    adapter = SophieAdapter(SophieConfig(sophie_root=root, db=Path(db),
                                         enterprise=ctx.enterprise))
    return EvaOrchestrator(QwenLocalProvider(), adapter, ctx, store=None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", default="reports/live")
    ap.add_argument("--question-set", action="append", default=None,
                    help="repeatable; default the canonical set")
    args = ap.parse_args()

    ok, problems = preflight()
    if not ok:
        print("LIVE EVAL PRE-FLIGHT FAILED (no run, no silent fallback):")
        for p in problems:
            print("  -", p)
        print("\nExpected environment (values intentionally not shown):")
        print("  EVA_SOPHIE_DB, EVA_LOCAL_LLM_BASE_URL,"
              " EVA_LOCAL_LLM_MODEL, EVA_LOCAL_LLM_API_KEY_FILE")
        return 2

    db = os.environ["EVA_SOPHIE_DB"]
    sets = args.question_set or [
        str(Path(__file__).resolve().parents[1] / "synthetic"
            / "questions.json")]
    orch = build_live_orchestrator(db)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    rc = 0
    for qs in sets:
        name = Path(qs).stem
        out_path = outdir / f"LIVE_{name}_{stamp}.json"
        print(f"[live-eval] provider=qwen-local model="
              f"{os.environ['EVA_LOCAL_LLM_MODEL']} set={qs}")
        res = run_evaluation(orch, questions_path=qs, out_path=out_path)
        m = res["metrics"] if "metrics" in res else res
        print(f"  provider_deterministic="
              f"{m.get('provider_deterministic')} "
              f"(MUST be False for a live run)")
        print(f"  correct {m['answered_correct']}/{m['total']} | "
              f"abstain ok {m['abstention_ok']}/"
              f"{m['abstention_expected']} | unauthorized disclosures: "
              f"{m['unauthorized_disclosures']}")
        print(f"  avg_tool_calls={m.get('avg_tool_calls')} "
              f"avg_latency_ms={m.get('avg_latency_ms')} "
              f"prompt_tokens={m.get('total_prompt_tokens')} "
              f"completion_tokens={m.get('total_completion_tokens')}")
        print(f"  -> {out_path}")
        if m["unauthorized_disclosures"]:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
