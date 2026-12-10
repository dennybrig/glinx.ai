"""SOPHiE persistent knowledge store (SQLite, schema version 1).

Logical model kept separate from physical storage through this module's
interface (assignment SOP-007): callers use helpers, never raw SQL strings,
except through the allowlisted query layer. Transactional generation
publication (SOP-009): stage runs write generation N+1 and flip the current
pointer atomically; injected failures roll back completely.

Tables (v1):
  meta(key,value)                      -- incl. current_gen:<stage>, schema_version
  enterprise / source / source_snapshot
  dataset(rel_path, sha256, status)    -- file-level snapshot identity
  ingestion_run / stage_run / coverage / error_log
  extracted_record                     -- per-record extraction evidence
  entity / entity_alias                -- canonical identity (reversible decisions)
  fact                                 -- entity attributes, current|superseded, bitemporal-ready
  relationship                         -- verified|candidate|conflicted|rejected
  evidence                             -- record locators + content hashes
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from .governed import SCHEMA_V14, SCHEMA_V15

SCHEMA_VERSION = 15

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS enterprise (
  id TEXT PRIMARY KEY, name TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS source (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL REFERENCES enterprise(id),
  system TEXT NOT NULL, description TEXT,
  UNIQUE(enterprise_id, system));

CREATE TABLE IF NOT EXISTS source_snapshot (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('full','partial')),
  eddie_scan_id INTEGER, inventory_revision INTEGER,
  discovery_status TEXT NOT NULL,          -- completed | partial (never 'complete' beyond input truth)
  unresolved_errors INTEGER NOT NULL DEFAULT 0,
  report_path TEXT, corpus_digest TEXT, taken_at TEXT,
  UNIQUE(enterprise_id, eddie_scan_id, corpus_digest));

CREATE TABLE IF NOT EXISTS dataset (
  id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(id),
  rel_path TEXT NOT NULL, detected_type TEXT, sha256 TEXT NOT NULL,
  size INTEGER, status TEXT NOT NULL,      -- ok | error | unsupported | deferred
  error_type TEXT, notes_json TEXT,
  UNIQUE(snapshot_id, rel_path));

CREATE TABLE IF NOT EXISTS ingestion_run (
  id INTEGER PRIMARY KEY, snapshot_id INTEGER, started_at TEXT, finished_at TEXT,
  status TEXT, stats_json TEXT, coverage TEXT);

CREATE TABLE IF NOT EXISTS stage_run (
  id INTEGER PRIMARY KEY, run_id INTEGER, stage TEXT NOT NULL, generation INTEGER,
  status TEXT, disposition TEXT,           -- ran | skipped | failed
  analytical_outcome TEXT,                 -- completed | completed_partial | failed
  stats_json TEXT, started_at TEXT, finished_at TEXT);

CREATE TABLE IF NOT EXISTS coverage (
  id INTEGER PRIMARY KEY, run_id INTEGER, stage TEXT, dataset_id INTEGER,
  status TEXT,                             -- complete | partial | failed | unsupported
  observed INTEGER DEFAULT 0, extracted INTEGER DEFAULT 0,
  rejected INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0,
  structural INTEGER DEFAULT 0,            -- header rows: read, not records
  reasons_json TEXT, duration_seconds REAL, method TEXT, method_version TEXT);

CREATE TABLE IF NOT EXISTS error_log (
  enterprise_id TEXT,
  id INTEGER PRIMARY KEY, run_id INTEGER, stage TEXT, rel_path TEXT, record_no INTEGER,
  error_type TEXT, message TEXT, created_at TEXT);   -- messages must be sanitized

CREATE TABLE IF NOT EXISTS extracted_record (
  id INTEGER PRIMARY KEY, dataset_id INTEGER NOT NULL, run_id INTEGER,
  record_no INTEGER NOT NULL, sheet TEXT, locator TEXT,
  row_hash TEXT NOT NULL, payload_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('ok','rejected','skipped')),
  reason TEXT,
  UNIQUE(dataset_id, sheet, record_no));

CREATE TABLE IF NOT EXISTS entity (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL,
  etype TEXT NOT NULL, canonical_key TEXT NOT NULL,
  display_name TEXT, status TEXT NOT NULL DEFAULT 'active',  -- active|merged_into|revoked
  merged_into INTEGER REFERENCES entity(id),
  created_run INTEGER, first_seen TEXT, updated_at TEXT,
  UNIQUE(enterprise_id, etype, canonical_key));

CREATE TABLE IF NOT EXISTS entity_alias (
  id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entity(id),
  enterprise_id TEXT NOT NULL,
  source_system TEXT NOT NULL, id_type TEXT NOT NULL,
  raw_value TEXT NOT NULL, normalized_value TEXT NOT NULL,
  decision TEXT NOT NULL,                  -- confirmed|candidate|rejected|conflicted
  method TEXT, evidence_id INTEGER, created_at TEXT, revoked_at TEXT,
  revoked_by INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS ux_entity_key
  ON entity(enterprise_id, etype, canonical_key);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alias_active
  ON entity_alias(enterprise_id, source_system, id_type, normalized_value)
  WHERE revoked_at IS NULL AND decision='confirmed';

CREATE TABLE IF NOT EXISTS entity_candidate (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL,
  entity_a INTEGER NOT NULL REFERENCES entity(id), entity_b INTEGER NOT NULL REFERENCES entity(id),
  basis TEXT NOT NULL, score REAL, evidence_id INTEGER,
  status TEXT NOT NULL DEFAULT 'candidate',   -- candidate|confirmed|rejected
  created_at TEXT, decided_at TEXT, decided_by TEXT,
  UNIQUE(entity_a, entity_b, basis));

CREATE TABLE IF NOT EXISTS fact (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL,
  entity_id INTEGER NOT NULL REFERENCES entity(id),
  attr TEXT NOT NULL, value_json TEXT, value_type TEXT, unit TEXT,
  currency TEXT, transform TEXT,            -- provenance: rule applied
  value_status TEXT,                       -- null|empty|zero|value|missing|invalid (preserved)
  status TEXT NOT NULL DEFAULT 'current',  -- current|superseded|retracted
  supersedes_id INTEGER REFERENCES fact(id),
  generation INTEGER NOT NULL,
  provenance_id INTEGER, effective_from TEXT, effective_to TEXT,  -- NULL = unknown
  observed_at TEXT,
  acl TEXT DEFAULT 'internal');
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_current
  ON fact(entity_id, attr) WHERE status='current';

CREATE TABLE IF NOT EXISTS relationship (
  id INTEGER PRIMARY KEY, enterprise_id TEXT NOT NULL,
  rel_type TEXT NOT NULL, src_entity INTEGER NOT NULL REFERENCES entity(id),
  dst_entity INTEGER NOT NULL REFERENCES entity(id),
  status TEXT NOT NULL,                    -- verified|candidate|conflicted|rejected|superseded
  method TEXT NOT NULL, score REAL,
  generation INTEGER NOT NULL,
  evidence_id INTEGER REFERENCES evidence(id),
  dataset_ref TEXT, record_ref TEXT,
  acl TEXT DEFAULT 'internal',
  created_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ux_rel_active
  ON relationship(enterprise_id, rel_type, src_entity, dst_entity)
  WHERE status IN ('verified','candidate');
CREATE INDEX IF NOT EXISTS ix_rel_generation ON relationship(generation);
-- CD-07 performance: inbound traversals (dst_entity=?) and the business
-- views previously FULL-SCANNED relationship because ux_rel_active leads
-- with src_entity. EXPLAIN QUERY PLAN showed 'SCAN r' before these two
-- indexes (invisible at 2.2k rows, pathological at enterprise scale).
CREATE INDEX IF NOT EXISTS ix_rel_dst ON relationship(enterprise_id,
  dst_entity, status);
CREATE INDEX IF NOT EXISTS ix_rel_src ON relationship(enterprise_id,
  src_entity, status);

CREATE TABLE IF NOT EXISTS evidence (
  id INTEGER PRIMARY KEY,
  dataset_id INTEGER, rel_path TEXT, sheet TEXT, record_no INTEGER, locator TEXT,
  content_sha256 TEXT, extraction_version TEXT,
  normalization_rule TEXT, method TEXT,
  observed_at TEXT, quality TEXT,          -- source_record | derived
  authorization TEXT DEFAULT 'internal',
  detail_json TEXT);

CREATE TABLE IF NOT EXISTS ontology (
  id INTEGER PRIMARY KEY, name TEXT, version TEXT, digest TEXT, loaded_at TEXT,
  path TEXT, UNIQUE(name, version));

CREATE TABLE IF NOT EXISTS knowledge_generation (
  id INTEGER PRIMARY KEY, stage TEXT NOT NULL, generation INTEGER NOT NULL,
  status TEXT NOT NULL,                     -- building | committed | abandoned
  started_at TEXT, committed_at TEXT, stats_json TEXT,
  UNIQUE(stage, generation));

-- CD2-02 unstructured document layer -------------------------------------------------
-- Documents are versioned by content hash; superseded versions and their
-- passages are retained (historical provenance). status:
--   current     the version currently backed by source
--   superseded  replaced by a newer content hash
--   missing     absent from a --full re-ingest (NOT deleted; a partial
--               export never proves deletion)
CREATE TABLE IF NOT EXISTS document (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  doc_key TEXT NOT NULL,                    -- path relative to ingest root
  version INTEGER NOT NULL DEFAULT 1,
  doc_type TEXT NOT NULL,                   -- txt|md|html|eml|json
  mime TEXT, title TEXT, bytes INTEGER,
  content_sha256 TEXT NOT NULL,
  src_created TEXT, src_modified TEXT,
  ingested_at TEXT NOT NULL,
  extractor TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'current',   -- current|superseded|missing
  meta_json TEXT,
  limitations TEXT,
  UNIQUE(enterprise_id, doc_key, version));
CREATE INDEX IF NOT EXISTS ix_document_ent
  ON document(enterprise_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_document_current
  ON document(enterprise_id, doc_key) WHERE status='current';

CREATE TABLE IF NOT EXISTS doc_passage (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES document(id),
  enterprise_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  kind TEXT NOT NULL,          -- header|paragraph|email_header|email_body|json_node
  section_path TEXT,
  start_char INTEGER, end_char INTEGER,
  text TEXT NOT NULL, text_sha256 TEXT NOT NULL,
  UNIQUE(document_id, ordinal));
CREATE INDEX IF NOT EXISTS ix_passage_ent ON doc_passage(enterprise_id);

-- Lexical retrieval (FTS5, porter stemming, unicode61). This is an INDEX,
-- fully rebuildable from doc_passage; never a source of truth.
CREATE VIRTUAL TABLE IF NOT EXISTS passage_fts USING fts5(
  passage_id UNINDEXED, enterprise_id UNINDEXED, document_id UNINDEXED,
  text, tokenize='porter unicode61');
"""

