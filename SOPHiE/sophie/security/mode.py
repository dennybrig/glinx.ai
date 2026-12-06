"""Execution mode: synthetic development vs corporate (fail-closed).

Corporate mode must fail closed while the required execution boundary and
corporate authorization are absent (assignment SOP-011). This module is the
single gate, consulted by the CLI before any work.
"""
from __future__ import annotations

import os
import stat

from .paths import SecurityError

ENV_MODE = "SOPHIE_MODE"
ENV_ENTERPRISE = "SOPHIE_ENTERPRISE_ID"
ENV_PILOT_FILE = "SOPHIE_PILOT_AUTHORIZATION_FILE"


def mode() -> str:
    return os.environ.get(ENV_MODE, "synthetic").strip().lower() or "synthetic"


def corporate_gate() -> None:
    """Raise SecurityError before any work if corporate mode is not authorized.

    Authorization requires ALL of: SOPHIE_ENTERPRISE_ID explicitly set (never
    a default), a pilot authorization file that exists, is a regular file, is
    mode 0400/0600, owned by the current uid, and contains the literal
    'SOPHIE-CORPORATE-PILOT' marker. The file is administrator-issued;
    SOPHiE never creates it. None of the checks disclose file contents.
    """
    if mode() != "corporate":
        return
    ent = os.environ.get(ENV_ENTERPRISE, "").strip()
    if not ent or ent.lower() in ("default", "default-enterprise", "mr"):
        raise SecurityError(
            "corporate mode: SOPHIE_ENTERPRISE_ID absent or placeholder; refusing to run")
    pf = os.environ.get(ENV_PILOT_FILE, "").strip()
    if not pf:
        raise SecurityError(
            "corporate mode: no pilot authorization file "
            f"({ENV_PILOT_FILE}); corporate pilot requires explicit human-supervisor "
            "authorization (ops/CORPORATE_PILOT.md); refusing to run")
    try:
        st = os.stat(pf)
    except OSError:
        raise SecurityError("corporate mode: pilot authorization file unreadable") from None
    if not stat.S_ISREG(st.st_mode):
        raise SecurityError("corporate mode: pilot authorization file is not a regular file")
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise SecurityError("corporate mode: pilot authorization file has group/other access")
    if st.st_uid != os.getuid():
        raise SecurityError("corporate mode: pilot authorization file not owned by current user")
    try:
        with open(pf, "r", encoding="utf-8") as fh:
            marker = "SOPHIE-CORPORATE-PILOT" in fh.read(4096)
    except OSError:
        raise SecurityError("corporate mode: pilot authorization file unreadable") from None
    if not marker:
        raise SecurityError("corporate mode: pilot authorization file marker missing")


def require_synthetic_or_authorized() -> str:
    """Return the effective mode, after the corporate gate. SecurityError propagates."""
    corporate_gate()
    return mode()
