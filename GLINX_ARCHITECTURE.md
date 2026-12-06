# GLINX Three-Engine Architecture

**EDDiE discovers. SOPHiE connects. EvA understands.**
The LLM is replaceable. The enterprise knowledge fabric is the
durable asset.

```
                ┌────────────────────────────────────────────────┐
                │              HUMAN (browser/CLI/API)           │
                └───────────────────────┬────────────────────────┘
                                        │ natural language (ES/EN)
                ┌───────────────────────▼────────────────────────┐
   REPLACABLE   │  EvA — Enterprise virtual Analyst              │
   MODELS ─────▶│  screening → interpret → plan → execute →      │
 (mock active;  │  calculate → evidence-verify → answer          │
  local LLM     │  trusted context · session memory · audit      │
  adapter ready)└───────────────────────┬────────────────────────┘
                                        │ public query interface ONLY
                                        │ (subprocess CLI, allowlisted
                                        │  ops, versioned contract)
                ┌───────────────────────▼────────────────────────┐
                │  SOPHiE — Semantic Organization, Processing,   │
                │  Harmonization & Integration Engine            │
                │  extraction → normalization → entity           │
                │  resolution → relationships → facts, conflicts,│
                │  gaps, generations, provenance, evidence       │
                └───────────────────────┬────────────────────────┘
                                        │ EDDiE discovery report
                                        │ (versioned data contract)
                ┌───────────────────────▼────────────────────────┐
                │  EDDiE — Enterprise Data Discovery Engine      │
                │  discover → inventory → analyze → classify →   │
                │  report; sensitive-field detection,            │
                │  pseudonymization; capability matrix           │
                └───────────────────────┬────────────────────────┘
                                        │ authorized sources
                ┌───────────────────────▼────────────────────────┐
                │  ENTERPRISE INFORMATION (today: synthetic      │
                │  corpus; future: live connectors)              │
                └────────────────────────────────────────────────┘
```

## Responsibilities (strict separation)

| layer | owns | never does |
|---|---|---|
| EDDiE | discovery inventory, format/quality/sensitivity characterization | interpretation, storage of content |
| SOPHiE | knowledge fabric: entities, facts, relationships, conflicts, gaps, evidence, versions | answering humans; exposing private schema |
| EvA | interpretation, bounded investigation, calculations, evidence-backed answers, conversation | writing to the fabric; bypassing SOPHiE's public interface; being a document chatbot |
| HERMES (agent runtime) | executes builds/tests/acceptance under policy | acts as the product |
| Replaceable models | language understanding/generation as data-producing services | defining permissions; touching sources directly |
| Trusted execution context (env → future gateway) | enterprise/user scope, mode | trusts model or user text |
| Conversation memory (EvA session store) | dialogue continuity per (enterprise,user) | becoming enterprise knowledge; storing secrets |
| Restricted execution gateway (future) | signed authorization for privileged operations | running without policy |

## Interfaces today

- EDDiE→SOPHiE: EDDiE report JSON ↔ `SOPHiE/schema` data contract
  (integration frozen at EDDiE v0.1.3 / SOPHiE v0.1.0).
- SOPHiE→EvA: `bin/sophie query --json` allowlisted operations +
  `EvA/schema/sophie_eva_contract_v1.json`.
- Model↔EvA: `schema/model_interface_v1.json` + closed intent
  vocabulary.
- Human↔EvA: `bin/eva` CLI (JSON + human), interactive `chat`.

## Future integration directions (not authorized to implement yet)

PostgreSQL fabric backend behind the same SOPHiE interface (EvA
changeless by contract-test guard); Qdrant vector recall as a new
SOPHiE operation; knowledge-graph store for deep traversal; local
embedding models; OCR/document understanding/engineering-drawing
interpretation as EDDiE capabilities; live source connectors with
continuous synchronization; temporal knowledge (effective-dated
facts); multi-user authorization via signed contexts from the GLINX
gateway; governed metrics registry so answers quote metrics by
official definition.

## Verdicts

Synthetic development: functional, tested, evaluated.
Integrated GLINX demonstration (EDDiE→SOPHiE→EvA): demonstrated with
preserved transcript. Controlled corporate-data pilot: NO-GO
(unverified OS-enforced isolation, no real authentication, no
independent human security acceptance). Production: NO-GO.
