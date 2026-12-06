"""Keyed pseudonymization for identity-bearing values (EDD-014;
tag-length and corporate provisioning hardened in EDD-028/EDD-032).

Lossy masking (first char + domain) collapsed distinct identifiers into
identical representations and therefore could not serve as an identity
key. This module provides deterministic *keyed* pseudonyms:

    pseudo = f"{itype}@{key_version}~{TAG}"
    TAG    = base32( HMAC-SHA256(K,
               scheme || scope || key_version || itype || norm(v)) )[:26]

Tag length (EDD-028): v0.1.2 truncated the base32 tag to 16 characters
= 80 effective bits while documentation claimed 128. v0.1.3 uses 26
base32 characters = 130 effective bits (>= 128) and mixes the scheme
constant PSEUDONYM_SCHEME into the MAC message, making old and new tag
domains cryptographically disjoint - the same key can NEVER silently
produce interchangeable identities across schemes. Migration: the
protection-version bump (stage policy hash) marks sensitive/entities
stages stale, so a current generation contains exactly one scheme;
legacy 16-char pseudonyms remain only inside superseded generations or
legacy databases and are visually distinguishable by tag length.
Tag length, scope and key version are all part of the identity; there
is no automatic conversion between schemes.

Properties:
  * identical normalized identifiers -> identical pseudonyms, within one
    (key, version, scope, type, scheme) context;
  * distinct identifiers do not intentionally collide (130-bit tag);
  * different scopes produce different pseudonyms for the same value;
  * identifier type is part of the MAC message (domain separation): the
    same string as an e-mail and as a phone never share a pseudonym;
  * key material is NEVER embedded in source, committed, or printed.

Modes (EDD-032):
  EDDIE_MODE=synthetic (DEFAULT, development): an ephemeral per-process
    key is permitted, with loud warnings; pseudonyms are NOT stable
    across runs.
  EDDIE_MODE=corporate: FAIL CLOSED. A persistent key file must exist,
    parse, hold >= 32 bytes, carry mode 0600 (no group/other bits),
    match EDDIE_PSEUDO_KEY_VERSION when configured, and the enterprise
    scope (EDDIE_PSEUDO_SCOPE) must be explicitly set and not the
    default placeholder. Any violation raises CorporateKeyError
    (exit 5 security_refusal at the CLI); execution never degrades to
    an ephemeral key.

Key provisioning (corporate use requires explicit provisioning):
  1. EDDIE_PSEUDO_KEY_FILE=/secure/path/eddie_pseudo.key   (preferred)
  2. <project>/secrets/pseudo.key                          (default location)
  3. EDDIE_PSEUDO_KEY="version:hexmaterial"                (break-glass;
     NOT accepted in corporate mode - environment inspection risk)
  File format: "version:hexmaterial", e.g. "v3:9f2c...".
  Recommended permissions 0600, owned by the eddie service user, stored
  OUTSIDE any discovery source and outside the database directory.

Rotation: create a new versioned key (bump the "version" prefix). New
runs produce different pseudonyms AND the identity fingerprint baked
into the analysis policy hash changes, invalidating affected analytical
results. Reprocessing old data with the old key version is required to
migrate identities; old keys must stay available until then.

Pseudonymized data remains CONFIDENTIAL and is NEVER anonymous: with
the key, pseudonyms can be re-derived from known values (and are
linkable within scope).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from pathlib import Path

from .config import project_root

KEY_FILE_DEFAULT = "secrets/pseudo.key"
PSEUDONYM_SCHEME = "p2-t130"      # v2 MAC layout; 130-bit tag (EDD-028)
TAG_CHARS = 26                    # 26 base32 chars = 130 bits >= 128
MIN_KEY_BYTES = 16                # synthetic mode floor
CORP_KEY_BYTES = 32               # corporate floor (EDD-032)
_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"  # base32 lower, no padding
_SEP = "\x1f"


class CorporateKeyError(RuntimeError):
    """Corporate mode refuses to run without acceptable key provision."""



def _b32(data: bytes, n: int) -> str:
    out = base64.b32encode(data).decode().rstrip("=").lower()
    return out[:n]


def normalize(itype: str, value: str) -> str:
    """Type-specific normalization so equivalent spellings match.

    Deliberate, documented limitations:
      * e-mail local parts are case-folded (Gmail dot-aliasing and plus
        addressing are NOT expanded -> those remain distinct).
      * phone: digits only, MX country code '52' / US '1' prefix stripped
        for 10-12 digit numbers.
    """
    v = (value or "").strip()
    if itype == "email":
        return v.lower()
    if itype in ("phone_mx", "phone"):
        d = re.sub(r"\D", "", v)
        if len(d) == 12 and d.startswith("52"):
            d = d[2:]
        elif len(d) == 11 and d.startswith("1"):
            d = d[1:]
        return d
    if itype == "rfc_mx":
        return re.sub(r"[\s\-]", "", v).upper()
    if itype == "curp_mx":
        return v.upper()
    if itype == "ssn_us":
        return re.sub(r"\D", "", v)
    if itype == "card":
        return re.sub(r"\D", "", v)
    return v


class KeyProvider:
    """Resolves pseudonymization key material once per process.

    Never logs or returns the key itself.
    """

    def __init__(self, key: bytes | None = None, version: str | None = None,
                 scope: str | None = None, mode: str | None = None):
        self._lock = threading.Lock()
        self.warnings: list[str] = []
        self.mode = (mode or os.environ.get("EDDIE_MODE")
                     or "synthetic").strip().lower()
        if self.mode not in ("synthetic", "corporate"):
            raise CorporateKeyError(
                f"unknown EDDIE_MODE {self.mode!r}; expected 'synthetic' "
                f"or 'corporate'")
        self.scope = scope or os.environ.get("EDDIE_PSEUDO_SCOPE",
                                             "default-scope")
        if self.mode == "corporate":
            # EDD-032: never degrade to ephemeral; validate and raise.
            self._key, self.version, self.source = \
                self._validate_corporate(key, version)
            self.ephemeral = False
        elif key is not None:
            self._key, self.version = key, version or "test"
            self.ephemeral = False
            self.source = "explicit"
        else:
            self._key, self.version, self.ephemeral, self.source = \
                self._resolve()

    # ------------------------------------------------- corporate (EDD-032)
    def _validate_corporate(self, key: bytes | None,
                            version: str | None):
        """Fail-closed key/scope validation for corporate mode."""
        problems: list[str] = []
        if not self.scope or self.scope == "default-scope":
            problems.append(
                "corporate mode requires an explicit enterprise identity "
                "scope (EDDIE_PSEUDO_SCOPE); the default placeholder scope "
                "is not authorized")
        if os.environ.get("EDDIE_PSEUDO_KEY"):
            problems.append(
                "corporate mode does not accept EDDIE_PSEUDO_KEY "
                "(environment variables are visible to process "
                "inspection); provision a 0600 key file via "
                "EDDIE_PSEUDO_KEY_FILE")
        required_ver = os.environ.get("EDDIE_PSEUDO_KEY_VERSION")
        if key is not None:
            if len(key) < CORP_KEY_BYTES:
                problems.append(
                    f"corporate key is {len(key) * 8} bits; minimum "
                    f"{CORP_KEY_BYTES * 8} bits required")
            ver = (version or "").strip()
            if required_ver and ver != required_ver.strip():
                problems.append(
                    f"key version {ver!r} does not match configured "
                    f"EDDIE_PSEUDO_KEY_VERSION {required_ver!r}")
            if not problems:
                return key, ver or "v1", "explicit"
            raise CorporateKeyError("; ".join(problems))
        path = Path(os.environ.get("EDDIE_PSEUDO_KEY_FILE")
                    or project_root() / KEY_FILE_DEFAULT)
        if not path.is_file():
            problems.append(
                f"corporate mode: no pseudonym key at {path}; refusing to "
                f"run (no ephemeral fallback)")
            raise CorporateKeyError("; ".join(problems))
        try:
            raw = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            problems.append(
                f"corporate mode: pseudonym key file {path} unreadable")
            raise CorporateKeyError("; ".join(problems))
        if ":" in raw:
            ver, hexmat = raw.split(":", 1)
        else:
            ver, hexmat = "v1", raw
        try:
            material = bytes.fromhex(hexmat)
        except ValueError:
            problems.append(
                f"corporate mode: pseudonym key file {path} is malformed "
                f"(expected 'version:hexmaterial')")
            raise CorporateKeyError("; ".join(problems))
        if len(material) < CORP_KEY_BYTES:
            problems.append(
                f"corporate key is {len(material) * 8} bits; minimum "
                f"{CORP_KEY_BYTES * 8} bits required")
        try:
            mode = path.stat().st_mode & 0o777
            if mode & 0o077:
                problems.append(
                    f"pseudonym key file {path} has mode {mode:o}; "
                    f"corporate mode requires 0600 or stricter with no "
                    f"group/other access")
        except OSError:
            problems.append("pseudonym key file permissions unreadable")
        ver = ver.strip() or "v1"
        if required_ver and ver != required_ver.strip():
            problems.append(
                f"key version {ver!r} does not match configured "
                f"EDDIE_PSEUDO_KEY_VERSION {required_ver!r}")
        if problems:
            raise CorporateKeyError("; ".join(problems))
        return material, ver, str(path)


    # ------------------------------------------------------------------ keys
    def _resolve(self):
        path = os.environ.get("EDDIE_PSEUDO_KEY_FILE")
        candidates = []
        if path:
            candidates.append(Path(path))
        else:
            candidates.append(project_root() / KEY_FILE_DEFAULT)
        for c in candidates:
            if c.is_file():
                try:
                    raw = c.read_text(encoding="ascii").strip()
                except (OSError, UnicodeDecodeError):
                    self.warnings.append(
                        "pseudonym key file unreadable; using ephemeral key")
                    continue
                if ":" in raw:
                    ver, hexmat = raw.split(":", 1)
                else:
                    ver, hexmat = "v1", raw
                try:
                    key = bytes.fromhex(hexmat)
                except ValueError:
                    self.warnings.append(
                        "pseudonym key file malformed; using ephemeral key")
                    continue
                if len(key) < 16:
                    self.warnings.append(
                        "pseudonym key shorter than 128 bits; using "
                        "ephemeral key")
                    continue
                try:
                    mode = c.stat().st_mode & 0o777
                    if mode & 0o077:
                        self.warnings.append(
                            f"pseudonym key file {c} is accessible to "
                            f"group/other (mode {mode:o}); restrict to 0600")
                except OSError:  # pragma: no cover
                    pass
                return key, ver.strip() or "v1", False, str(c)
        env = os.environ.get("EDDIE_PSEUDO_KEY")
        if env:
            if ":" in env:
                ver, hexmat = env.split(":", 1)
            else:
                ver, hexmat = "v1", env
            try:
                key = bytes.fromhex(hexmat)
                if len(key) >= 16:
                    self.warnings.append(
                        "pseudonym key supplied via environment variable "
                        "(visible to process inspection); prefer a 0600 "
                        "key file")
                    return key, ver.strip() or "v1", False, "environment"
            except ValueError:
                pass
            self.warnings.append("EDDIE_PSEUDO_KEY malformed; using "
                                 "ephemeral key")
        self.warnings.append(
            "NO pseudonym key provisioned: using an ephemeral per-process "
            "key. Pseudonyms are NOT stable across runs. Provision "
            "EDDIE_PSEUDO_KEY_FILE (or secrets/pseudo.key, mode 0600) "
            "before relying on cross-run identity matching.")
        return os.urandom(32), "eph", True, "ephemeral"

    # ------------------------------------------------------------ pseudonyms
    def pseudo(self, itype: str, value: str) -> str:
        norm = normalize(itype, value)
        msg = _SEP.join((PSEUDONYM_SCHEME, self.scope, self.version,
                         itype, norm))
        tag = hmac.new(self._key, msg.encode("utf-8"),
                       hashlib.sha256).digest()
        return f"{itype}@{self.version}~{_b32(tag, TAG_CHARS)}"

    def rotation_fingerprint(self) -> str:
        """Non-secret identity-scheme fingerprint (EDD-032).

        Baked into the analysis policy hash of pseudonym-producing
        stages, so a key, key-version, scope or scheme change makes the
        affected analytical results stale automatically. Reveals
        nothing about the key (HMAC over fixed context labels)."""
        msg = _SEP.join((PSEUDONYM_SCHEME, "fp", self.scope, self.version))
        return _b32(hmac.new(self._key, msg.encode("utf-8"),
                             hashlib.sha256).digest(), 11)

    def identity_block(self) -> dict:
        """Non-secret metadata for reports/coverage (NEVER key material)."""
        return {
            "scheme": (f"HMAC-SHA256 keyed pseudonym ({PSEUDONYM_SCHEME}, "
                       f"{TAG_CHARS * 5}-bit effective tag)"),
            "mode": self.mode,
            "scope": self.scope,
            "key_version": None if self.ephemeral else self.version,
            "key_source": self.source if not self.ephemeral else "ephemeral",
            "ephemeral_key": self.ephemeral,
            "identity_fingerprint": self.rotation_fingerprint(),
            "note": ("Pseudonymized values remain CONFIDENTIAL and are "
                     "linkable with the key; this is pseudonymization, "
                     "NOT anonymization. Different scopes never match. "
                     "Ephemeral key => pseudonyms valid only within this "
                     "run (synthetic mode only)."),
            "warnings": list(self.warnings),
        }


_provider: KeyProvider | None = None
_provider_lock = threading.Lock()


def get_provider() -> KeyProvider:
    global _provider
    with _provider_lock:
        if _provider is None:
            _provider = KeyProvider()
        return _provider


def reset_provider(provider: KeyProvider | None = None) -> KeyProvider:
    """Test/ops hook: replace the process-wide provider (eager)."""
    global _provider
    with _provider_lock:
        _provider = provider if provider is not None else KeyProvider()
        return _provider


def invalidate_provider() -> None:
    """Drop the cached provider WITHOUT constructing a replacement: the
    next get_provider() re-resolves from the current environment. Safe
    under hostile env vars (construction may legitimately raise there,
    at the call site that actually needs identity)."""
    global _provider
    with _provider_lock:
        _provider = None


def generate_key_file(path: str | Path, version: str = "v1") -> Path:
    """Provision a fresh key file with 0600 permissions. Never prints keys."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    mat = os.urandom(32).hex()
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, f"{version}:{mat}\n".encode())
    finally:
        os.close(fd)
    try:
        os.chmod(p, 0o600)
    except OSError:  # pragma: no cover
        pass
    return p