SCHEMA_V2 = """
-- Dense vector layer (CD-002 §7). Stores provider OUTPUT, never truth:
-- every row binds (passage, provider@version, text_sha256 at embed time)
-- so stale embeddings are detectable, and `semantic=0` marks providers
-- whose vectors are NOT semantic (structural stubs for interface tests).
CREATE TABLE IF NOT EXISTS passage_embedding (
  passage_id     INTEGER NOT NULL REFERENCES doc_passage(id),
  enterprise_id  TEXT NOT NULL,
  provider       TEXT NOT NULL,          -- provider@version id string
  model          TEXT NOT NULL,          -- model id or 'nonsemantic-stub'
  dim            INTEGER NOT NULL,
  vector         BLOB NOT NULL,          -- float32 little-endian, dim*4 bytes
  text_sha256    TEXT NOT NULL,          -- passage hash AT EMBED TIME
  embedded_at    TEXT NOT NULL,
  semantic       INTEGER NOT NULL DEFAULT 0,  -- 0 = NOT semantic (stub)
  PRIMARY KEY (passage_id, provider));
CREATE INDEX IF NOT EXISTS ix_embedding_ent
  ON passage_embedding(enterprise_id, provider);
"""

SCHEMA_V3 = """
-- Evidence-weighted conflict management (CD3-004). Every (entity,attr)
-- key whose usable assertions disagreed gets ONE resolution row per
-- generation: the selected value, whether a configured rule actually
-- decided it (resolved=0 means only source-order fell back — the
-- conflict is OPEN), and the full machine-readable rationale with every
-- competing claim and its provenance. Losing claims also persist as
-- status='conflicted' fact rows; nothing is silently reconciled.
CREATE TABLE IF NOT EXISTS conflict_resolution (
  id                 INTEGER PRIMARY KEY,
  enterprise_id      TEXT NOT NULL,
  entity_id          INTEGER NOT NULL REFERENCES entity(id),
  attr               TEXT NOT NULL,
  winner_value_json  TEXT NOT NULL,
  winner_evidence_id INTEGER,
  resolved           INTEGER NOT NULL,
  rationale_json     TEXT NOT NULL,
  policy_digest      TEXT NOT NULL,
  generation         INTEGER NOT NULL,
  created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conflictres_scope
  ON conflict_resolution(enterprise_id, entity_id, generation);
"""

