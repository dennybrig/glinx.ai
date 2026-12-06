"""EvA error taxonomy and documented exit codes.

Exit codes mirror the GLINX honesty convention (SOPHiE-compatible):
  0 OK / honest no_data / honest abstention
  1 generic error
  2 authentication error
  3 usage error (bad CLI arguments / invalid parameters)
  4 partial completion (limitations apply; never silent success)
  5 security refusal (fail closed)
  6 interrupted
"""
from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_AUTH = 2
EXIT_USAGE = 3
EXIT_PARTIAL = 4
EXIT_SECURITY = 5
EXIT_INTERRUPTED = 6


class EvaError(Exception):
    """Base for all EvA-raised errors. Messages must never embed
    source-record contents beyond identifiers."""
    exit_code = EXIT_ERROR


class UsageError(EvaError):
    exit_code = EXIT_USAGE


class ContractViolation(EvaError):
    """An upstream/tool response failed structural validation.
    The response is rejected wholesale, never partially consumed."""
    exit_code = EXIT_ERROR


class ToolNotAllowed(EvaError):
    exit_code = EXIT_SECURITY


class SecurityRefusal(EvaError):
    exit_code = EXIT_SECURITY


class TransportError(EvaError):
    exit_code = EXIT_ERROR


class PlanValidationError(UsageError):
    exit_code = EXIT_USAGE
