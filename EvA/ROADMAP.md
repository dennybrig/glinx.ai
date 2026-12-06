# EvA Roadmap

v0.1.0 delivered a deterministic end-to-end vertical slice. Ordered
by dependency, not by wish.

## v0.2.x — harden what exists

- Semantic (embedding-assisted) interpretation behind the same closed
  intent vocabulary, with the deterministic interpreter as fallback
  and the validation gate unchanged.
- Live local-LLM integration once EVA-B1 is resolved (an API key
  issued to EvA by an administrator): prompt hardening, token
  budgets, latency/failure degradation to deterministic mode.
- Time-period, comparison and grouped-aggregation question classes
  (intents exist in the design; corpus-backed evaluation first).
- Conflict surfacing beyond counts when SOPHiE exposes a conflicts
  list operation (interface request filed; see SOPHiE-BUG-001 note on
  upstream engagement).
- Evidence-disclosure policies (per-field redaction rules) as the
  platform moves toward real data.

## v0.3+ — platform integration (authorization required, not implied)

- **PostgreSQL** fabric backend behind the same SOPHiE public
  interface (EvA should need zero changes — contract test guards).
- **Qdrant**/vector recall as a new SOPHiE operation (retrieval
  quality for unstructured sources), never EvA-side raw access.
- Knowledge-graph store for multi-hop traversal with bounded depth.
- Local embedding models for candidate matching (SOPHiE-side).
- OCR / document understanding / engineering-drawing interpretation:
  new EDDiE capabilities flowing into the same fabric.
- Live source connectors + continuous synchronization + temporal
  knowledge (effective-dated facts); freshness becomes a real
  property instead of "static export".
- Multi-user authorization via a GLINX restricted-execution gateway:
  signed trusted contexts replacing environment variables.
- Governed enterprise metrics registry (revenue, margin, outstanding
  balances) so EvA reports metrics by their governed definitions.

## Explicit non-goals

- Cloud LLM calls. Ever, without explicit human authorization.
- Document-chatbot behaviour: answers must stay grounded in the
  fabric's structured facts and evidence.
- Writing anything back to enterprise sources: EvA is read-only.
