"""Evidence-weighted conflict assessment (CD3-004).

Enterprise sources disagree. This module chooses which assertion becomes
the current fact ONLY under explicit, enterprise-declared rules — and
when no rule decides, it says so: the conflict stays OPEN, every claim
is preserved with its provenance, and a deterministic source-order
fallback keeps the knowledge stable without pretending it was resolved.

Hard rules:
- No probabilities. Scores are ORDINAL (tiers, counts, dates) and every
  step is explained in a machine-readable rationale.
- A missing effective date is UNKNOWN, never "oldest"; claims with
  unknown dates can never outrank dated ones and are never ordered
  among themselves by date.
- The default policy (no enterprise configuration) reproduces legacy
  behavior exactly: first usable assertion in source order wins,
  conflict flagged UNRESOLVED.

Policy vocabulary (configurable heuristics, default order):
  explicit_rule      enterprise designates an authoritative system per
                     "Etype.attr"
  source_authority   enterprise declares per-system authority tiers
  corroboration      value supported by more independent source systems
  effective_date     later business effective date supersedes earlier
  observation_time   later observed record wins
  source_order       deterministic final fallback (resolves NOTHING)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

DEFAULT_ORDER = ("explicit_rule", "source_authority", "corroboration",
                 "effective_date", "observation_time", "source_order")


class PolicyError(ValueError):
    """Invalid conflict policy (fail fast; never guess)."""


@dataclass(frozen=True)
class Claim:
    """One competing assertion about (entity, attr)."""
    index: int                        # source order (dataset/record order)
    value_json: str                   # canonical serialized value
    evidence_id: int | None
    system: str | None = None         # source system from mapping
    effective_from: str | None = None  # business date (None = UNKNOWN)
    observed_at: str | None = None


@dataclass(frozen=True)
class ConflictPolicy:
    """Enterprise-declared precedence. Absence of configuration means
    NO implicit authority: nothing is resolved that source order alone
    decides."""
    order: tuple[str, ...] = DEFAULT_ORDER
    system_authority: dict[str, int] = field(default_factory=dict)
    attr_rules: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, raw: dict | None) -> "ConflictPolicy":
        if raw is None:
            # NO policy: legacy source-order fallback, NO rules active.
            # Governance (including business-effective-date precedence)
            # is opted into by declaring a policy — even an empty `{}`
            # — never assumed.
            return cls(order=("source_order",))
        if not isinstance(raw, dict):
            raise PolicyError("conflict_policy must be an object")
        unknown = set(raw) - {"order", "system_authority", "attr_rules"}
        if unknown:
            raise PolicyError(
                f"unknown conflict_policy keys: {sorted(unknown)}")
        order = tuple(raw.get("order", DEFAULT_ORDER))
        if not order or len(set(order)) != len(order):
            raise PolicyError("precedence order must be non-empty and "
                              "without repeats")
        for name in order:
            if name not in DEFAULT_ORDER:
                raise PolicyError(f"unknown precedence rule {name!r}")
        auth = raw.get("system_authority", {})
        if not isinstance(auth, dict) or not all(
                isinstance(k, str) and isinstance(v, int)
                for k, v in auth.items()):
            raise PolicyError(
                "system_authority must map system name -> integer tier")
        rules = raw.get("attr_rules", {})
        if not isinstance(rules, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in rules.items()):
            raise PolicyError(
                "attr_rules must map 'Etype.attr' -> system name")
        return cls(order=order, system_authority=dict(auth),
                   attr_rules=dict(rules))

    def digest(self) -> str:
        canon = json.dumps({"order": list(self.order),
                            "system_authority": self.system_authority,
                            "attr_rules": self.attr_rules},
                           sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Decision:
    winner: Claim
    resolved: bool    # False when only the source-order fallback decided
    rationale: tuple[dict, ...]
    claims: tuple[Claim, ...]     # every claim, winner first


def assess(claims: list[Claim], policy: ConflictPolicy,
           attr_key: str | None = None) -> Decision:
    """Deterministically pick the current assertion and explain why.

    ``attr_key`` is "Etype.attr" (for explicit enterprise rules).
    resolved=False means only source order decided: the caller keeps the
    conflict flagged; every claim stays preserved regardless."""
    if not claims:
        raise ValueError("assess() requires at least one claim")
    cands = sorted(claims, key=lambda c: c.index)
    rationale: list[dict] = []

    def note(rule: str, detail: str, remaining: int) -> None:
        rationale.append({"rule": rule, "detail": detail,
                          "candidates_remaining": remaining})

    for rule in policy.order:
        if len(cands) <= 1:
            break
        if rule == "source_order":
            break     # handled below; never runs as a narrowing step
        narrowed = _apply(rule, cands, policy, attr_key, note)
        if narrowed:
            cands = narrowed
            # Resolution is about VALUES, not claim rows: once every
            # surviving claim asserts the same value the question is
            # decided, even if several equivalent claims remain.
            if len({c.value_json for c in cands}) == 1:
                break
    # Resolved iff the surviving claims agree on ONE value (a rule
    # decided); unresolved iff distinct values still compete.
    resolved = len({c.value_json for c in cands}) == 1
    winner = min(cands, key=lambda c: c.index)
    if not resolved:
        note("source_order",
             "No configured rule decided; retained first assertion in "
             "source order for determinism. The conflict is UNRESOLVED "
             "and every claim remains preserved.", len(cands))
    ordered = (winner,) + tuple(c for c in sorted(claims,
                                                  key=lambda c: c.index)
                                if c is not winner)
    return Decision(winner, resolved, tuple(rationale), ordered)


def _apply(rule: str, cands: list[Claim], policy: ConflictPolicy,
           attr_key: str | None, note) -> list[Claim] | None:
    if rule == "explicit_rule":
        return _explicit(cands, policy, attr_key, note)
    if rule == "source_authority":
        return _authority(cands, policy, note)
    if rule == "corroboration":
        return _corroborate(cands, note)
    if rule == "effective_date":
        return _effective(cands, note)
    if rule == "observation_time":
        return _observed(cands, note)
    raise PolicyError(f"assessor has no implementation for {rule!r}")


def _explicit(cands, policy, attr_key, note):
    sysname = policy.attr_rules.get(attr_key or "")
    if sysname is None:
        return None
    sel = [c for c in cands if c.system == sysname]
    if not sel:
        note("explicit_rule",
             f"designated system {sysname!r} makes no claim here; rule "
             "not applicable", len(cands))
        return None
    if len({c.value_json for c in sel}) == 1:
        note("explicit_rule",
             f"enterprise rule designates {sysname!r} as authoritative "
             "for this attribute; its claim is selected", 1)
        return sel
    note("explicit_rule",
         f"designated system {sysname!r} disagrees with itself; narrowed "
         "to its claims, remaining rules apply within them", len(sel))
    return sel


def _authority(cands, policy, note):
    if not policy.system_authority:
        note("source_authority",
             "no per-system authority configured; all systems are equal "
             "before the law", len(cands))
        return None
    tiers = [policy.system_authority.get(c.system) for c in cands]
    if any(t is None for t in tiers):
        unknown = sorted({str(c.system) for c, t in zip(cands, tiers)
                          if t is None})
        note("source_authority",
             f"no configured tier for system(s) {unknown}; cannot rank, "
             "will not guess", len(cands))
        return None
    best = max(tiers)
    sel = [c for c, t in zip(cands, tiers) if t == best]
    note("source_authority",
         f"highest configured tier is {best}; {len(sel)} claim(s) carry "
         "it", len(sel))
    return sel if len(sel) < len(cands) else None


def _corroborate(cands, note):
    # independence unit: distinct source systems; fall back to distinct
    # evidence when systems are unknown
    def unit(c):
        return c.system if c.system is not None else c.evidence_id
    support: dict[str, set] = {}
    for c in cands:
        support.setdefault(c.value_json, set()).add(unit(c))
    counts = {v: len(s) for v, s in support.items()}
    best = max(counts.values())
    winners = sorted(v for v, n in counts.items() if n == best)
    note("corroboration",
         "independent-source support per value: "
         + ", ".join(f"{v[:40]}={counts[v]}" for v in sorted(counts)),
         len(cands) if len(winners) > 1
         else sum(1 for c in cands if c.value_json == winners[0]))
    if len(winners) != 1:
        return None
    sel = [c for c in cands if c.value_json == winners[0]]
    if len(sel) < len(cands):
        return sel
    return None


def _effective(cands, note):
    missing = [c for c in cands if not c.effective_from]
    if missing:
        note("effective_date",
             f"{len(missing)} of {len(cands)} claim(s) have no business "
             "effective date; UNKNOWN is never assumed oldest, no "
             "comparison possible", len(cands))
        return None
    best = max(c.effective_from for c in cands)
    sel = [c for c in cands if c.effective_from == best]
    note("effective_date",
         f"latest business effective date is {best}", len(sel))
    return sel if len(sel) < len(cands) else None


def _observed(cands, note):
    if any(not c.observed_at for c in cands):
        note("observation_time",
             "observation times incomplete; not comparable", len(cands))
        return None
    best = max(c.observed_at for c in cands)
    if all(c.observed_at == best for c in cands):
        note("observation_time",
             "all claims share the same observation time; nothing to "
             "prefer", len(cands))
        return None
    sel = [c for c in cands if c.observed_at == best]
    note("observation_time", f"most recently observed at {best}",
         len(sel))
    return sel if len(sel) < len(cands) else None
