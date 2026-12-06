"""EDDiE → SOPHiE discovery contract (schema/eddie_sophie_contract_v1.json).

Validates an EDDiE report JSON against the public contract and produces a
DiscoverySnapshot: normalized identity + coverage + advisory observations.
Never trusts candidate relationships as knowledge (contract hard rule).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "schema" / "eddie_sophie_contract_v1.json"


class ContractError(Exception):
    def __init__(self, violations: list[str]):
        self.violations = violations
        super().__init__("; ".join(violations))


def _dig(obj: Any, dotted: str):
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _ver_tuple(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (-1,)


@dataclass
class DiscoverySnapshot:
    """What SOPHiE legitimately knows from one EDDiE discovery artifact."""
    enterprise_id: str
    eddie_version: str
    scan_id: int | None
    inventory_revision: int | None
    analytical_generations: dict
    inspection: dict
    source_root: str
    discovery_status: str            # completed | partial
    unresolved_errors: int
    summary: dict
    spreadsheets: list = field(default_factory=list)   # observed column metadata
    databases: list = field(default_factory=list)
    candidate_relationships: list = field(default_factory=list)  # CANDIDATE class only
    sensitive_info: dict = field(default_factory=dict)
    ingestion_recommendations: list = field(default_factory=list)  # advisory order
    inaccessible: list = field(default_factory=list)
    unsupported_formats: list = field(default_factory=list)
    duplicates: dict = field(default_factory=dict)
    eddie_limitations: list = field(default_factory=list)
    report_path: str = ""

    @property
    def coverage(self) -> str:
        return self.discovery_status


def validate_report(report: dict, contract: dict | None = None) -> list[str]:
    """Return list of contract violations ([] = valid)."""
    contract = contract or load_contract()
    v: list[str] = []
    if report.get("product") != "EDDiE":
        v.append("product != 'EDDiE'")
        return v
    pv = report.get("product_version")
    if not pv or _ver_tuple(pv) < _ver_tuple(contract["eddie_report_min_version"]):
        v.append(f"product_version {pv!r} < minimum {contract['eddie_report_min_version']}")
    for dotted in contract["report_bindings"]["required"]:
        if _dig(report, dotted) is None:
            v.append(f"missing required field {dotted!r}")
    st = _dig(report, "scan.status")
    if st is not None and st not in ("completed", "partial"):
        v.append(f"scan.status {st!r} not importable (accepts completed|partial)")
    return v


def load_contract(path: Path | None = None) -> dict:
    return json.loads((path or CONTRACT_PATH).read_text(encoding="utf-8"))


def load_snapshot(report_path: Path, enterprise_id: str) -> DiscoverySnapshot:
    """Load and contract-validate one EDDiE report JSON."""
    raw = json.loads(Path(report_path).read_text(encoding="utf-8"))
    report = raw.get("report", raw)
    violations = validate_report(report)
    if violations:
        raise ContractError(violations)
    sec = report.get("sections", {})

    def items(name: str) -> list:
        s = sec.get(name) or {}
        return s.get("items") or ([] if isinstance(s, dict) else [])

    scan = report["scan"]
    prov = report["provenance"]
    summ = report.get("summary") or {}
    partial = (scan.get("status") == "partial"
               or bool(summ.get("pipeline_partial"))
               or int(prov.get("unresolved_errors") or 0) > 0)
    return DiscoverySnapshot(
        enterprise_id=enterprise_id,
        eddie_version=report["product_version"],
        scan_id=scan.get("scan_id"),
        inventory_revision=prov.get("inventory_revision"),
        analytical_generations=prov.get("analytical_generations") or {},
        inspection=prov.get("inspection") or {},
        source_root=scan.get("source_root", ""),
        discovery_status="partial" if partial else "completed",
        unresolved_errors=int(prov.get("unresolved_errors") or 0),
        summary=summ,
        spreadsheets=items("spreadsheets"),
        databases=items("databases"),
        candidate_relationships=items("relationships"),
        sensitive_info=sec.get("sensitive_information") or {},
        ingestion_recommendations=items("ingestion_recommendations"),
        inaccessible=items("inaccessible_files"),
        unsupported_formats=items("unsupported_formats"),
        duplicates=sec.get("duplicates") or {},
        eddie_limitations=report.get("limitations") or [],
        report_path=str(report_path),
    )
