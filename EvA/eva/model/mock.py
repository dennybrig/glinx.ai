"""Deterministic mock provider (EVA-003).

Fully reproducible; wraps the rule interpreter. ALWAYS identifies itself
as deterministic — no LLM is used and no LLM behavior is simulated here.
"""
from __future__ import annotations

from itertools import count

from ..interpretation.rules import interpret
from .base import ModelProvider, ModelRequest, ModelResponse

_DETERMINISTIC_NOTE = (
    "provider=deterministic-mock: rule-based interpretation, no LLM "
    "involved; results are reproducible")


class DeterministicMockProvider(ModelProvider):
    name = "deterministic-mock"

    def __init__(self) -> None:
        self._ids = count(1)

    def interpret(self, request: ModelRequest) -> ModelResponse:
        it = interpret(request.question, request.context or None)
        if it.clarify:
            return ModelResponse(provider=self.name,
                                 model="rule-interpreter-v1", ok=True,
                                 clarify=it.clarify,
                                 limitations=[_DETERMINISTIC_NOTE])
        if it.unsupported:
            return ModelResponse(provider=self.name,
                                 model="rule-interpreter-v1", ok=True,
                                 unsupported=it.unsupported,
                                 limitations=[_DETERMINISTIC_NOTE])
        return ModelResponse(provider=self.name,
                             model="rule-interpreter-v1", ok=True,
                             intent=it.intent, args=dict(it.args),
                             referenced=dict(it.referenced),
                             limitations=[_DETERMINISTIC_NOTE])
