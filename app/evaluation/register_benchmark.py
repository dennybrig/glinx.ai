"""Measure end-to-end model turns and sampled unified-memory pressure on the Spark."""

from __future__ import annotations

import secrets
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def memory_sample(pid):
    mem = {
        k: int(v.split()[0])
        for k, v in (
            line.split(":", 1)
            for line in Path("/proc/meminfo").read_text().splitlines()
        )
        if v.strip()
    }
    sample = {"host_used_mib": (mem["MemTotal"] - mem["MemAvailable"]) / 1024}
    if pid:
        status = Path(f"/proc/{pid}/status").read_text().splitlines()
        sample["model_rss_mib"] = next(
            int(s.split()[1]) / 1024 for s in status if s.startswith("VmRSS:")
        )
    return sample


def gpu_used():
    if not shutil.which("nvidia-smi"):
        return None
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        values = [int(v.strip()) for v in p.stdout.splitlines() if v.strip()]
        return sum(values) if values and not p.returncode else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def measure(harness, task, pid):
    out = []
    for n in (1, 4):
        gate = threading.Barrier(n)
        stop = threading.Event()
        memory = memory_sample(pid)

        def sample():
            while not stop.is_set():
                read = memory_sample(pid)
                gpu = gpu_used()
                if gpu is not None:
                    read["device_used_mib"] = gpu
                for key, value in read.items():
                    memory[key] = max(memory.get(key, 0), value)
                stop.wait(0.1)

        def turn(_):
            sid = secrets.token_hex(12)
            gate.wait()
            started = time.monotonic()
            answer = harness.ask(task, sid, task["question"])
            return sid, answer, round((time.monotonic() - started) * 1000, 2)

        watcher = threading.Thread(target=sample)
        watcher.start()
        try:
            with ThreadPoolExecutor(max_workers=n) as pool:
                turns = list(pool.map(turn, range(n)))
        finally:
            stop.set()
            watcher.join()
        from oracle import RawFixture
        from run_registers import FIXTURE

        oracle = RawFixture(FIXTURE, task["layout"], task["role"])
        timings = []
        for sid, answer, duration in turns:
            calls = harness.trace(sid, task).get("model_calls", [])
            proofs = [
                harness.proof(task, r["ref"]) for r in answer.get("evidence_refs", [])
            ]
            issues, _ = oracle.grade(
                answer, task["expect"], [p for p in proofs if p is not None]
            )
            first = calls[0] if calls else {}
            timings.append(
                {
                    "status": answer["answer_status"],
                    "verified": not issues and all(proofs),
                    "completion_ms": duration,
                    "model_calls": calls,
                    "queue_ms": sum(c.get("queue_ms", 0) for c in calls)
                    if calls
                    else None,
                    "first_call_first_token_ms": first.get("first_token_ms"),
                }
            )
        out.append(
            {
                "concurrency": n,
                "turns": timings,
                "peak_sampled_memory": memory,
                "verified_turns": sum(t["verified"] for t in timings),
            }
        )
    return out