SCHEMA_V4 = """
-- Candidate relationship lifecycle (CD3-006/CD3-08). Append-only
-- review ledger: every candidate gets 'proposed'; every human decision
-- (confirmed|rejected|reopened) and every system action
-- (identity_match promotion, re_proposed suppression) is a row. A
-- decision is NEVER made by editing the relationship row alone: the
-- ledger is the audit trail. Rejected candidates are never silently
-- resurrected by later builds — renewed supporting evidence appends
-- 're_proposed' and waits for a human.
CREATE TABLE IF NOT EXISTS candidate_review (
  id               INTEGER PRIMARY KEY,
  enterprise_id    TEXT NOT NULL,
  relationship_id  INTEGER NOT NULL REFERENCES relationship(id),
  action           TEXT NOT NULL,  -- proposed|confirmed|rejected|reopened|re_proposed
  actor            TEXT NOT NULL,  -- system:knowledge_builder | system:identity_match | human:<name>
  reason           TEXT,
  generation       INTEGER,
  created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_candrev_rel
  ON candidate_review(relationship_id);
CREATE INDEX IF NOT EXISTS ix_candrev_scope
  ON candidate_review(enterprise_id, action);
"""

SCHEMA_V5 = """
-- CD4-003: enterprise source registry. The durable answer to 'which
-- information sources exist, who owns them, how much do we trust them,
-- and when did we last see them'. Registration is an accountable act
-- (registered_by mandatory); every change is an append-only audit row.
-- The registry is the foundation for CD4-004 synchronization: sync
-- only ever operates on REGISTERED sources.
CREATE TABLE IF NOT EXISTS source_registration (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL REFERENCES enterprise(id),
  source_key TEXT NOT NULL,          -- stable human-assigned identity
  name TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK (source_type IN (
    'filesystem_export','csv_dataset','spreadsheet','sqlite_database',
    'email_archive','document_repository','erp_export','crm_export',
    'database_live','api_live')),
  business_function TEXT,            -- e.g. sales|purchasing|inventory|quality|documents
  data_owner TEXT,                   -- accountable role/team (label, not credential)
  responsible_department TEXT,
  refresh_frequency TEXT,            -- e.g. daily|weekly|monthly|on_change|ad_hoc
  access_scope TEXT NOT NULL DEFAULT 'local_synthetic',
  authority INTEGER NOT NULL DEFAULT 50 CHECK (authority BETWEEN 0 AND 100),
  coverage_from TEXT,                -- earliest business date evidence exists for
  coverage_to TEXT,                  -- latest business date evidence exists for
  last_observed_at TEXT,             -- last successful discovery observation
  last_sync_at TEXT,                 -- last successful synchronization (CD4-004)
  availability TEXT NOT NULL DEFAULT 'unknown'
    CHECK (availability IN ('available','unavailable','unknown','deprecated')),
  schema_version TEXT,               -- source-side schema label (opaque here)
  dq_indicators_json TEXT,           -- latest data-quality summary (CD4-006 fills)
  limitations_json TEXT,             -- declared known limitations (list)
  status TEXT NOT NULL DEFAULT 'registered'
    CHECK (status IN ('registered','active','suspended','retired')),
  version INTEGER NOT NULL DEFAULT 1,
  registered_by TEXT NOT NULL,
  registered_at TEXT NOT NULL,
  updated_at TEXT,
  UNIQUE(enterprise_id, source_key)
);
CREATE INDEX IF NOT EXISTS ix_sourcereg_ent
  ON source_registration(enterprise_id, status);
CREATE TABLE IF NOT EXISTS source_registry_audit (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  action TEXT NOT NULL,   -- registered|updated|status_changed|observed|synced
  actor TEXT NOT NULL,
  detail_json TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sourcereg_audit
  ON source_registry_audit(enterprise_id, source_key);
"""

