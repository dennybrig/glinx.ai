"""Keyed pseudonymization for identity-bearing values (EDD-014).

Lossy masking (first char + domain) collapsed distinct identifiers into
identical representations and therefore could not serve as an identity
key. This module provides deterministic *keyed* pseudonyms:

    pseudo = f"{itype}@{key_version}~{TAG}"
    TAG    = base32( HMAC-SHA256(K, scope || key_version || itype || norm(v)) )[:16]

Properties:
  * identical normalized identifiers -> identical pseudonyms, within one
    (key, version, scope, type) context;
  * distinct identifiers do not intentionally collide (128-bit tag);
  * different scopes produce different pseudonyms for the same value;
  * identifier type is part of the MAC message (domain separation): the
    same string as an e-mail and as a phone never share a pseudonym;
  * key material is NEVER embedded in source, committed, or printed.

Key provisioning (corporate use requires explicit provisioning):
  1. EDDIE_PSEUDO_KEY_FILE=/secure/path/eddie_pseudo.key   (preferred)
  2. <project>/secrets/pseudo.key                          (default location)
  3. EDDIE_PSEUDO_KEY="version:hexmaterial"                (break-glass)
  File format: "version:hexmaterial", e.g. "v3:9f2c...".
  Recommended permissions 0600, owned by the eddie service user, stored
  OUTSIDE any discovery source and outside the database directory.

Fail-safe when no key material is available: an ephemeral random key is
generated per process. Confidentiality is preserved (values are still
never persisted), but pseudonyms are NOT stable across runs; every
report/coverage block then carries an explicit warning and the identity
stage cannot be treated as complete (completed_partial).

Rotation: create a new versioned key (bump the "version" prefix). New
runs produce different pseudonyms; reprocessing old data with the old
key version is required to migrate identities. Old keys must be kept
available to historical scopes until reprocessing completes.

Pseudonymized data remains CONFIDENTIAL: with the key, pseudonyms can be
re-derived from known values (and are linkable within scope). This is
pseudonymization, not anonymization.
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
_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"  # base32 lower, no padding
_SEP = "\x1f"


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
                 scope: str | None = None):
        self._lock = threading.Lock()
        self.warnings: list[str] = []
        if key is not None:
            self._key, self.version = key, version or "test"
            self.ephemeral = False
            self.source = "explicit"
        else:
            self._key, self.version, self.ephemeral, self.source = \
                self._resolve()
        self.scope = scope or os.environ.get("EDDIE_PSEUDO_SCOPE",
                                             "default-scope")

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
        msg = _SEP.join((self.scope, self.version, itype, norm))
        tag = hmac.new(self._key, msg.encode("utf-8"),
                       hashlib.sha256).digest()
        return f"{itype}@{self.version}~{_b32(tag, 16)}"

    def identity_block(self) -> dict:
        """Non-secret metadata for reports/coverage (NEVER key material)."""
        return {
            "scheme": "HMAC-SHA256 keyed pseudonym (128-bit tag)",
            "scope": self.scope,
            "key_version": None if self.ephemeral else self.version,
            "key_source": self.source if not self.ephemeral else "ephemeral",
            "ephemeral_key": self.ephemeral,
            "note": ("Pseudonymized values remain CONFIDENTIAL and are "
                     "linkable with the key; this is pseudonymization, not "
                     "anonymization. Different scopes never match. Ephemeral "
                     "key => pseudonyms valid only within this run."),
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
    """Test/ops hook: replace the process-wide provider."""
    global _provider
    with _provider_lock:
        _provider = provider if provider is not None else KeyProvider()
        return _provider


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
