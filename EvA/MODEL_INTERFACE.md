# EvA Model Provider Interface

Schemas: `schema/model_interface_v1.json` (request/response),
`schema/eva_intents_v1.json` (closed intent vocabulary).
Code: `eva/model/base.py` (ABC + validation), `mock.py`,
`qwen_local.py`.

## Contract

```
ModelRequest  = { question, locale_hint?, context {referenced?,
                last_question?, last_intent?}, vocabulary_id,
                available_tools }
ModelResponse = { ok, intent?, args?, clarify?, unsupported?,
                  confidence?, referenced?, locale?,
                  provider, model?, usage? }
```

Rules:

1. A response is **data**, not behaviour. `validate_response()`
   (called by the orchestrator before planning) enforces: `intent`
   must exist in the vocabulary; every arg must be declared and
   type-conformant; missing required args reject the response.
   Rejected responses never reach the planner or any tool.
2. Exactly one outcome shape: `intent+args` (executable), `clarify`
   (ask user), or `unsupported` (future capability). An executable
   answer to a question the vocabulary cannot express is a provider
   bug, not flexibility.
3. `provider` is self-identifying and appears verbatim in every
   answer. Deterministic behaviour must say so.

## Providers

### deterministic-mock (active, default)

Wraps the ES/EN rule interpreter (`eva/interpretation/rules.py`):
accent-folded normalization, weighted rule table recording the
matched rule for audit, identifier extraction (`SYN-CLI/SUP/PRT/SO/
INV`), future-capability screening before intent matching,
anaphora-via-context only. Always reports
`provider=deterministic-mock … no LLM involved`.

### qwen-local (implemented; live use blocked — EVA-B1)

OpenAI-compatible chat-completions adapter restricted to a
localhost base URL:

- configuration **only** via env: `EVA_LOCAL_LLM_BASE_URL`,
  `EVA_LOCAL_LLM_API_KEY` (never stored/persisted; issued to EvA by
  an administrator), `EVA_LOCAL_LLM_MODEL`, `EVA_LOCAL_LLM_TIMEOUT_S`.
  It does not read other services' credentials.
- prompt: closed vocabulary + data fencing (question and context are
  marked untrusted data); `temperature=0`; JSON-object response;
  fenced-JSON tolerance; tokens/usage captured when the endpoint
  reports them.
- failure modes: HTTP/timeout/URLError → provider-unavailable
  limitation (never a crash, never a guess); out-of-vocabulary or
  malformed model output → validation rejection.
- **Status**: tested against a local stub OpenAI-compatible server
  (prompt shape, fence, extraction, rejection, timeout). Live
  endpoint exists on localhost but its credential may not be accessed
  under assignment constraints → never invoked. No cloud endpoints
  are reachable by construction (adapter refuses non-localhost).

## Adding a provider

Implement `ModelProvider.interpret(ModelRequest) -> ModelResponse`,
register in `eva/cli.py`, and pass the existing provider test-suite
(vocabulary conformance, refusal of malformed output, disclosure).
Nothing else in EvA changes — plan, tools, security and evidence
layers are provider-agnostic, and the knowledge fabric is untouched
by provider choice.