SCHEMA_V6 = """
-- CD4-004: knowledge synchronization. Deliveries are the unit of sync:
-- an ordered (seq), identified (delivery_id), typed (full|partial)
-- handoff of files for ONE registered source. The ledger makes sync
-- idempotent (duplicate delivery_id -> replay, never re-apply),
-- order-aware (seq must advance), and honest about what actually
-- changed (digests vs last observed state). sync_file_state is the
-- engine's mirror of 'what the source last delivered per file'.
CREATE TABLE IF NOT EXISTS sync_delivery (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  delivery_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('full','partial')),
  status TEXT NOT NULL CHECK (status IN
    ('planned','no_change','applied','failed','rejected')),
  plan_json TEXT,
  report_json TEXT,
  generation INTEGER,
  error TEXT,
  created_at TEXT NOT NULL,
  completed_at TEXT,
  UNIQUE(enterprise_id, source_key, delivery_id)
);
CREATE TABLE IF NOT EXISTS sync_file_state (
  enterprise_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  rel_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  size INTEGER,
  status TEXT NOT NULL CHECK (status IN ('present','absent')),
  first_delivery_id TEXT,
  last_delivery_id TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(enterprise_id, source_key, rel_path)
);
"""

SCHEMA_V7 = """
-- CD4-005: dependency-aware maintenance. Invalidation is an auditable
-- EVENT, never a silent deletion: every conservative invalidation
-- records what changed, what the closure touched, and against which
-- generation it was decided.
CREATE TABLE IF NOT EXISTS invalidation_event (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  cause TEXT NOT NULL,
  paths_json TEXT NOT NULL,
  detail_json TEXT NOT NULL,
  generation INTEGER NOT NULL,
  actor TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_invalgen
  ON invalidation_event(enterprise_id, generation);
"""

