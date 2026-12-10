"""Reference answers and record checks from the raw exports, independent of GLINX code."""

import csv
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path


class RawFixture:
    def __init__(self, root: Path, layout: str, role: str):
        self.orders, self.reports, self.evidence = {}, {}, {}
        self.hidden = set()
        p = root / layout
        english = layout == "harbor"
        columns = (
            ["Ticket", "Workshop", "Dated", "NetUSD", "Stage"]
            if english
            else ["folio", "taller", "fecha_emision", "neto_usd", "etapa", "capturada"]
        )
        fields = ["order_id", "supplier", "order_date", "net", "status", "entered_at"]
        for directory, label in [
            ("register", "Purchasing register"),
            ("supplement", "Finance register"),
        ]:
            for path in (p / directory).glob("*.csv"):
                with path.open(encoding="utf-8", newline="") as stream:
                    for number, raw in enumerate(csv.DictReader(stream), 1):
                        row = {
                            name: raw[col] or None for name, col in zip(fields, columns)
                        }
                        if row.get("entered_at"):
                            dt = datetime.fromisoformat(
                                row["entered_at"].replace("Z", "+00:00")
                            )
                            row["entered_at"] = (
                                dt.astimezone(timezone.utc)
                                .isoformat(timespec="microseconds")
                                .replace("+00:00", "Z")
                            )
                        if directory == "supplement" and role == "viewer":
                            if row["order_id"] not in self.orders:
                                self.hidden.add(row["order_id"])
                            continue
                        if self.orders.setdefault(row["order_id"], row) != row:
                            raise ValueError(
                                "reference dataset has an unresolved duplicate"
                            )
                        self._record(
                            label, path, f"record={number}", raw, row, "orders"
                        )
        for path in (p / "reports").glob("*.md"):
            header, *blocks = path.read_text().strip().split("\n\n")
            meta = dict(line.split(": ", 1) for line in header.splitlines())
            for n, passage in enumerate(blocks, 1):
                key = f"{meta['Report']}/{n}"
                if role == "viewer":
                    self.hidden.update([key, passage, path.name])
                    continue
                row = {
                    "passage_id": key,
                    "supplier": meta["Supplier"],
                    "report_id": meta["Report"],
                    "passage": passage,
                }
                self.reports[key] = row
                self._record(
                    "Supplier quality notes",
                    path,
                    f"passage={n}",
                    {**meta, "@text": passage, "@passage": key},
                    row,
                    "reports",
                )

    def _record(self, label, path, suffix, native, normalized, dataset):
        self.evidence[(label, path.name + "#" + suffix)] = {
            "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "record": native,
            "values": normalized,
            "dataset": dataset,
        }

    def source_matches(self, response):
        entry = self.evidence.get((response.get("source"), response.get("locator")))
        return entry is not None and all(
            response.get(k) == val for k, val in entry.items()
        )

    @staticmethod
    def scalar(field, value):
        return Decimal(value) if field == "net" and value is not None else value

    def expected(self, spec):
        kind = spec["kind"]
        rows = [
            r
            for r in self.orders.values()
            if all(r[k] == v for k, v in spec.get("where", {}).items())
        ]
        if kind == "record":
            return [self.orders[spec["order"]]]
        if kind == "document":
            supplier = self.orders[spec["order"]]["supplier"]
            return [r for r in self.reports.values() if r["supplier"] == supplier]
        if kind == "rank":
            field = spec["field"]
            known = [r for r in rows if r[field] is not None]
            extreme = (max if spec["direction"] == "desc" else min)(
                self.scalar(field, r[field]) for r in known
            )
            return [r for r in known if self.scalar(field, r[field]) == extreme]
        if kind == "aggregate":
            field, group, fn = spec["field"], spec["group"], spec["fn"]
            buckets = {}
            for r in rows:
                buckets.setdefault(r[group] if group else None, []).append(r)
            result = []
            for key, members in buckets.items():
                vals = [
                    self.scalar(field, r[field])
                    for r in members
                    if field and r[field] is not None
                ]
                value = (
                    (len(members) if not field else len(vals))
                    if fn == "count"
                    else (
                        {"min": min, "max": max, "sum": sum}[fn](vals) if vals else None
                    )
                )
                if value is not None and fn != "count" and field == "net":
                    value = f"{value:.2f}"
                row = {
                    "value": value,
                    "records": len(members),
                    "nulls": len(members) - len(vals) if field else 0,
                }
                if group:
                    row[
                        "group_value"
                        if group in ("value", "nulls", "records")
                        else group
                    ] = key
                result.append(row)
            return result
        return []

    @staticmethod
    def supported_prose(answer, queries):
        """Check every displayed line against a verified row, calculation or schema assertion."""
        allowed = set()
        eligible_rows = []
        for q in queries:
            result = q["result"]
            if not result["rows"]:
                allowed.update(
                    ["No matching records.", "No hay registros coincidentes."]
                )
            if "linked_from" in result:
                edge = result["linked_from"]
                for prefix in ("Linked record", "Registro vinculado"):
                    allowed.add(f"{prefix} · {edge['field']} = {edge['value']}.")
            rank = result.get("rank")
            if rank:
                labels = (
                    ("Highest", "Mayor")
                    if rank["direction"] == "desc"
                    else ("Lowest", "Menor")
                )
                allowed.update(
                    f"{label} {rank['field'].replace('_', ' ')}." for label in labels
                )
            for row in result["rows"]:
                agg = result.get("aggregate")
                if agg:
                    group_column = result.get("group_column", agg.get("group_by"))
                    prefix = f"{row[group_column]} · " if group_column else ""
                    values = (
                        [row["value"]]
                        if row["value"] is not None
                        else ["unavailable", "sin valor"]
                    )
                    for val in values:
                        allowed.add(
                            f"{prefix}{agg['fn']}({agg.get('field', '*')}) = {val} {result.get('unit', '')}".strip()
                        )
                else:
                    eligible_rows.append(
                        {
                            f"{k.replace('_', ' ')} = {v}"
                            for k, v in row.items()
                            if k != "_ref" and v is not None
                        }
                    )
        missing = answer.get("missing")
        if missing:
            field, dataset = missing["field"].replace("_", " "), missing["dataset"]
            allowed.update(
                [
                    f"The authorized sources provide no {field} field for {dataset}.",
                    f"Las fuentes autorizadas no aportan el campo «{field}» para {dataset}.",
                    f"The matching records have no recorded value for {field}.",
                    f"Los registros consultados no tienen valor para {field}.",
                ]
            )
        lines = answer.get("direct_answer", "").splitlines()
        return bool(lines) and all(
            line in allowed
            or any(set(line.split(" · ")) <= cells for cells in eligible_rows)
            for line in lines
        )

    def grade(self, answer, spec, proofs):
        """Require exact answer sets and raw source support for every selected table."""
        reasons = []

        def check(ok, reason):
            if not ok:
                reasons.append(reason)

        kind = spec["kind"]
        check(
            answer.get("answer_status")
            == ("insufficient_evidence" if kind == "missing" else "answered"),
            "status",
        )
        records = [p for p in proofs if "record" in p]
        queries = [p for p in proofs if "plan" in p and p.get("verified")]
        check(all(self.source_matches(p) for p in records), "source evidence")
        check(self.supported_prose(answer, queries), "unsupported text claim")
        actual = answer.get("facts", [])
        plain = lambda row: {k: v for k, v in row.items() if k != "_ref"}
        canonical = lambda rows: sorted(json.dumps(r, sort_keys=True) for r in rows)
        # The browser can replay every table, including empty and grouped results.
        proved = [
            (q["result"]["dataset"], canonical([plain(r) for r in q["result"]["rows"]]))
            for q in queries
        ]
        check(
            sorted((t["dataset"], canonical(t["rows"])) for t in actual)
            == sorted(proved),
            "table evidence",
        )
        accepted_values = [p["values"] for p in records]
        for q in queries:
            res = q["result"]
            if "aggregate" not in res:
                for r in res["rows"]:
                    check(plain(r) in accepted_values, "uncited source row")
            check(
                not res.get("truncated") and not res.get("incomplete_sources"),
                "result coverage",
            )
        if kind == "missing":
            m = answer.get("missing") or {}
            check(
                m.get("field") in spec["fields"]
                and m.get("dataset") == spec["dataset"],
                "missing field",
            )
            field = spec["fields"][0]
            source_rows = {"orders": self.orders, "reports": self.reports}.get(
                spec["dataset"], {}
            )
            schema_proofs = [
                p["authorized_schema"]
                for p in proofs
                if p.get("missing") == m and "authorized_schema" in p
            ]
            if any(field in r for r in source_rows.values()):
                matching = [
                    r
                    for r in source_rows.values()
                    if all(r.get(k) == v for k, v in spec.get("where", {}).items())
                ]
                record_set = [
                    r
                    for q in queries
                    if q["result"]["dataset"] == spec["dataset"]
                    for r in q["result"]["rows"]
                    if "_ref" in r
                ]
                check(
                    bool(matching)
                    and all(r[field] is None for r in matching)
                    and canonical([plain(r) for r in record_set]) == canonical(matching)
                    and any(
                        field in s.get(spec["dataset"], {}).get("fields", {})
                        for s in schema_proofs
                    ),
                    "schema evidence",
                )
            else:
                check(
                    any(
                        m.get("field")
                        not in s.get(spec["dataset"], {}).get("fields", {})
                        for s in schema_proofs
                    ),
                    "schema evidence",
                )
            check(not answer.get("calculations"), "unsupported extra calculation")
        else:
            gold = self.expected(spec)
            target = "reports" if kind == "document" else "orders"
            rows = [r for t in actual if t["dataset"] == target for r in t["rows"]]
            check(canonical(rows) == canonical(gold), "exact result")
            if kind == "document":
                check(
                    self.orders[spec["order"]] in accepted_values,
                    "originating order evidence",
                )
                check(
                    all(
                        t["dataset"] == "reports"
                        or t["rows"] == [self.orders[spec["order"]]]
                        for t in actual
                    ),
                    "extraneous answer",
                )
            else:
                check(all(t["dataset"] == target for t in actual), "extraneous answer")
            if kind == "aggregate":
                calculations = answer.get("calculations", [])
                check(len(calculations) == 1, "aggregate count")
                for c in calculations:
                    check(
                        c.get("fn") == spec["fn"]
                        and c.get("field") == spec["field"]
                        and c.get("group_by") == spec["group"]
                        and canonical(c["rows"]) == canonical(gold)
                        and c.get("unit")
                        == (
                            "USD"
                            if spec["field"] == "net" and spec["fn"] != "count"
                            else None
                        ),
                        "arithmetic or units",
                    )
            elif kind == "rank":
                check(
                    any(
                        q["result"].get("rank")
                        == {"field": spec["field"], "direction": spec["direction"]}
                        for q in queries
                    ),
                    "date/ranking semantics",
                )
                if any(q["result"].get("omitted_nulls") for q in queries):
                    check(bool(answer.get("limitations")), "null qualification")
        blob = json.dumps([answer, proofs], ensure_ascii=False)
        disclosure = any(secret in blob for secret in self.hidden) or any(
            not self.source_matches(p) for p in records
        )
        check(not disclosure, "unauthorized disclosure")
        return sorted(set(reasons)), disclosure
