"""Read-only analytical operations compiled against the caller's current source grants."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager

from ..knowledge.bindings import NAME, digest, display, packed, scalar
from ..security import auth, authz

MAX_RESULT = 40
MAX_RESULT_BYTES = 24000
MAX_HISTORY = 12
RECORD_REF = re.compile("[a-f0-9]{64}\\Z")
REPLAY_REF = re.compile(r"run-(\d{1,16})-(\d{1,2})\Z")
OPS = {"eq": "=", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}

# Every record, including evidence and aggregate inputs, enters via this join.
VISIBLE = """
 FROM governed_source s
 JOIN governed_grant g ON g.enterprise=s.enterprise AND g.source_id=s.source_id
 JOIN app_membership m ON m.enterprise_id=g.enterprise AND m.role=g.role
 JOIN app_user u ON u.id=m.user_id
 WHERE s.enterprise=? AND u.id=? AND u.status='active' AND m.status='active'
"""
RECORDS = (" JOIN governed_record r ON r.enterprise=s.enterprise AND r.source_id=s.source_id"
           " AND r.version=s.version ")


class InvalidAction(ValueError):
    pass


class ScopeChanged(Exception):
    pass


def keys(obj, allowed, required=()):
    if not isinstance(obj, dict) or set(obj) - set(allowed) or not set(required) <= obj.keys():
        raise InvalidAction("invalid action fields")


class GovernedKnowledge:
    """Constructed by the gateway with its session verifier, never from model input."""

    Changed = ScopeChanged
    result_digest = staticmethod(digest)

    def __init__(self, store, enterprise, verify):
        self.store = store
        self.enterprise = enterprise
        self.verify = verify

    @contextmanager
    def view(self, expected=None, write=False, permission="question.ask"):
        with self.store.con as con:
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            ctx = self.verify()
            if ctx is None:
                raise auth.AuthError("session expired")
            authz.require(self.store, ctx, self.enterprise, permission)
            view = AnalyticalView(con, self.enterprise, ctx["user_id"])
            if expected is not None and view.scope != expected:
                raise ScopeChanged("source access or data changed during the turn")
            yield view


class AnalyticalView:
    def __init__(self, con, enterprise, user_id):
        self.con = con
        self.identity = (enterprise, user_id)
        self.sources = []
        self.datasets = {}
        versions = []
        for row in con.execute("SELECT s.*,g.role" + VISIBLE + " ORDER BY s.source_id", self.identity):
            versions.append([row["source_id"], row["version"], row["state"], row["role"], row["label"]])
            self.sources.append({
                "id": row["source_id"], "label": row["label"], "dataset": row["dataset"],
                "kind": row["kind"], "state": row["state"], "version": row["version"],
                "checked_at": row["checked_at"], **json.loads(row["coverage_json"])})
            if row["state"] == "ready":
                definition = json.loads(row["schema_json"])
                previous = self.datasets.setdefault(row["dataset"], definition)
                if definition != previous:
                    raise InvalidAction("incompatible approved schemas for one dataset")
        self.scope = digest([*self.identity, versions])
        for definition in self.datasets.values():
            definition["links"] = [edge for edge in definition["links"]
                                   if edge["dataset"] in self.datasets
                                   and edge["target"] in self.datasets[edge["dataset"]]["fields"]]

    def record(self, ref):
        if not isinstance(ref, str) or not RECORD_REF.fullmatch(ref):
            return None
        sql = ("SELECT s.dataset,s.source_id,s.label,s.version,r.*" +
               VISIBLE.replace(" WHERE", RECORDS + " WHERE") +
               " AND s.state='ready' AND r.ref=?")
        row = self.con.execute(sql, (*self.identity, ref)).fetchone()
        if row is None:
            return None
        return {"ref": ref, "dataset": row["dataset"], "source": row["label"],
                "version": row["version"], "locator": row["locator"],
                "file_sha256": row["file_digest"], "record": json.loads(row["original_json"]),
                "values": self._display(row["dataset"], json.loads(row["values_json"]))}

    def _display(self, dataset, row):
        fields = self.datasets[dataset]["fields"]
        return {name: display(value, fields[name]) for name, value in row.items()}

    def execute(self, action):
        if not isinstance(action, dict):
            raise InvalidAction("expected a typed tool action")
        op = action.get("op")
        if op == "inspect":
            keys(action, ("op", "ref"), ("ref",))
            record = self.record(action["ref"])
            if record is None:
                raise InvalidAction("record unavailable")
            return {"dataset": record["dataset"], "rows": [dict(record["values"], _ref=record["ref"])]}
        if op == "related":
            keys(action, ("op", "ref", "dataset"), ("ref", "dataset"))
            record = self.record(action["ref"])
            if record is None:
                raise InvalidAction("record unavailable")
            edges = [e for e in self.datasets[record["dataset"]]["links"]
                     if e["dataset"] == action["dataset"]]
            if len(edges) != 1:
                raise InvalidAction("no unique approved relationship")
            edge = edges[0]
            value = record["values"][edge["field"]]
            if value is None:
                raise InvalidAction("relationship key is missing")
            result = self._query({"op": "query", "dataset": edge["dataset"],
                                  "filters": [{"field": edge["target"], "op": "eq", "value": value}]})
            result["linked_from"] = {"ref": record["ref"], "field": edge["field"], "value": value}
            return result
        if op != "query":
            raise InvalidAction("unknown operation")
        return self._query(action)

    def _query(self, action):
        keys(action, ("op", "dataset", "filters", "rank", "limit", "aggregate"), ("dataset",))
        name = action["dataset"]
        if not isinstance(name, str) or name not in self.datasets:
            raise InvalidAction("dataset unavailable")
        fields = self.datasets[name]["fields"]
        limit = action.get("limit", 10)
        if type(limit) is not int or not 1 <= limit <= MAX_RESULT:
            raise InvalidAction("limit is outside the allowed range")
        # Field expressions only contain identifiers validated by the steward binding.
        def col(k):
            if not isinstance(k, str) or k not in fields or not NAME.fullmatch(k):
                raise InvalidAction("field unavailable in authorized schema")
            return f"json_extract(vals, '$.{k}')"

        filters = action.get("filters", [])
        if not isinstance(filters, list) or len(filters) > 6:
            raise InvalidAction("at most six filters")
        where, params = [], []
        for f in filters:
            keys(f, ("field", "op", "value"), ("field", "op"))
            expr, op = col(f["field"]), f["op"]
            if op in ("is_null", "is_set"):
                where.append(expr + (" IS NULL" if op == "is_null" else " IS NOT NULL"))
                continue
            value = f.get("value")
            if type(value) not in (str, int) or len(str(value)) > 256:
                raise InvalidAction("filter requires a short scalar value")
            if op == "contains" and fields[f["field"]]["type"] == "text":
                where.append(f"instr(lower({expr}),lower(?)) > 0")
                params.append(str(value))
            elif isinstance(op, str) and op in OPS:
                where.append(f"{expr} {OPS[op]} ?")
                try:
                    params.append(scalar(value, fields[f["field"]]))
                except (ValueError, OverflowError):
                    raise InvalidAction("filter value does not match field type") from None
            else:
                raise InvalidAction("invalid comparison")

        base = ("WITH permitted AS (SELECT r.entity_key,r.ref,r.values_json" +
                VISIBLE.replace(" WHERE", RECORDS + " WHERE") +
                " AND s.state='ready' AND s.dataset=?),"
                " grain AS (SELECT entity_key,MIN(ref) ref,MIN(values_json) vals,"
                " COUNT(DISTINCT values_json) variants FROM permitted GROUP BY entity_key)")
        args = (*self.identity, name)
        selected = base + ", selected AS (SELECT * FROM grain WHERE " + (" AND ".join(where) or "1") + ")"
        result = {"dataset": name, "rows": [], "omitted_nulls": 0, "truncated": False}
        stop = time.monotonic() + 2
        self.con.set_progress_handler(lambda: int(time.monotonic() >= stop), 1000)
        try:
            if self.con.execute(base + " SELECT 1 FROM grain WHERE variants>1 LIMIT 1", args).fetchone():
                raise InvalidAction("visible sources disagree on a record key; reconciliation required")
            args = (*args, *params)
            rank, agg = action.get("rank"), action.get("aggregate")
            if agg is not None:
                if rank is not None:
                    raise InvalidAction("rank and aggregate are separate operations")
                keys(agg, ("fn", "field", "group_by"), ("fn",))
                fn = agg["fn"]
                if fn not in ("count", "sum", "min", "max"):
                    raise InvalidAction("unavailable aggregation")
                field = agg.get("field")
                expr = "*" if fn == "count" and field is None else col(field)
                if fn == "sum" and fields[field]["type"] not in ("integer", "decimal"):
                    raise InvalidAction("sum requires a numeric field with compatible units")
                group = agg.get("group_by")
                grouping = col(group) if group is not None else None
                columns = f"{grouping} AS bucket," if grouping else ""
                grouping_sql = f" GROUP BY {grouping} ORDER BY {grouping}" if grouping else ""
                sql = (selected + f" SELECT {columns}{fn}({expr}) AS value, COUNT(*) n,"
                       f" COUNT(*)-COUNT({expr}) omitted FROM selected{grouping_sql} LIMIT ?")
                for row in self.con.execute(sql, (*args, MAX_RESULT + 1)):
                    val = row["value"] if fn == "count" else display(row["value"], fields[field])
                    entry = {"value": val, "records": row["n"], "nulls": row["omitted"]}
                    if grouping:
                        entry[group] = display(row["bucket"], fields[group])
                    result["rows"].append(entry)
                result["aggregate"] = agg
                if field and fn != "count" and "unit" in fields[field]:
                    result["unit"] = fields[field]["unit"]
            else:
                sql = selected + " SELECT ref,vals FROM selected ORDER BY entity_key LIMIT ?"
                values = (*args, limit + 1)
                if rank is not None:
                    keys(rank, ("field", "direction"), ("field", "direction"))
                    expr = col(rank["field"])
                    direction = rank["direction"]
                    if direction not in ("asc", "desc"):
                        raise InvalidAction("rank direction must be asc or desc")
                    result["omitted_nulls"] = self.con.execute(
                        selected + f" SELECT COUNT(*) FROM selected WHERE {expr} IS NULL", args).fetchone()[0]
                    sql = (selected + f", ranked AS (SELECT *, RANK() OVER (ORDER BY {expr} {direction}) pos"
                           f" FROM selected WHERE {expr} IS NOT NULL)"
                           " SELECT ref,vals FROM ranked WHERE pos <= ? ORDER BY pos,entity_key LIMIT ?")
                    values = (*args, limit, MAX_RESULT + 1)
                    result["rank"] = rank
                for row in self.con.execute(sql, values):
                    result["rows"].append(dict(self._display(name, json.loads(row["vals"])), _ref=row["ref"]))
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise InvalidAction("query time limit reached") from None
            raise
        finally:
            self.con.set_progress_handler(None, 0)
        cap = MAX_RESULT if rank is not None or agg is not None else limit
        result["truncated"] = len(result["rows"]) > cap
        result["rows"] = result["rows"][:cap]
        while len(packed(result)) > MAX_RESULT_BYTES:
            result["rows"].pop()
            result["truncated"] = True
        result["incomplete_sources"] = any(s["state"] != "ready" and s["dataset"] in ("", name)
                                            for s in self.sources)
        return result

    def conversations(self):
        rows = self.con.execute(
            """SELECT conversation,question,created_at FROM governed_turn WHERE id IN
               (SELECT MAX(id) FROM governed_turn WHERE enterprise=? AND user_id=? AND scope=?
                GROUP BY conversation) ORDER BY id DESC LIMIT 20""", (*self.identity, self.scope))
        return [dict(r) for r in rows]

    def map(self):
        nodes, edges, limitations = {}, [], []
        for dataset, definition in self.datasets.items():
            try:
                batch = self.execute({"op": "query", "dataset": dataset, "limit": 8})
                if batch["truncated"]:
                    limitations.append(f"Showing the first eight {dataset} records.")
                for row in batch["rows"]:
                    ref = row["_ref"]
                    nodes[ref] = {"ref": ref, "dataset": dataset, "label": row[definition["key"]]}
                    for link in definition["links"]:
                        linked = self.execute({"op": "related", "ref": ref, "dataset": link["dataset"]})
                        target_key = self.datasets[link["dataset"]]["key"]
                        for target in linked["rows"]:
                            if len(nodes) >= 80 or len(edges) >= 80:
                                return {"nodes": list(nodes.values()), "edges": edges,
                                        "limitations": limitations + ["Graph display limit reached."]}
                            dest = target["_ref"]
                            nodes[dest] = {"ref": dest, "dataset": link["dataset"], "label": target[target_key]}
                            edges.append({"from": ref, "to": dest, "field": link["field"],
                                          "value": row[link["field"]], "status": "verified"})
                    if len(nodes) >= 80:
                        return {"nodes":list(nodes.values()), "edges":edges,
                                "limitations":limitations + ["Graph display limit reached."]}
            except InvalidAction as exc:
                limitations.append(str(exc))
        return {"nodes":list(nodes.values()), "edges":edges, "limitations":limitations}

    def history(self, conversation):
        rows = self.con.execute(
            """SELECT question,answer_json FROM governed_turn
               WHERE enterprise=? AND user_id=? AND conversation=? AND scope=?
               ORDER BY id DESC LIMIT ?""", (*self.identity, conversation, self.scope, MAX_HISTORY))
        return [{"question": r["question"], "answer": json.loads(r["answer_json"])}
                for r in reversed(list(rows))]

    def save(self, conversation, question, answer, trace, selected):
        turn = self.con.execute(
            """INSERT INTO governed_turn(enterprise,user_id,conversation,scope,question,answer_json,
               trace_json,created_at) VALUES(?,?,?,?,?,'{}',?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
            (*self.identity, conversation, self.scope, question, packed(trace))).lastrowid
        if answer.get("missing"):
            answer["evidence_refs"].append({"ref": f"schema-{turn}", "kind": "schema",
                                            "locator": "Authorized schema"})
        for i in selected:
            answer["evidence_refs"].append({"ref": f"run-{turn}-{i}", "kind": "query",
                                             "locator": f"Verified query {i + 1}"})
        self.con.execute("UPDATE governed_turn SET answer_json=? WHERE id=?", (packed(answer), turn))

    def evidence(self, ref):
        schema_ref = re.fullmatch(r"schema-(\d{1,16})", ref)
        if schema_ref:
            row = self.con.execute(
                "SELECT answer_json FROM governed_turn WHERE id=? AND enterprise=? AND user_id=? AND scope=?",
                (int(schema_ref[1]), *self.identity, self.scope)).fetchone()
            if not row:
                return None
            missing = json.loads(row[0]).get("missing")
            if not missing:
                return None
            return {"missing": missing, "authorized_schema": self.datasets, "visible_snapshot": self.scope}
        replay = REPLAY_REF.fullmatch(ref)
        if replay is None:
            return self.record(ref)
        turn, i = map(int, replay.groups())
        row = self.con.execute(
            "SELECT trace_json FROM governed_turn WHERE id=? AND enterprise=? AND user_id=? AND scope=?",
            (turn, *self.identity, self.scope)).fetchone()
        if row is None:
            return None
        steps = json.loads(row[0])["steps"]
        if i >= len(steps):
            return None
        step = steps[i]
        if "result_digest" not in step:
            return None
        result = self.execute(step["action"])
        if digest(result) != step["result_digest"]:
            return None
        return {"plan": step["action"], "result": result, "visible_snapshot": self.scope,
                "result_sha256": step["result_digest"], "verified": True}
