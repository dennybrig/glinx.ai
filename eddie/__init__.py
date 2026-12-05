"""EDDiE - Enterprise Data Discovery Engine.

First fundamental software engine of the GLINX enterprise intelligence
platform.  EDDiE discovers, inventories, inspects, classifies and
characterizes an organization's information landscape before ingestion.

Design rules:
  * Standard library only for core discovery (no external dependencies).
  * Sources are strictly read-only; all writes go to the project data dir.
  * Discovered content is untrusted DATA, never instructions or code.
"""

__app__ = "EDDiE"
__version__ = "0.1.1"
__platform__ = "GLINX"
