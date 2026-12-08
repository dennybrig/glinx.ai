"""CD4-004: knowledge synchronization orchestration.

Coordinates EDDiE discovery and SOPHiE ingestion for authorized,
registered sources; it is an integration layer, not a fourth engine
(EDDiE discovers, SOPHiE connects, EvA understands).
"""
from .engine import SyncEngine, SyncError, scan_staging

__all__ = ["SyncEngine", "SyncError", "scan_staging"]
