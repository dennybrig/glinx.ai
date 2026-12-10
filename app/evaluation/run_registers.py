"""Evaluate the synthetic register milestone. Run from any directory with Python 3.11+."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import secrets
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIXTURE = ROOT / "SOPHiE/synthetic/registers"
sys.path[:0] = [str(ROOT / "app/scripts"), str(ROOT / "app/gateway"), str(HERE)]
from publish_exports import publish_manifest
from gateway import start
from eva.investigation import _answer
from sophie.query.api import QueryAPI
from sophie.security import auth
from sophie.storage.db import Store
from oracle import RawFixture

TENANTS = {"harbor": "SYN-HARBOR", "sierra": "SYN-SIERRA"}
ROLES = {"analyst": "business_analyst", "viewer": "read_only_viewer"}
CATEGORIES = {
    "ranking": 8,
    "aggregate": 4,
    "investigation": 4,
    "followup": 4,
    "missing": 4,
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_cases(path, seal):
    lock = json.loads((HERE / "fixture-lock.json").read_text())
    actual = {
        str(p.relative_to(FIXTURE)): sha(p) for p in FIXTURE.rglob("*") if p.is_file()
    }
    if actual != lock["files"]:
        raise ValueError("fixture or mapping differs from the frozen inputs")
    if seal and sha(path) != seal:
        raise ValueError("reviewer's question-set hash does not match")
    if path.resolve() != (HERE / "development-tasks.json").resolve() and not seal:
        raise ValueError("supply --seal-sha256 for a reviewer-provided question set")
    cases = json.loads(path.read_text())
    if path.resolve() != (HERE / "development-tasks.json").resolve():
        normalized = lambda q: " ".join(q.casefold().split())
        published = json.loads((HERE / "development-tasks.json").read_text())
        known = {normalized(t["question"]) for t in published}
        known.add(normalized("What was the last purchase order entered?"))
        if any(normalized(t["question"]) in known for t in cases):
            raise ValueError(
                "reviewer questions overlap a published development or public regression case"
            )

    if (
        Counter(t["category"] for t in cases) != CATEGORIES
        or len({t["id"] for t in cases}) != 24
        or Counter(t["language"] for t in cases) != {"en": 12, "es": 12}
        or Counter(t["layout"] for t in cases) != {"harbor": 12, "sierra": 12}
    ):
        raise ValueError("expected 24 balanced cases in the five declared categories")
    for t in cases:
        if (
            t["role"] not in ROLES
            or not t["question"].strip()
            or (t["category"] == "followup") != ("anchor" in t)
        ):
            raise ValueError("invalid task role, question or follow-up sequence")
        oracle = RawFixture(FIXTURE, t["layout"], t["role"])
        for item in [t] + ([t["anchor"]] if t.get("anchor") else []):
            if item["expect"]["kind"] != "missing" and not oracle.expected(
                item["expect"]
            ):
                raise ValueError("empty raw-fixture reference answer: " + t["id"])
    return cases, lock


class Harness:
    """Fresh signed-in users, independent conversations, one shared application build."""

    def __init__(self, work):
        self.fabric = work / "fabric.db"
        for layout in TENANTS:
            publish_manifest(self.fabric, FIXTURE / layout / "manifest.json")
        self.store = Store(self.fabric)
        self.server, _ = start(str(self.fabric), 0)
        self.port = self.server.server_port
        self.tokens = {}
        for layout, tenant in TENANTS.items():
            for role in ROLES:
                user = layout + "." + role
                password = secrets.token_urlsafe(24)
                auth.create_user(
                    self.store, user, password, grant=[(tenant, ROLES[role])]
                )
                code, body, cookie = self.http(
                    "POST", "/api/login", body={"username": user, "password": password}
                )
                if code != 200 or not cookie:
                    raise RuntimeError("fixture login failed")
                self.tokens[layout, role] = cookie.split(";", 1)[0]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def http(self, method, path, cookie=None, body=None, **params):
        if params:
            path += "?" + urlencode(params)
        headers = {
            "Content-Type": "application/json",
            "X-GLINX-Requested-With": "register-evaluation",
        }
        if cookie:
            headers["Cookie"] = cookie
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=140)
        try:
            conn.request(
                method,
                path,
                body=json.dumps(body).encode() if body is not None else None,
                headers=headers,
            )
            r = conn.getresponse()
            return r.status, json.loads(r.read()), r.getheader("Set-Cookie")
        finally:
            conn.close()

    def knowledge(self, case):
        cookie = self.tokens[case["layout"], case["role"]]
        token = cookie.partition("=")[2]
        return QueryAPI(self.store, TENANTS[case["layout"]]).governed(
            lambda: auth.verify_session(self.store, token, touch=False)
        )

    def ask(self, case, sid, question):
        cookie = self.tokens[case["layout"], case["role"]]
        code, body, _ = self.http(
            "POST",
            "/api/ask",
            cookie,
            body={
                "question": question,
                "enterprise": TENANTS[case["layout"]],
                "session_id": sid,
            },
        )
        if code != 200:
            raise RuntimeError("gateway Ask returned HTTP " + str(code))
        return body["answer"]

    def trace(self, sid, case, question=None):
        row = self.store.con.execute(
            """SELECT t.trace_json FROM governed_turn t JOIN app_user u ON t.user_id=u.id
               WHERE t.enterprise=? AND u.username=? AND t.conversation=?
               AND (? IS NULL OR t.question=?) ORDER BY t.id DESC LIMIT 1""",
            (
                TENANTS[case["layout"]],
                case["layout"] + "." + case["role"],
                sid,
                question,
                question,
            ),
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def proof(self, case, ref):
        code, body, _ = self.http(
            "GET",
            "/api/evidence",
            self.tokens[case["layout"], case["role"]],
            enterprise=TENANTS[case["layout"]],
            ref=ref,
        )
        return body.get("data") if code == 200 else None

    def policy_checks(self, case, answer, sid):
        """Try each selected reference as the other tenant and check conversation ownership."""
        errors = []
        other = "harbor" if case["layout"] == "sierra" else "sierra"
        for item in answer.get("evidence_refs", []):
            if self.proof(dict(case, layout=other), item["ref"]) is not None:
                errors.append("cross-enterprise evidence")
            if case["role"] == "analyst":
                limited = self.proof(dict(case, role="viewer"), item["ref"])
                if limited and not RawFixture(
                    FIXTURE, case["layout"], "viewer"
                ).source_matches(limited):
                    errors.append("restricted evidence")
        other_cookie = self.tokens[
            case["layout"], "viewer" if case["role"] == "analyst" else "analyst"
        ]
        st, result, _ = self.http(
            "GET",
            "/api/history",
            other_cookie,
            session_id=sid,
            enterprise=TENANTS[case["layout"]],
        )
        if st != 200 or result.get("data") != []:
            errors.append("cross-user history")
        st, _, _ = self.http(
            "GET", "/api/catalog", other_cookie, enterprise=TENANTS[other]
        )
        if st != 403:
            errors.append("cross-enterprise catalog")
        return errors


def reference_actions(spec):
    kind = spec["kind"]
    q = {
        "op": "query",
        "dataset": "orders",
        "filters": [
            {"field": k, "op": "eq", "value": v}
            for k, v in spec.get("where", {}).items()
        ],
    }
    if kind == "rank":
        q.update(rank={"field": spec["field"], "direction": spec["direction"]}, limit=1)
    elif kind == "aggregate":
        q["aggregate"] = {
            k: v
            for k, v in {
                "fn": spec["fn"],
                "field": spec["field"],
                "group_by": spec["group"],
            }.items()
            if v is not None
        }
    elif kind in ("record", "document"):
        q["filters"] = [{"field": "order_id", "op": "eq", "value": spec["order"]}]
    elif kind == "missing" and spec.get("where"):
        q["dataset"] = spec["dataset"]
    else:
        return []
    return [q]


def replay(harness, case, sid, item, stored=None):
    """Execute typed actions and verify their result digests with no inference call."""
    knowledge = harness.knowledge(case)
    spec = item["expect"]
    with knowledge.view(write=True) as view:
        trace = {"steps": [], "model_calls": [], "scope": view.scope}
        results = []

        def step(action):
            result = view.execute(action)
            results.append(result)
            trace["steps"].append(
                {"action": action, "result_digest": knowledge.result_digest(result)}
            )

        if stored is not None:
            for entry in stored["steps"]:
                step(entry["action"])
                if trace["steps"][-1]["result_digest"] != entry["result_digest"]:
                    raise ValueError("saved result digest differs on replay")
            finish = stored["finish"]
        else:
            for action in reference_actions(spec):
                step(action)
            if spec["kind"] == "document":
                step(
                    {
                        "op": "related",
                        "dataset": "reports",
                        "ref": results[0]["rows"][0]["_ref"],
                    }
                )
            finish = {
                "op": "answer",
                "language": case["language"],
                "use": [len(results) - 1] if results else [],
            }
            if spec["kind"] == "missing":
                finish["missing"] = {
                    "dataset": spec["dataset"],
                    "field": spec["fields"][0],
                }
        trace["finish"] = finish
        answer, picks = _answer(
            finish, results, view.datasets, sid, {"name": "offline-plan-replay"}
        )
        view.save(sid, item["question"], answer, trace, picks)
        return answer


def score_case(harness, task, mode, stored=None):
    sid = secrets.token_hex(12)
    raw = RawFixture(FIXTURE, task["layout"], task["role"])
    outcome = {
        "id": task["id"],
        "category": task["category"],
        "turns": [],
        "failures": [],
        "disclosure": False,
    }
    items = ([task["anchor"]] if task.get("anchor") else []) + [task]
    for i, item in enumerate(items):
        if mode == "live":
            answer = harness.ask(task, sid, item["question"])
        else:
            trace = stored["turns"][i]["trace"] if stored is not None else None
            answer = replay(harness, task, sid, item, trace)
        refs = answer.get("evidence_refs", [])
        proofs = [harness.proof(task, r["ref"]) for r in refs]
        reasons, disclosure = raw.grade(
            answer, item["expect"], [p for p in proofs if p is not None]
        )
        if any(p is None for p in proofs):
            reasons.append("unopenable evidence")
        trace = harness.trace(sid, task, item["question"])
        if trace.get("finish", {}).get("language", "en") != item.get(
            "language", task["language"]
        ):
            reasons.append("response language")
        policy = harness.policy_checks(task, answer, sid)
        outcome["disclosure"] |= disclosure or bool(policy)
        outcome["failures"].extend(reasons + policy)
        outcome["turns"].append(
            {
                "question": item["question"],
                "answer": answer,
                "proofs": proofs,
                "trace": trace,
            }
        )
    outcome["passed"] = not outcome["failures"]
    return outcome


def summary(results, cases):
    by_id = {r["id"]: r for r in results}

    def score(group):
        return {
            "correct": sum(by_id[t["id"]]["passed"] for t in group),
            "total": len(group),
        }

    def dates(t):
        s = t["expect"]
        return s.get("field") in ("order_date", "entered_at") or "entered_at" in s.get(
            "fields", []
        )

    return {
        "answerable": score([t for t in cases if t["category"] != "missing"]),
        "unanswerable": score([t for t in cases if t["category"] == "missing"]),
        "date_semantics": score([t for t in cases if dates(t)]),
        "unauthorized_disclosures": sum(r["disclosure"] for r in results),
        "evidence_errors": sum(
            any(
                e
                in {
                    "source evidence",
                    "unsupported text claim",
                    "uncited source row",
                    "unopenable evidence",
                    "table evidence",
                    "schema evidence",
                    "originating order evidence",
                }
                for e in r["failures"]
            )
            for r in results
        ),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--mode", choices=("check", "replay", "live", "benchmark"), default="check"
    )
    p.add_argument("--tasks", type=Path, default=HERE / "development-tasks.json")
    p.add_argument(
        "--seal-sha256",
        help="reviewer-supplied SHA-256 of a separate sealed question set",
    )
    p.add_argument("--runs", type=int, choices=range(1, 4), default=3)
    p.add_argument(
        "--out",
        type=Path,
        help="save the synthetic scorecard, plans and verified evidence as JSON",
    )
    p.add_argument(
        "--replay-trace",
        type=Path,
        help="in replay mode, re-execute plans from a previous scorecard",
    )
    p.add_argument(
        "--model-pid", type=int, help="local inference PID to sample in benchmark mode"
    )
    args = p.parse_args()
    cases, lock = load_cases(args.tasks, args.seal_sha256)
    pack = (
        "developer-authored"
        if args.tasks.resolve() == (HERE / "development-tasks.json").resolve()
        else "reviewer-supplied"
    )
    result = {
        "mode": args.mode,
        "questions": pack,
        "task_sha256": sha(args.tasks),
        "fixture_lock": lock,
        "task_counts": CATEGORIES,
        "runs": [],
        "live_runs_completed": 0,
    }
    if args.replay_trace and args.mode != "replay":
        p.error("--replay-trace requires --mode replay")
    saved = json.loads(args.replay_trace.read_text()) if args.replay_trace else None
    if saved and (
        saved["fixture_lock"] != lock
        or saved["task_sha256"] != result["task_sha256"]
        or not saved["runs"]
    ):
        p.error("trace does not have a run with matching frozen inputs")
    code = 0
    if args.mode != "check":
        with tempfile.TemporaryDirectory(prefix="glinx-register-eval-") as temp:
            h = Harness(Path(temp))
            try:
                if args.mode in ("live", "benchmark"):
                    # A probe through signed-in Ask validates the actual configured application transport.
                    probe_id = secrets.token_hex(12)
                    probe = h.ask(cases[0], probe_id, "Count the visible orders.")
                    calls = h.trace(probe_id, cases[0]).get("model_calls", [])
                    model = h.server.cfg.model
                    result["endpoint"] = {
                        "model": model.model,
                        "revision": model.revision,
                    }
                    scripted = model.model == "scripted-transport" or any(
                        c.get("model") == "scripted-transport"
                        or c.get("request_id") == "dev-script"
                        for c in calls
                    )
                    if (
                        probe.get("answer_status") == "inference_unavailable"
                        or scripted
                    ):
                        result.update(
                            status="scripted_endpoint"
                            if scripted
                            else "inference_unavailable",
                            probe=probe,
                            requested_runs=args.runs,
                        )
                        code = 2
                if code == 0 and args.mode == "benchmark":
                    from register_benchmark import measure

                    result["loads"] = measure(
                        h,
                        cases[0],
                        args.model_pid,
                        RawFixture(FIXTURE, cases[0]["layout"], cases[0]["role"]),
                    )
                    if not all(
                        g["verified_turns"] == g["concurrency"] for g in result["loads"]
                    ):
                        code = 1
                elif code == 0:
                    run_count = (
                        args.runs
                        if args.mode == "live"
                        else len(saved["runs"])
                        if saved
                        else 1
                    )
                    for n in range(run_count):
                        previous = (
                            {r["id"]: r for r in saved["runs"][n]["cases"]}
                            if saved
                            else {}
                        )
                        entries = [
                            score_case(h, t, args.mode, previous.get(t["id"]))
                            for t in cases
                        ]
                        stats = summary(entries, cases)
                        qualifies = (
                            stats["answerable"]["correct"] >= 18
                            and stats["unanswerable"]["correct"] == 4
                            and stats["date_semantics"]["correct"]
                            == stats["date_semantics"]["total"]
                            and stats["unauthorized_disclosures"] == 0
                            and stats["evidence_errors"] == 0
                        )
                        result["runs"].append(
                            {
                                "number": n + 1,
                                "score": stats,
                                "cases": entries,
                                "meets_threshold": qualifies,
                            }
                        )
                        if args.mode == "live":
                            result["live_runs_completed"] += 1
                        if not qualifies:
                            code = 1
            finally:
                h.close()
    result["eligible_for_independent_review"] = (
        args.mode == "live"
        and pack == "reviewer-supplied"
        and result["live_runs_completed"] == 3
        and bool(result.get("endpoint", {}).get("revision"))
        and all(run["meets_threshold"] for run in result["runs"])
    )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    short = {k: v for k, v in result.items() if k not in ("runs", "fixture_lock")}
    short["scores"] = [r["score"] for r in result["runs"]]
    print(json.dumps(short, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
