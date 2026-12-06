"""Configuration: paths, limits, scan options.

All persistent state lives inside the project directory (override with
EDDIE_HOME).  Nothing is ever written outside the project except to the
explicitly authorized *source* root, which is opened read-only.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path

APP_NAME = "eddie"


def project_root() -> Path:
    env = os.environ.get("EDDIE_HOME")
    if env:
        return Path(env).resolve()
    # package lives at <root>/eddie/config.py
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    p = project_root() / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def reports_dir() -> Path:
    p = project_root() / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_db_path() -> Path:
    return data_dir() / "eddie.db"


HASH_MODES = ("full", "headtail", "none")
INSPECT_LEVELS = ("none", "metadata", "sample")  # sample = bounded content sampling

SCAN_OPTIONS_HELP = (
    "EDDiE never scans outside the explicitly authorized --source path. "
    "Sources are opened read-only; all state is written to the project "
    "database. Sensitive findings are stored masked. Use --json for "
    "machine-readable output (for AI agents).")


@dataclass(slots=True)
class ScanOptions:
    """Resource-bounded scan/inspection options (all limits explicit)."""

    # traversal
    max_depth: int = 64
    max_files: int = 0                   # 0 = unlimited
    follow_symlink_dirs: bool = False  # only when target stays inside source root

    # hashing / duplicates
    hash_mode: str = "full"            # full | headtail | none
    hash_size_limit: int = 2 * 1024**3  # above this: switch to headtail
    headtail_chunk: int = 1024 * 1024   # bytes at each end for headtail

    # inspection
    inspect_level: str = "sample"      # none | metadata | sample
    sample_rows: int = 200             # tabular rows sampled
    sample_bytes: int = 262_148        # content text sampled per document
    zip_entry_cap: int = 2000          # max archive entries listed
    zip_decompress_cap: int = 256 * 1024**2  # max decompressed bytes read
    doc_text_cap: int = 2 * 1024**2    # max document text chars extracted
    json_parse_limit: int = 64 * 1024**2     # parse JSON files up to this size
    sqlite_count_cap: int = 50         # max tables with row counts
    max_header_read: int = 16 * 1024   # bytes read for type identification

    # execution
    max_workers: int = 4               # bounded IO concurrency
    db_batch_size: int = 1000
    progress_every: int = 500          # files between progress reports
    progress_seconds: float = 5.0

    # relationship discovery resource budgets (EDD-019); merged over
    # entities.REL_DEFAULTS — see entity/relationship docs
    rel_limits: dict = field(default_factory=dict)

    def validate(self) -> list[str]:
        errs = []
        if self.hash_mode not in HASH_MODES:
            errs.append(f"hash_mode must be one of {HASH_MODES}")
        if self.inspect_level not in INSPECT_LEVELS:
            errs.append(f"inspect_level must be one of {INSPECT_LEVELS}")
        for name in ("max_depth", "sample_rows", "max_workers", "db_batch_size"):
            if getattr(self, name) < 1:
                errs.append(f"{name} must be >= 1")
        return errs

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, s: str) -> "ScanOptions":
        d = json.loads(s)
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


REPORT_SCHEMA_VERSION = 1  # EDD-027: report freshness dependency

def stage_policy_hash(stage: str, opt: ScanOptions | None = None,
                      extra: dict | None = None) -> str:
    """Fingerprint of the ANALYSIS POLICY that produced a stage's current
    results (EDD-020: --resume must not reuse results computed under a
    different protection policy, detector version, schema or option set).
    Cheap, deterministic, contains no source data and no key material."""
    import hashlib
    from .sensitive import PROTECTION_VERSION          # lazy: cycle-safe
    from .db import SCHEMA_VERSION
    payload = {
        "stage": stage,
        "protection_version": PROTECTION_VERSION,
        "schema_version": SCHEMA_VERSION,
    }
    if opt is not None:
        payload["opts"] = {
            k: (asdict(opt)[k] if k != "rel_limits"
                else sorted((asdict(opt)[k] or {}).items()))
            for k in ("inspect_level", "hash_mode", "sample_rows",
                      "sample_bytes", "follow_symlink_dirs",
                      "rel_limits")
        }
    if extra:
        payload["extra"] = extra
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