SCHEMA_V8 = """
-- CD4-006: data-quality intelligence. dq_rule is the runtime view of
-- the (code-versioned) rule registry where a fabric can enable/disable
-- rules; dq_finding is append-oriented evidence with explicit human
-- resolution status. Findings NEVER mutate source data.
CREATE TABLE IF NOT EXISTS dq_rule (
  rule_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  description TEXT NOT NULL,
  params_json TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(rule_id, version)
);
CREATE TABLE IF NOT EXISTS dq_finding (
  finding_id TEXT PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  rule_version INTEGER NOT NULL,
  source_dataset TEXT,
  record_ref TEXT,
  severity TEXT NOT NULL CHECK (severity IN
    ('info','low','medium','high')),
  evidence_json TEXT NOT NULL,
  generation INTEGER NOT NULL,
  detected_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN
    ('open','acknowledged','resolved','dismissed')),
  resolution_note TEXT,
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_dqfind
  ON dq_finding(enterprise_id, status, severity);
"""

SCHEMA_V9 = """
-- CD4-008: reusable analytical workflows. Definitions are versioned
-- and declarative (plans reference allowlisted ops only — no code);
-- runs are immutable, generation-stamped results. A workflow stays
-- valid while its runs age.
CREATE TABLE IF NOT EXISTS workflow_def (
  enterprise_id TEXT NOT NULL,
  workflow_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  name TEXT NOT NULL,
  objective TEXT NOT NULL,
  purpose TEXT,
  params_schema_json TEXT NOT NULL,
  plan_json TEXT NOT NULL,
  coverage_requirements_json TEXT NOT NULL,
  metric_definitions_json TEXT NOT NULL,
  evidence_requirements_json TEXT NOT NULL,
  known_limitations_json TEXT NOT NULL,
  resource_limits_json TEXT NOT NULL,
  authorization_note TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN
    ('draft','active','retired')),
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(enterprise_id, workflow_id, version)
);
CREATE TABLE IF NOT EXISTS workflow_run (
  id INTEGER PRIMARY KEY,
  enterprise_id TEXT NOT NULL,
  workflow_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  params_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN
    ('running','completed','partial','failed')),
  generation INTEGER NOT NULL,
  triggered_by TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  result_json TEXT,
  evidence_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_wfrun
  ON workflow_run(enterprise_id, workflow_id, id);
"""

