"""Typed adapter over SOPHiE's PUBLIC CLI (schema/sophie_eva_contract_v1.json).

Transport is a subprocess invocation of `bin/sophie query --json`. EvA never
imports sophie.*, never opens SOPHiE's SQLite file, and never sends SQL.
Every response envelope is structurally validated against the contract;
malformed responses are rejected (ContractViolation), never guessed at.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..errors import (
    ContractViolation, SecurityRefusal, ToolNotAllowed, TransportError,
    UsageError, EXIT_OK, EXIT_PARTIAL,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "schema" / "sophie_eva_contract_v1.json"

_STATUS_ENUM = {"ok", "no_data", "error"}

# Batch transport cap. Kept in sync with the contract's
# transport.batch.max_calls_per_process and SOPHiE cli.MAX_BATCH_CALLS by
# tests/test_contract_drift.py — drift is a test failure, not a surprise.
MAX_BATCH_ITEMS = 20


@dataclass
class SophieConfig:
    sophie_root: Path
    db: Path
    enterprise: str
    timeout_s: float = 30.0
    max_response_bytes: int = 8_000_000

    def validate(self) -> None:
        if not self.sophie_root.is_dir():
            raise UsageError(f"sophie root missing: {self.sophie_root}")
        if not (self.sophie_root / "bin" / "sophie").is_file():
            raise UsageError("sophie CLI not found under sophie root")
        if not str(self.enterprise or "").strip():
            raise UsageError("enterprise id required in trusted context")
        if not self.db.is_file():
            raise UsageError(f"knowledge db not found: {self.db}")


def _default_runner(argv: list[str], cwd: str, timeout: float):
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                          timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


class SophieAdapter:
    """Allowlisted, envelope-validating client for SOPHiE query operations."""

    def __init__(self, cfg: SophieConfig,
                 runner: Callable[[list[str], str, float], tuple[int, str, str]]
                 | None = None,
                 contract_path: Path = CONTRACT_PATH):
        cfg.validate()
        self.cfg = cfg
        self._run = runner or _default_runner
        self._contract = json.loads(contract_path.read_text())
        self._ops: dict[str, dict] = self._contract["operations"]

    # ------------------------------------------------------------- plumbing
    @property
    def allowed_ops(self) -> frozenset[str]:
        return frozenset(self._ops)

    def _validate_envelope(self, op: str, env: Any) -> dict:
        if not isinstance(env, dict):
            raise ContractViolation(f"{op}: envelope is not an object")
        req = self._contract["envelope"]["required"]
        if not isinstance(env.get("ok"), bool):
            raise ContractViolation(f"{op}: envelope.ok missing/not bool")
        if env.get("operation") != op:
            raise ContractViolation(
                f"{op}: operation echo mismatch: {env.get('operation')!r}")
        if env.get("status") not in _STATUS_ENUM:
            raise ContractViolation(f"{op}: bad status {env.get('status')!r}")
        if not isinstance(env.get("limitations"), list):
            raise ContractViolation(f"{op}: limitations must be a list")
        prov = env.get("provenance")
        if not isinstance(prov, dict) or "generation" not in prov \
                or "snapshot" not in prov:
            raise ContractViolation(f"{op}: provenance must carry "
                                    "generation and snapshot")
        spec = self._ops.get(op, {}).get("data") or {}
        if env["status"] == "ok":
            data = env.get("data")
            if data is None:
                raise ContractViolation(f"{op}: status ok with null data")
            if spec:
                missing = [k for k in spec if not isinstance(data, dict)
                           or k not in data]
                if missing:
                    raise ContractViolation(
                        f"{op}: data missing keys {missing}")
        return env

    def call(self, op: str, params: dict[str, Any] | None = None) -> dict:
        """Invoke one allowlisted operation; return validated envelope.

        Raises ToolNotAllowed, UsageError (param bounds), ContractViolation,
        SecurityRefusal (upstream exit 5), TransportError."""
        if op not in self._ops:
            raise ToolNotAllowed(f"operation not in contract allowlist: {op}")
        params = dict(params or {})
        self._check_params(op, params)
        # bin/sophie is an executable shell wrapper — exec it directly,
        # never `python bin/sophie` (SOPHiE wrapper, not a Python file).
        sophie_bin = self.cfg.sophie_root / "bin" / "sophie"
        if not sophie_bin.is_file() or not os.access(sophie_bin, os.X_OK):
            raise UsageError(f"sophie CLI not executable: {sophie_bin}")
        argv = [str(sophie_bin),
                "query", "--db", str(self.cfg.db), "--op", op,
                "--enterprise", self.cfg.enterprise, "--json", "--quiet"]
        for k, v in params.items():
            argv += ["--param", f"{k}={json.dumps(v, ensure_ascii=False)}"]
        try:
            rc, out, err = self._run(argv, str(self.cfg.sophie_root),
                                     self.cfg.timeout_s)
        except subprocess.TimeoutExpired as e:
            raise TransportError(f"{op}: timed out after "
                                 f"{self.cfg.timeout_s}s") from e
        if len(out.encode()) > self.cfg.max_response_bytes:
            raise ContractViolation(f"{op}: response exceeds "
                                    f"{self.cfg.max_response_bytes} bytes")
        if rc == 5:
            raise SecurityRefusal(f"{op}: SOPHiE security refusal (exit 5)")
        if rc not in (EXIT_OK, EXIT_PARTIAL):
            raise TransportError(f"{op}: unexpected exit {rc}: "
                                 f"{(err or '')[:200]}")
        try:
            env = json.loads(out)
        except json.JSONDecodeError as e:
            raise ContractViolation(f"{op}: stdout is not JSON: {e}") from e
        env = self._validate_envelope(op, env)
        env["_partial"] = (rc == EXIT_PARTIAL)
        return env

    def call_batch(self, calls: list[tuple[str, dict]]) -> list[dict]:
        """CD-002 §10: N allowlisted ops in ONE subprocess.

        Per-op validation (allowlist, param bounds) is identical to
        call() and happens BEFORE anything is spawned (no partial
        dispatch). Child envelopes are validated per-op exactly as in
        the single path. Returns envelopes in call order. On ANY
        transport/contract failure raises (caller may retry per-op).
        """
        if not calls or len(calls) > MAX_BATCH_ITEMS:
            raise UsageError(f"call_batch: 1..{MAX_BATCH_ITEMS} items "
                             "required")
        for op, params in calls:
            if op not in self._ops:
                raise ToolNotAllowed(
                    f"operation not in contract allowlist: {op}")
            self._check_params(op, dict(params or {}))
        sophie_bin = self.cfg.sophie_root / "bin" / "sophie"
        if not sophie_bin.is_file() or not os.access(sophie_bin, os.X_OK):
            raise UsageError(f"sophie CLI not executable: {sophie_bin}")
        payload = json.dumps(
            [{"op": op, "args": params or {}} for op, params in calls],
            ensure_ascii=False)
        argv = [str(sophie_bin), "batch", "--db", str(self.cfg.db),
                "--enterprise", self.cfg.enterprise, "--json", "--quiet",
                "--calls", payload]
        try:
            rc, out, err = self._run(argv, str(self.cfg.sophie_root),
                                     self.cfg.timeout_s)
        except subprocess.TimeoutExpired as e:
            raise TransportError(f"batch: timed out after "
                                 f"{self.cfg.timeout_s}s") from e
        if len(out.encode()) > self.cfg.max_response_bytes:
            raise ContractViolation(f"batch: response exceeds "
                                    f"{self.cfg.max_response_bytes} bytes")
        if rc == 5:
            raise SecurityRefusal("batch: SOPHiE security refusal (exit 5)")
        if rc not in (EXIT_OK, EXIT_PARTIAL):
            raise TransportError(f"batch: unexpected exit {rc}: "
                                 f"{(err or '')[:200]}")
        try:
            env = json.loads(out)
        except json.JSONDecodeError as e:
            raise ContractViolation(f"batch: stdout is not JSON: {e}") from e
        if not isinstance(env, dict) or env.get("operation") != "batch":
            raise ContractViolation("batch: envelope operation mismatch")
        children = (env.get("data") or {}).get("results")
        if not isinstance(children, list) or len(children) != len(calls):
            raise ContractViolation(
                "batch: results count != calls count "
                f"({len(children) if isinstance(children, list) else '?'})"
                " != {len(calls)})")
        out_envs = []
        for (op, _), child in zip(calls, children):
            child = self._validate_envelope(op, child)
            child["_partial"] = (rc == EXIT_PARTIAL) or not child["ok"]
            out_envs.append(child)
        return out_envs

    def _check_params(self, op: str, params: dict) -> None:
        # Fail fast on bound violations before spawning anything.
        d = params.get("direction")
        if d is not None and d not in ("in", "out", "both"):
            raise UsageError("direction must be in|out|both")
        for key, cap in (("depth", 3), ("limit", 1000)):
            v = params.get(key)
            if v is not None and (not isinstance(v, int) or v < 0 or v > cap):
                raise UsageError(f"{key} must be an int 0..{cap}")
        if "include_candidates" in params and not isinstance(
                params["include_candidates"], bool):
            raise UsageError("include_candidates must be bool")
        declared = self._ops[op]["params"]
        for k in params:
            if k not in declared:
                raise UsageError(f"{op}: unknown parameter {k!r}")
        for k, v in params.items():
            if v is None:
                continue
            decl = str(declared[k])
            if "int" in decl and not isinstance(v, int):
                raise UsageError(f"{op}.{k} must be int")
            if "string" in decl and not isinstance(v, str):
                raise UsageError(f"{op}.{k} must be string")

    # ------------------------------------------------------- typed helpers
    def capabilities(self):
        return self.call("capabilities")

    def list_entities(self, etype=None, limit=50, offset=0):
        p: dict[str, Any] = {"limit": limit, "offset": offset}
        if etype is not None:
            p["etype"] = etype
        return self.call("list_entities", p)

    def get_entity(self, entity_id: int):
        return self.call("get_entity", {"entity_id": int(entity_id)})

    def resolve_source_identifier(self, source_system: str, id_type: str,
                                  raw_value: str):
        return self.call("resolve_source_identifier", {
            "source_system": source_system, "id_type": id_type,
            "raw_value": raw_value})

    def search_documents(self, query: str, doc_type: str | None = None,
                         limit: int = 10):
        p: dict[str, Any] = {"query": query, "limit": int(limit)}
        if doc_type is not None:
            p["doc_type"] = doc_type
        return self.call("search_documents", p)

    def view_document(self, document_id: int | None = None,
                      doc_key: str | None = None):
        p: dict[str, Any] = {}
        if document_id is not None:
            p["document_id"] = int(document_id)
        if doc_key is not None:
            p["doc_key"] = doc_key
        return self.call("view_document", p)

    def view_candidates(self, entity_id: int | None = None,
                        rel_type: str | None = None, limit: int = 50):
        p: dict[str, Any] = {"limit": int(limit)}
        if entity_id is not None:
            p["entity_id"] = int(entity_id)
        if rel_type is not None:
            p["rel_type"] = rel_type
        return self.call("view_candidates", p)

    def traverse(self, entity_id: int, direction: str = "both",
                 rel_types: list[str] | None = None, depth: int = 1,
                 limit: int = 100, include_candidates: bool = False):
        p: dict[str, Any] = {"entity_id": int(entity_id),
                             "direction": direction, "depth": depth,
                             "limit": limit,
                             "include_candidates": include_candidates}
        if rel_types is not None:
            p["rel_types"] = rel_types
        return self.call("traverse", p)

    def evidence(self, evidence_id: int):
        return self.call("evidence", {"evidence_id": int(evidence_id)})

    def freshness(self):
        return self.call("freshness")

    def coverage(self):
        return self.call("coverage")

    def view_customer_orders(self, customer_id: str):
        return self.call("view_customer_orders", {"customer_id": customer_id})

    def view_product_inventory(self, part_no: str):
        return self.call("view_product_inventory", {"part_no": part_no})

    def view_supplier_orders(self, supplier_id: str):
        return self.call("view_supplier_orders", {"supplier_id": supplier_id})

    def view_order_invoice_trace(self, sales_order_no: str):
        return self.call("view_order_invoice_trace",
                         {"sales_order_no": sales_order_no})

    def view_order_total(self, sales_order_no: str):
        return self.call("view_order_total",
                         {"sales_order_no": sales_order_no})

    def view_unresolved_references(self, limit: int = 50):
        return self.call("view_unresolved_references", {"limit": limit})
