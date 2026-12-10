"""Additive v14 schema for source-scoped, immutable publications and conversations."""

SCHEMA_V14 = """
CREATE TABLE IF NOT EXISTS governed_source (
    enterprise TEXT NOT NULL REFERENCES enterprise(id), source_id TEXT NOT NULL,
    label TEXT NOT NULL, dataset TEXT NOT NULL, kind TEXT NOT NULL,
    version TEXT NOT NULL, state TEXT NOT NULL, schema_json TEXT NOT NULL,
    coverage_json TEXT NOT NULL, checked_at TEXT NOT NULL,
    PRIMARY KEY (enterprise,source_id)
);
CREATE TABLE IF NOT EXISTS governed_grant (
    enterprise TEXT NOT NULL, source_id TEXT NOT NULL, role TEXT NOT NULL,
    PRIMARY KEY (enterprise,source_id,role),
    FOREIGN KEY (enterprise,source_id) REFERENCES governed_source(enterprise,source_id)
);
CREATE TABLE IF NOT EXISTS governed_record (
    ref TEXT PRIMARY KEY, enterprise TEXT NOT NULL, source_id TEXT NOT NULL,
    version TEXT NOT NULL, entity_key TEXT NOT NULL, values_json TEXT NOT NULL,
    locator TEXT NOT NULL, file_digest TEXT NOT NULL, original_json TEXT NOT NULL,
    FOREIGN KEY (enterprise,source_id) REFERENCES governed_source(enterprise,source_id)
);
CREATE INDEX IF NOT EXISTS governed_current_records
    ON governed_record(enterprise,source_id,version,entity_key);
CREATE TABLE IF NOT EXISTS governed_turn (
    id INTEGER PRIMARY KEY, enterprise TEXT NOT NULL, user_id TEXT NOT NULL,
    conversation TEXT NOT NULL, scope TEXT NOT NULL, question TEXT NOT NULL,
    answer_json TEXT NOT NULL, trace_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS governed_conversation
    ON governed_turn(enterprise,user_id,conversation,scope,id);
"""