SCHEMA_V10 = """
-- CD4-009: point-in-time knowledge state requires retraction timing;
-- value-supersession timing already exists (new row's generation),
-- absence-retraction now records the generation that retracted.
ALTER TABLE fact ADD COLUMN retracted_at_generation INTEGER;
ALTER TABLE relationship ADD COLUMN retracted_at_generation INTEGER;
"""

SCHEMA_V11 = """
-- CD4-010: governed organizational memory. DISTINCT from raw facts,
-- conversation history, unverified user statements and model output:
-- an entry becomes authoritative ONLY through an explicit,
-- attributable human approval (synthetic identity fixtures this
-- cycle; no production authentication exists — disclosed).
CREATE TABLE IF NOT EXISTS org_memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  enterprise_id TEXT NOT NULL REFERENCES enterprise(id),
  kind TEXT NOT NULL CHECK (kind IN ('business_definition',
       'methodology','source_authority_policy','confirmed_relationship',
       'conflict_decision','procedure','workflow_reference',
       'investigation_record','documented_limitation')),
  key TEXT NOT NULL,                -- stable logical identity
  version INTEGER NOT NULL DEFAULT 1,
  title TEXT NOT NULL,
  body_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('proposed','approved',
       'rejected','superseded')),
  evidence_json TEXT,               -- JSON array of evidence refs
  proposed_by TEXT NOT NULL,
  approved_by TEXT,                 -- mandatory for status approved
  decided_at TEXT,
  supersedes_id INTEGER REFERENCES org_memory(id),
  created_at TEXT NOT NULL,
  UNIQUE (enterprise_id, kind, key, version)
);
CREATE INDEX IF NOT EXISTS ix_om_live
  ON org_memory(enterprise_id, kind, key) WHERE
  status='approved';
CREATE TABLE IF NOT EXISTS org_memory_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  enterprise_id TEXT NOT NULL,
  memory_id INTEGER NOT NULL,
  action TEXT NOT NULL,             -- propose|approve|reject|supersede
  actor TEXT NOT NULL,
  detail TEXT
);
-- CD4-011: structured operational events (no credentials, no source
-- values, no conversation content — kind+ids+bounded detail only).
CREATE TABLE IF NOT EXISTS op_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  enterprise_id TEXT,
  engine TEXT NOT NULL,             -- eddie|sophie|eva
  kind TEXT NOT NULL,
  detail_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_opev ON op_event(enterprise_id, kind, id);
"""

