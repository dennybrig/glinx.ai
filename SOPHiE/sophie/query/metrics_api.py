"""CD3-006: governed-metric operations exposed through QueryAPI.

Envelope semantics note: a REFUSED query (unknown metric, period filter
on a dateless metric, non-comparable metric) returns status="no_data"
with data.refusal set and the reason from the registry — the governed
system honestly cannot answer as posed. It never degrades to a
guessed/zero answer and never exits as an engine error.
"""
from __future__ import annotations

from typing import Any

from ..metrics import METRICS, NOT_REGISTERED, describe
from ..metrics.engine import (MetricError, compare, compute,
                              dependency_snapshot, snapshot_equal)


class MetricsApiBase:
    """Mixin for QueryAPI: self.store, self.ent, self._env and
    self._snapshot_limitations are provided by the host class
    (declared below for static checkers only)."""

    store: Any
    ent: str

    def _env(self, operation: str, data: Any, status: str = "ok",
             limitations: list[str] | None = None) -> dict:
        raise NotImplementedError

    def _snapshot_limitations(self) -> list[str]:
        raise NotImplementedError

    def metric_describe(self, metric: str | None = None) -> dict:
        op = "metric_describe"
        if metric and metric not in METRICS:
            near = {k: v for k, v in NOT_REGISTERED.items()
                    if metric.lower() in k}
            return self._env(op, {
                "refusal": f"metric {metric!r} is not registered",
                "registered": sorted(METRICS),
                "explicitly_not_registered": near or NOT_REGISTERED,
            }, status="no_data",
                limitations=["do not invent metrics: only registered "
                             "definitions may be computed"])
        return self._env(op, {
            "metrics": describe(metric),
            "explicitly_not_registered": NOT_REGISTERED
            if metric is None else None,
        })

    def metric_query(self, metric: str, date_from: str | None = None,
                     date_to: str | None = None,
                     group_by: str | None = None,
                     top_n: int | None = None,
                     customer_id: str | None = None,
                     recon_kind: str | None = None) -> dict:
        op = "metric_query"
        if metric not in METRICS:
            near = {k: v for k, v in NOT_REGISTERED.items()
                    if metric.lower() in k or k in metric.lower()}
            return self._env(op, {
                "refusal": f"metric {metric!r} is not registered",
                "registered": sorted(METRICS),
                "explicitly_not_registered": near or None,
            }, status="no_data",
                limitations=["do not invent metrics: only registered "
                             "definitions may be computed"])
        try:
            res = compute(self.store.con, self.ent, metric,
                          date_from=date_from, date_to=date_to,
                          group_by=group_by, top_n=top_n,
                          customer_id=customer_id,
                          recon_kind=recon_kind)
        except MetricError as e:
            return self._env(op, {"refusal": str(e),
                                  "registered": sorted(METRICS)},
                             status="no_data",
                             limitations=["governed refusal: query is "
                                          "answerable only as defined"])
        lim = list(res["limitations"]) + self._snapshot_limitations()
        return self._env(op, {**res["data"],
                              "evidence_ids": res["evidence_ids"]},
                         status=res["status"], limitations=lim)

    def metric_snapshot(self, metric: str,
                        compare_snapshot: dict | None = None) -> dict:
        """Dependency snapshot for analytical-memory reuse (CD3-003).

        With `compare_snapshot`, returns whether a previously computed
        artifact's supporting knowledge is unchanged plus the reasons it
        is not; without it, returns the current snapshot to store
        alongside a new result."""
        op = "metric_snapshot"
        try:
            snap = dependency_snapshot(self.store.con, self.ent, metric)
        except MetricError as e:
            return self._env(op, {"refusal": str(e),
                                   "registered": sorted(METRICS)},
                             status="no_data")
        if compare_snapshot is None:
            return self._env(op, snap)
        ok, reasons = snapshot_equal(compare_snapshot, snap)
        return self._env(op, {
            "metric": metric, "valid": ok, "reasons": reasons,
            "current_snapshot": snap,
            "policy": ("reuse an analytical result only while this "
                       "snapshot is unchanged; a changed snapshot means "
                       "recompute before answering")})

    def metric_compare(self, metric: str, period_a_from: str,
                       period_a_to: str, period_b_from: str,
                       period_b_to: str) -> dict:
        op = "metric_compare"
        try:
            res = compare(self.store.con, self.ent, metric,
                          a_from=period_a_from, a_to=period_a_to,
                          b_from=period_b_from, b_to=period_b_to)
        except MetricError as e:
            return self._env(op, {"refusal": str(e),
                                  "registered": sorted(METRICS)},
                             status="no_data",
                             limitations=["governed refusal: query is "
                                          "answerable only as defined"])
        lim = list(res["limitations"]) + self._snapshot_limitations()
        return self._env(op, {**res["data"],
                              "evidence_ids": res["evidence_ids"]},
                         status=res["status"], limitations=lim)
