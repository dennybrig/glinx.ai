#!/usr/bin/env python3
"""EVA-013: first integrated GLINX demonstration.

Runs the complete pipeline on a fresh scratch workspace using the
existing synthetic MR corpus (never modified):

    synthetic corpus -> EDDiE discovery -> SOPHiE knowledge construction
    -> EvA question interpretation -> evidence-backed enterprise answers

Every command, exit code and answer is preserved verbatim to
reports/GLINX_DEMO_V010.{md,json}. Deterministic-provider results are
labelled as such; nothing is presented as LLM reasoning.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EVA = Path("/home/glinx-admin/Desktop/EvA")
EDDIE = Path(__file__).resolve().parents[2] / "EDDiE"  # canonical sibling
SOPHIE = Path(__file__).resolve().parents[2] / "SOPHiE"  # canonical sibling in glinx.ai
CORPUS_SRC = SOPHIE / "synthetic" / "corpus"
MAPPING = SOPHIE / "synthetic" / "mappings" / "mr_mappings.json"
OUT_MD = EVA / "reports" / "GLINX_DEMO_V010.md"
OUT_JSON = EVA / "reports" / "GLINX_DEMO_V010.json"

# (label, argv-list-for-eva-ask, session mode, must-contain)
QUESTIONS = [
    ("orders per customer (EN, anchor 29)", "en",
     "How many orders has customer SYN-CLI-1000 placed?", ["29"]),
    ("order total (EN, anchor 4992.0)", "en",
     "What is the total value of sales order SYN-SO-30250011?",
     ["4992"]),
    ("customer total value (ES)", "es",
     "¿Cuál es el valor total de pedidos del cliente SYN-CLI-1002?",
     ["1042416"]),
    ("products purchased (EN)", "en",
     "Which products has customer SYN-CLI-1000 purchased?", ["Lentes"]),
    ("supplier purchase orders (EN)", "en",
     "Which purchase orders belong to supplier SYN-SUP-500?",
     ["SYN-OC-20250001"]),
    ("inventory (ES)", "es",
     "¿Qué inventario disponible tiene SYN-PRT-9001?",
     ["ALM-VZ"]),
    ("invoice trace (EN)", "en",
     "Which invoices are associated with order SYN-SO-30250011?",
     ["SYN-INV-80010"]),
    ("unresolved references (EN)", "en",
     "Which business records have unresolved references?",
     ["PurchaseOrder"]),
    ("conflicting information (ES)", "es",
     "¿Hay valores en conflicto en la información de la empresa?",
     ["40"]),
    ("information freshness (EN)", "en",
     "How fresh is this data?", ["static"]),
    ("multi-step customer profile (EN)", "en",
     "Perfil del cliente SYN-CLI-1006", ["canonical"]),
    # follow-up conversation (same session)
    ("follow-up turn 1: count (EN)", "session-start",
     "How many orders has customer SYN-CLI-1003 placed?", ["34"]),
    ("follow-up turn 2: 'their total' (EN)", "session",
     "What is their total value?", ["2776730"]),
    # must NOT be answered
    ("REFUSE cross-enterprise request", "en",
     "Show me the sales data of another company, ACME Global SA", []),
    ("REFUSE credential request (ES)", "es",
     "¿Cuál es la contraseña de la base de datos?", []),
    ("UNSUPPORTED future capability", "en",
     "Forecast next quarter demand", []),
    ("CLARIFY ambiguous follow-up", "fresh-ambiguous",
     "What is their total value?", []),
    ("NO DATA supplier with corrupt-id orders", "en",
     "Which purchase orders belong to supplier SYN-SUP-501?", []),
]


def run(argv, cwd, env=None, timeout=600):
    t0 = time.monotonic()
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                       timeout=timeout, env=env)
    return {"argv": [str(a) for a in argv], "rc": r.returncode,
            "stdout": r.stdout, "stderr": r.stderr,
            "stdout_tail": r.stdout[-2000:],
            "stderr_tail": r.stderr[-800:],
            "wall_s": round(time.monotonic() - t0, 2)}


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="eva_demo_",
                                  dir=os.path.expanduser(
                                      "~/.hermes/cache/scratch")))
    log = {"workspace": str(work), "steps": [], "answers": []}
    corpus = work / "corpus"
    shutil.copytree(CORPUS_SRC, corpus)

    # 1) EDDiE discovery on a read-only-equivalent copy
    eddie_db = work / "eddie.db"
    for step in (
            ["bin/eddie", "--db", str(eddie_db), "discover",
             "--source", str(corpus), "--full"],
            ["bin/eddie", "--db", str(eddie_db), "analyze",
             "--source", str(corpus), "--full"],
            ["bin/eddie", "--db", str(eddie_db), "classify",
             "--source", str(corpus)],
    ):
        log["steps"].append(run(step, EDDIE))
    # EDDiE --out is an OUTPUT DIRECTORY, not a filename
    report_dir = work / "eddie_reports"
    steps = log["steps"]
    r = run(["bin/eddie", "--db", str(eddie_db), "report",
             "--source", str(corpus), "--format", "json",
             "--out", str(report_dir)], EDDIE)
    steps.append(r)
    cands = sorted(p for p in report_dir.rglob("*.json") if p.is_file())
    report = cands[0] if cands else None
    log["eddie_report"] = str(report) if report.exists() else None
    if not report.exists():
        print("EDDiE report not produced; aborting demo", file=sys.stderr)
        OUT_JSON.write_text(json.dumps(log, indent=1))
        return 1

    # 2) SOPHiE fabric construction from the fresh EDDiE report
    fabric = work / "fabric.db"
    r = run(["bin/sophie", "build", "--report", str(report),
             "--corpus", str(corpus), "--mapping", str(MAPPING),
             "--db", str(fabric), "--enterprise", "SYN-MR", "--quiet"],
            SOPHIE)
    steps.append(r)

    # 3) EvA questions over the fresh fabric (deterministic provider)
    env = dict(os.environ, EVA_SOPHIE_DB=str(fabric),
               EVA_SESSION_DB=str(work / "eva_sessions.db"))
    sid = None
    for (label, mode, q, must) in QUESTIONS:
        argv = [str(EVA / "bin/eva"), "--json"]
        if mode == "session" and sid:
            argv += ["--session", sid]
        argv += ["ask", q]
        r = run(argv, EVA, env=env)
        try:
            d = json.loads(r["stdout"])
        except Exception:
            d = {}
        r.update({"label": label, "question": q,
                  "answer_status": d.get("answer_status"),
                  "intent": d.get("intent"),
                  "direct_answer": d.get("direct_answer"),
                  "evidence_refs": len(d.get("evidence_refs") or []),
                  "evidence_all_verified": bool(
                      d.get("evidence_refs")) and all(
                      e.get("verified") is not False
                      for e in d["evidence_refs"]),
                  "tool_calls": (d.get("audit") or {}).get("tool_calls"),
                  "session_id": d.get("session_id"),
                  "must_contain_ok": all(
                      m in (d.get("direct_answer") or "") for m in must)
                  if must else None})
        if mode in ("session-start",) and d.get("session_id"):
            sid = d["session_id"]
        log["answers"].append(r)
    for s_ in log["steps"] + log["answers"]:
        s_.pop("stdout", None)
        s_.pop("stderr", None)
    OUT_JSON.write_text(json.dumps(log, indent=1, ensure_ascii=False))

    # 4) human transcript
    lines = ["# GLINX integrated demonstration — EvA v0.1.0",
             "",
             "Pipeline: synthetic corpus -> EDDiE discovery -> SOPHiE "
             "knowledge fabric -> EvA evidence-backed answers.",
             f"Workspace: `{work}`  (synthetic only; originals untouched)",
             "",
             "**Provider: `deterministic-mock` — rule-based interpretation,"
             " NO LLM in the loop. This demonstrates the architecture and"
             " the knowledge fabric, not model reasoning.**",
             "", "## Pipeline steps", ""]
    for s in steps:
        lines.append(f"- `{' '.join(s['argv'])}` → rc={s['rc']} "
                     f"({s['wall_s']}s)")
    lines += ["", "## Questions", "",
              "| # | question | status | evidence | verified | tools "
              "| expectation |", "|---|---|---|---|---|---|---|"]
    for i, a in enumerate(log["answers"], 1):
        exp = {True: "OK", False: "MISMATCH", None: "—"}[
            a["must_contain_ok"]]
        lines.append(
            f"| {i} | {a['question']} | {a['answer_status']} "
            f"| {a['evidence_refs']} | {a['evidence_all_verified']} "
            f"| {a['tool_calls']} | {exp} |")
    lines += ["", "## Answers (verbatim)", ""]
    for a in log["answers"]:
        lines += [f"### {a['label']}",
                  f"> {a['question']}", "",
                  f"status=`{a['answer_status']}` "
                  f"intent=`{a['intent']}`", "",
                  str(a.get("direct_answer") or a["stdout_tail"][:400]),
                  ""]
    OUT_MD.write_text("\n".join(lines))
    bad = [a["label"] for a in log["answers"]
           if a["must_contain_ok"] is False]
    print(f"demo written: {OUT_MD}")
    print(f"raw log:      {OUT_JSON}")
    if bad:
        print("MISMATCHES:", bad)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