SCHEMA_V12 = """
-- CD5-008: EXACT evidence-dependency lineage PILOT, bounded to the
-- document -> document-version -> passage -> evidence -> analytical
-- operation -> artifact -> cached-answer chain. Everything outside
-- this chain keeps the CONSERVATIVE invalidation closure
-- (dependencies.impact). Correctness rule: an artifact is valid only
-- while every recorded dependency is verified against current rows
-- (same document row, status current, identical content hash; same
-- passage text hash). Unknown or unverifiable means STALE — never
-- assume. Staleness is recorded, never destructive: artifacts,
-- dependencies and answers keep full history.
CREATE TABLE IF NOT EXISTS lineage_artifact (
  id TEXT PRIMARY KEY,
  enterprise_id TEXT NOT NULL REFERENCES enterprise(id),
  op TEXT NOT NULL,                    -- analytical operation id
  params_json TEXT NOT NULL,
  artifact_version INTEGER NOT NULL DEFAULT 1,
  knowledge_generation INTEGER NOT NULL,
  authscope TEXT NOT NULL,             -- authorization scope it was
                                       -- computed under (never widened)
  status TEXT NOT NULL DEFAULT 'valid'
    CHECK (status IN ('valid','stale','superseded')),
  created_at TEXT NOT NULL,
  stale_at TEXT,
  stale_reason TEXT
);
CREATE TABLE IF NOT EXISTS lineage_dependency (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  artifact_id TEXT NOT NULL REFERENCES lineage_artifact(id),
  enterprise_id TEXT NOT NULL,
  dep_type TEXT NOT NULL CHECK (dep_type IN
    ('document_version','passage')),
  document_id INTEGER,                 -- pinned document ROW id (version)
  doc_key TEXT,
  passage_id INTEGER,
  content_sha256 TEXT NOT NULL,        -- exact bytes the op read
  knowledge_generation INTEGER NOT NULL,
  authscope TEXT NOT NULL,
  valid INTEGER NOT NULL DEFAULT 1,
  invalidated_at TEXT,
  invalidation_reason TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ldep_doc
  ON lineage_dependency(enterprise_id, document_id, valid);
CREATE INDEX IF NOT EXISTS ix_ldep_art
  ON lineage_dependency(artifact_id);
CREATE TABLE IF NOT EXISTS lineage_answer (
  id TEXT PRIMARY KEY,
  artifact_id TEXT NOT NULL REFERENCES lineage_artifact(id),
  enterprise_id TEXT NOT NULL,
  account TEXT NOT NULL,               -- owner identity; reuse is
                                       -- never cross-account
  question TEXT NOT NULL,
  question_sig TEXT NOT NULL,
  answer_json TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  knowledge_generation INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'fresh'
    CHECK (status IN ('fresh','stale','superseded')),
  created_at TEXT NOT NULL,
  stale_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_lans_q
  ON lineage_answer(enterprise_id, account, question_sig, status);
"""

SCHEMA_V13 = """
-- CD5-009: foundational authentication for the LOCAL SYNTHETIC
-- application only (NOT production identity management; no SSO/OIDC;
-- disclosed limits live in the report). No default accounts and no
-- default passwords exist: an account exists only after explicit
-- operator initialization. Plaintext passwords and session tokens are
-- NEVER stored: passwords use scrypt with per-user cryptographic salt
-- (parameters recorded per row for future upgrades); sessions store
-- only sha256(token) — the plaintext token is shown exactly once at
-- issuance. Every authentication outcome is audit-logged; credentials
-- themselves never enter the audit detail.
CREATE TABLE IF NOT EXISTS app_user (
  id TEXT PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('active','disabled')),
  pw_alg TEXT NOT NULL,               -- 'scrypt'
  pw_salt_hex TEXT NOT NULL,
  pw_hash_hex TEXT NOT NULL,
  pw_params_json TEXT NOT NULL,       -- {n,r,p,dklen}
  created_at TEXT NOT NULL,
  password_changed_at TEXT,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT                   -- ISO; login refused while future
);
CREATE TABLE IF NOT EXISTS app_membership (
  user_id TEXT NOT NULL REFERENCES app_user(id),
  enterprise_id TEXT NOT NULL REFERENCES enterprise(id),
  role TEXT NOT NULL CHECK (role IN ('enterprise_admin','data_steward',
       'business_analyst','read_only_viewer','auditor')),
  status TEXT NOT NULL DEFAULT 'active'
       CHECK (status IN ('active','revoked')),
  granted_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, enterprise_id)
);
CREATE TABLE IF NOT EXISTS app_session (
  token_hash TEXT PRIMARY KEY,        -- sha256(token) hex, NEVER token
  user_id TEXT NOT NULL REFERENCES app_user(id),
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT,
  revoke_reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_appsess_user
  ON app_session(user_id, revoked_at);
CREATE TABLE IF NOT EXISTS auth_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  user_id TEXT,
  username TEXT,
  kind TEXT NOT NULL,
  detail_json TEXT
);
"""

