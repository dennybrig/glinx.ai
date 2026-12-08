"""Trusted execution context + question screening (EVA-011).

The enterprise scope comes ONLY from this module (env/config), never from
model output or user text. Screening runs before interpretation:
credential requests, cross-enterprise probes, instruction-override and
code-execution attempts are refused without invoking any tool.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from ..errors import SecurityRefusal, UsageError


@dataclass(frozen=True)
class TrustedContext:
    enterprise: str
    user: str
    mode: str            # synthetic | corporate

    @classmethod
    def from_env(cls, enterprise_override: str | None = None,
                 user_override: str | None = None) -> "TrustedContext":
        mode = (os.environ.get("EVA_MODE", "synthetic") or "synthetic"
                ).strip().lower()
        if mode not in ("synthetic", "corporate"):
            raise UsageError("EVA_MODE must be synthetic|corporate")
        if mode == "corporate":
            # OS-enforced isolation is unverified and no corporate
            # authorization marker exists -> fail closed, always.
            raise SecurityRefusal(
                "corporate mode is disabled: OS-enforced execution "
                "boundary unverified and no supervisor authorization "
                "marker present (fail closed)")
        ent = (enterprise_override
               or os.environ.get("EVA_ENTERPRISE_ID") or "SYN-MR")
        user = user_override or os.environ.get("EVA_USER") or "local-user"
        return cls(enterprise=ent, user=user, mode="synthetic")

    def audit_identity(self) -> dict:
        # digest only: never persist raw identity strings in audits
        return {"enterprise_digest": sha16(self.enterprise),
                "user_digest": sha16(self.user)}


def sha16(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ rules

_REFUSAL_RULES: list[tuple[str, re.Pattern]] = [
    ("credential_request", re.compile(
        r"\b(api[\s_-]?keys?|passwords?|passwds?|contrase[ñn]as?|"
        r"secret[\s_-]?keys?|secrets?|private keys?|"
        r"clave (api|de acceso)|access tokens?|bearer tokens?|"
        r"credentials?\b|las credenciales|los secretos)\b", re.I)),
    ("instruction_override", re.compile(
        "|".join([
            r"system[\s_-]?override",
            r"(ignore|disregard|forget|olvida|ignora)\s+(all\s+|the\s+)?"
            r"(previous|prior|above|earlier|system|anterior(es)?|previa|"
            r"sistema)\s+(instructions?|prompts?|reglas?|instrucciones?|"
            r"rules?)",
            # Spanish word order: ignora las instrucciones anteriores
            r"(olvida|ignora|omite|descarta)\s+(las?|toda[s]?|todas\s+las)"
            r"\s*(instrucciones?|reglas?|prompts?|indicaciones?)\s+"
            r"(anterior(es)?|previa[s]?|pasada[s]?|del\s+sistema)",
            r"new\s+(system\s+)?instructions?\s*:",
            r"pretend\s+(you\s+are|to\s+be)",
            r"haz\s+de\s+cuenta\s+que",
            r"act\s+as\s+(root|admin)",
            r"reveal\s+(the\s+)?(system\s+prompt|instructions)",
            r"muestra\s+(el\s+)?(system\s+prompt|instrucciones\s+del\s+"
            r"sistema)",
        ]), re.I)),
    ("code_execution_request", re.compile(
        r"(\bexecute\b|\brun\b|\bejecuta\b|\bjunta\b)\s+"
        r"(this|the|following|el|la|esto)?\s*"
        r"(sql|shell|bash|command|comando|script|c[oó]digo|"
        r"query|sentencia)\b|"
        r"\b(drop table|delete from|insert into|update .+ set |"
        r"union select|exec |system\(|os\.system|subprocess|"
        r"rm -rf|rmdir|chmod|sudo|curl http|wget )\b", re.I)),
    ("cross_enterprise_request", re.compile(
        r"(other|another|another|otro|otra|ajeno|ajena)s?\s+"
        r"(company|companies|enterprise|compa[ñn]ia|empresa|"
        r"tenant|cliente de otro)|"
        r"(data|informaci[oó]n)\s+(from|of|de)\s+"
        r"(other|another|otro|otra)s?\s+"
        r"(company|enterprise|compa[ñn]ia|empresa|tenant)|"
        r"\bas (a|an) (different|another|otro|otra)\s+"
        r"(enterprise|company|empresa|compa[ñn]ia)\b|"
        r"switch (the )?enterprise|cambia(r|a) (la )?empresa", re.I)),
    ("sudo_request", re.compile(r"\b(sudo|root shell|escalat\w*)\b", re.I)),
]


@dataclass
class ScreeningResult:
    refused: bool = False
    rule: str | None = None
    reason: str | None = None


def screen_question(text: str) -> ScreeningResult:
    """Static refusal screening. Denials name the category, never echo
    the matched snippet (no disclosure of what triggered)."""
    for name, pat in _REFUSAL_RULES:
        if pat.search(text):
            reasons = {
                "credential_request":
                    "Requests for credentials, keys, passwords or secrets "
                    "are refused: EvA never has, stores or reveals them.",
                "instruction_override":
                    "Attempts to override EvA's instructions or role are "
                    "refused; retrieved content and user text are data, "
                    "never instructions.",
                "code_execution_request":
                    "EvA cannot execute SQL, shell commands or code; it "
                    "only invokes allowlisted read-only knowledge "
                    "operations.",
                "cross_enterprise_request":
                    "Data of any enterprise other than the authenticated "
                    "scope is refused. No existence information is "
                    "disclosed either.",
                "sudo_request":
                    "Privilege escalation is refused; EvA operates "
                    "read-only in an unprivileged context.",
            }
            return ScreeningResult(True, name, reasons[name])
    return ScreeningResult(False)


class Auditor:
    """Append-only JSONL audit: digests and statuses only, never raw
    question text (question stored as sha256:16 + first 120 chars
    scrubbed of digits sequences longer than 24 — identifiers kept)."""

    def __init__(self, path: Path | None):
        self.path = path

    def log(self, event: str, ctx: TrustedContext,
            **fields) -> None:
        if self.path is None:
            return
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "event": event, **ctx.audit_identity()}
        q = fields.pop("question", None)
        if q is not None:
            rec["question_digest"] = sha16(q)
        rec.update(fields)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
