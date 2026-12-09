"""Model provider interface (EVA-003).

A provider converts (question + conversation context) into a structured,
validated ModelResponse. Model output is DATA: `validate_response` gates
everything before the planner may act on it.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
INTENTS_PATH = ROOT / "schema" / "eva_intents_v1.json"

_VOCAB = json.loads(INTENTS_PATH.read_text())["intents"]


@dataclass
class ModelRequest:
    request_id: str
    question: str
    context: dict[str, Any] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=lambda:
                                  {"max_output_tokens": 400})


@dataclass
class ModelResponse:
    provider: str
    model: str | None
    ok: bool
    intent: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    clarify: str | None = None
    unsupported: str | None = None
    explanation: str | None = None
    usage: dict[str, Any] | None = None
    limitations: list[str] = field(default_factory=list)
    referenced: dict[str, Any] = field(default_factory=dict)


def available_intents() -> dict:
    return _VOCAB


def validate_response(resp: ModelResponse) -> None:
    """Raise ValueError if this response may NOT drive a plan.

    Called on EVERY provider response (deterministic or LLM). A provider
    that emits an out-of-vocabulary intent, missing/typed-wrong args, or
    unknown args is rejected wholesale.
    """
    if resp.clarify or resp.unsupported or not resp.ok:
        return  # non-executable results are valid non-results
    if not resp.intent:
        raise ValueError("ok response without intent/clarify/unsupported")
    spec = _VOCAB.get(resp.intent)
    if spec is None:
        raise ValueError(f"intent not in vocabulary: {resp.intent!r}")
    declared = spec["args"]
    for k, v in resp.args.items():
        if k not in declared:
            raise ValueError(f"unknown arg {k!r} for intent {resp.intent}")
        decl = str(declared[k])
        if decl.startswith("int") and not isinstance(v, int):
            raise ValueError(f"arg {k} must be int")
        if decl.startswith("string") and not isinstance(v, str):
            raise ValueError(f"arg {k} must be string")
    for k, decl in declared.items():
        if k not in resp.args:
            if "?" in str(decl) or "default" in str(decl):
                continue
            raise ValueError(f"missing required arg {k!r} for "
                             f"intent {resp.intent}")
    # CD5-003: some intents accept alternative reference forms
    # (identifier OR party name); at least one must be present —
    # an empty reference is never executable.
    any_of = spec.get("requires_any") or []
    if any_of and not any(k in resp.args for k in any_of):
        raise ValueError(
            f"intent {resp.intent} requires at least one of "
            f"{any_of}")


class ModelProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def interpret(self, request: ModelRequest) -> ModelResponse:
        ...

    def availability(self) -> tuple[bool, str]:
        return True, "available"