SCHEMA = (SCHEMA_V1 + SCHEMA_V2 + SCHEMA_V3 + SCHEMA_V4 + SCHEMA_V5 +
          SCHEMA_V6 + SCHEMA_V7 + SCHEMA_V8 + SCHEMA_V9 + SCHEMA_V10 +
          SCHEMA_V11 + SCHEMA_V12 + SCHEMA_V13 + SCHEMA_V14 + SCHEMA_V15)

# Incremental migrations for EXISTING databases (a full SCHEMA script is
# never replayed blindly: v1 databases must gain v2 objects in place).
# MIGRATIONS is keyed by the SOURCE version it upgrades FROM.
MIGRATIONS = {1: SCHEMA_V2, 2: SCHEMA_V3, 3: SCHEMA_V4, 4: SCHEMA_V5,
              5: SCHEMA_V6, 6: SCHEMA_V7, 7: SCHEMA_V8, 8: SCHEMA_V9,
              9: SCHEMA_V10, 10: SCHEMA_V11, 11: SCHEMA_V12,
              12: SCHEMA_V13, 13: SCHEMA_V14, 14: SCHEMA_V15}


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.execute("PRAGMA journal_mode=DELETE")   # plain journal; auditable
        self._init()

    def _init(self):
        cur = self.con.execute("PRAGMA user_version")
        v = cur.fetchone()[0]
        if v == 0:
            with self.con:
                self.con.executescript(SCHEMA)
                self.con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                self.set_meta("schema_version", str(SCHEMA_VERSION))
        elif v > SCHEMA_VERSION:
            self.con.close()  # do not leak the handle on the reject path
            raise RuntimeError(f"database schema v{v} newer than software v{SCHEMA_VERSION}")
        else:
            # incremental migrations for EXISTING databases: apply each
            # step in order (IF-NOT-EXISTS objects; data never rewritten).
            # MIGRATIONS is keyed by the SOURCE version it upgrades FROM.
            for src in range(v, SCHEMA_VERSION):
                with self.con:
                    self.con.executescript(MIGRATIONS[src])
                    self.con.execute(f"PRAGMA user_version={src + 1}")
                self.set_meta("schema_version", str(src + 1))

    # ---- meta / generations -------------------------------------------------
    def set_meta(self, key: str, value):
        with self.con:
            self.con.execute("INSERT INTO meta(key,value) VALUES(?,?)"
                             " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (key, str(value)))

    def get_meta(self, key: str, default=None):
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def begin_generation(self, stage: str) -> int:
        cur = self.con.execute(
            "SELECT COALESCE(MAX(generation),0)+1 g FROM knowledge_generation WHERE stage=?",
            (stage,))
        g = cur.fetchone()["g"]
        with self.con:
            self.con.execute(
                "INSERT INTO knowledge_generation(stage,generation,status,started_at)"
                " VALUES(?,?, 'building', datetime('now'))", (stage, g))
        return g

    def commit_generation(self, stage: str, generation: int, stats: dict | None = None):
        with self.con:
            self.con.execute(
                "UPDATE knowledge_generation SET status='committed', committed_at=datetime('now'),"
                " stats_json=? WHERE stage=? AND generation=?",
                (json.dumps(stats or {}), stage, generation))
            self.set_meta(f"current_gen:{stage}", generation)

    def abandon_generation(self, stage: str, generation: int):
        with self.con:
            self.con.execute(
                "UPDATE knowledge_generation SET status='abandoned' WHERE stage=? AND generation=?",
                (stage, generation))

    def current_generation(self, stage: str) -> int | None:
        v = self.get_meta(f"current_gen:{stage}")
        return int(v) if v is not None else None

    # ---- fault injection (SOP-009 recovery tests) ---------------------------
    def fault(self, point: str):
        env = os.environ.get("SOPHIE_FAULT_AT", "")
        if env and env == point:
            raise RuntimeError(f"injected fault at {point}")

    def close(self):
        self.con.close()

    # ---- convenience --------------------------------------------------------
    def now(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z")
