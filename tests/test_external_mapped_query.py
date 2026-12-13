import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from tests.public_fixtures import fixture
from tests.public_fixtures import MEMBERS
from workbench.core import Conflict, Invalid
from workbench.api import make_server
import workbench.mapped_query as mapped_query
from workbench.runtime import IntegratedRuntime
from workbench.tri_source import compile_export


def multi_table_fixture():
    bundle, grant = fixture()
    catalog = next(s for s in bundle["scopes"] if s["kind"] == "catalog")
    by_id = {r["id"]: r for r in catalog["records"]}
    by_id["configuration"]["payload"].setdefault("foreign_keys", []).append({
        "target": dict(kind="catalog", instance="synthetic", scope="sample_alpha-catalog", id="tool"),
        "columns": ["tool_id"], "target_columns": ["tool_id"],
    })
    by_id["configuration"]["payload"]["columns"] = [
        dict(name="tool_id", type="TEXT", pk_position=1, nullable=False),
        dict(name="revision", type="INTEGER", pk_position=2, nullable=False),
    ]
    by_id["measurement"]["payload"]["columns"].insert(0,
        dict(name="reading_id", type="INTEGER", pk_position=1, nullable=False))
    catalog["records"].append(dict(
        id="tool", version="1", locator="synthetic:tool", title="tool",
        payload=dict(columns=[dict(name="tool_id", type="TEXT", pk_position=1, nullable=False),
                              dict(name="family", type="TEXT")]), references=[]))
    return bundle, grant


class MappedQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bundle, self.grant = multi_table_fixture()
        self.compiled = compile_export(self.bundle, self.grant)
        self.snapshot = Path(self.temp.name) / "snapshot.sqlite"
        with closing(sqlite3.connect(self.snapshot)) as db:
            db.executescript("""
                CREATE TABLE measurement(reading_id INTEGER,tool_id TEXT,revision INTEGER,value REAL);
                CREATE TABLE configuration(tool_id TEXT,revision INTEGER);
                CREATE TABLE tool(tool_id TEXT,family TEXT);
                INSERT INTO measurement VALUES (1,'T1',1,2.5),(2,'T1',2,3.5),(3,'T2',1,4.5);
                INSERT INTO configuration VALUES ('T1',1),('T1',2),('T2',1);
                INSERT INTO tool VALUES ('T1','grinder'),('T2','lathe');
            """)
        self.runtime = IntegratedRuntime(self.temp.name + "/runtime", {
            "sample_alpha": dict(grant=self.grant, members=MEMBERS),
        })
        self.runtime.call("c", "sample_alpha", "research.ingest", {"expected": 0, "export": self.bundle})
        record_ids = [r["id"] for r in self.compiled["records"]]
        seeded = self.runtime.call("c", "sample_alpha", "model.seed", {"record_ids": record_ids})["items"]
        for element in seeded:
            if element["kind"] == "relation":
                element["spec"]["cardinality"] = "many_to_one"
        submitted = self.runtime.call("c", "sample_alpha", "model.submit", {"expected": 1, "items": seeded})
        reviewed = self.runtime.call("r", "sample_alpha", "draft.review", {
            "expected": submitted["revision"],
            "fact_ids": [f["id"] for f in self.compiled["facts"]],
            "reason": "Independent synthetic three-table fixture review",
            "model_sha256": submitted["model_sha256"],
        })
        self.runtime.call("p", "sample_alpha", "release.publish", {"expected": reviewed["revision"]})
        self.approved = self.runtime.research.stores["sample_alpha"].published_snapshot("v")
        self.tables = {r["native_id"]: r["id"] for r in self.compiled["records"] if r["kind"] == "catalog"}
        self.properties = {}
        self.grants = {}
        evidence = {e["id"]: e for e in self.compiled["evidence"]}
        facts = self.compiled["facts"]
        elements = self.approved["model"]["elements"]
        for table_name, table_id in self.tables.items():
            cols = {f["object"]["value"]: evidence[f["evidence_ids"][0]]["observed"]["name"]
                    for f in facts if f["predicate"] == "has_physical_column" and f["subject"]["value"] == table_id}
            self.properties[table_name] = {
                e["spec"]["physical_column"]: e["spec"]["property"]
                for e in elements if e["kind"] == "mapping" and e["spec"]["physical_column"] in cols
            }
            record = next(r for r in self.compiled["records"] if r["id"] == table_id)
            self.grants[table_id] = dict(
                release_sha256=self.approved["release_sha256"],
                snapshot_sha256=hashlib.sha256(self.snapshot.read_bytes()).hexdigest(),
                table=table_name, native_table=table_id, source_sha256=record["sha256"],
                authorization_ref=record["authorization_ref"], columns=cols, all_rows_authorized=True,
            )
        self.provider_calls = []

        def provider(principal, project, release_sha256, table_ids):
            self.provider_calls.append((principal, project, release_sha256, tuple(table_ids)))
            return dict(snapshot=self.snapshot, grants={t: self.grants[t] for t in table_ids})

        self.runtime.snapshot_providers["sample_alpha"] = provider
        self.request = {
            "release_sha256": self.approved["release_sha256"],
            "tables": [self.tables[x] for x in ("measurement", "configuration", "tool")],
            "joins": [],
            "select": {}, "row_limit": 10, "limit": 10,
        }
        m, r, t = (self.tables[x] for x in ("measurement", "configuration", "tool"))
        mp, rp, tp = (self.properties[x] for x in ("measurement", "configuration", "tool"))
        fk_facts = {f["id"]: f for f in facts if f["predicate"] == "declared_foreign_key"}
        relation_by_fact = {fact_id: e for e in elements if e["kind"] == "relation" for fact_id in e["support"]}
        mr_fact = next(i for i, f in fk_facts.items() if f["subject"]["value"] == m and f["object"]["value"] == r)
        rt_fact = next(i for i, f in fk_facts.items() if f["subject"]["value"] == r and f["object"]["value"] == t)
        self.request["joins"] = [
            dict(relation=relation_by_fact[mr_fact]["id"], left_table=m, right_table=r,
                 left_keys=[mp[self._column_uri(m, "tool_id")], mp[self._column_uri(m, "revision")]],
                 right_keys=[rp[self._column_uri(r, "tool_id")], rp[self._column_uri(r, "revision")]]),
            dict(relation=relation_by_fact[rt_fact]["id"], left_table=r, right_table=t,
                 left_keys=[rp[self._column_uri(r, "tool_id")]], right_keys=[tp[self._column_uri(t, "tool_id")]]),
        ]
        self.request["select"] = {
            m: [mp[self._column_uri(m, "value")]],
            r: [rp[self._column_uri(r, "revision")]],
            t: [tp[self._column_uri(t, "family")]],
        }

    @staticmethod
    def _column_uri(table_id, name):
        from urllib.parse import quote
        return table_id + ":column:" + quote(name, safe="")

    def test_integrated_three_table_query_matches_independent_sql(self):
        result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "observed_snapshot_multi_join")
        self.assertEqual(result["total"], 3)
        self.assertFalse(result["identity_certified"])
        self.assertFalse(result["execution_authorized"])
        actual = sorted((row["values"][self.tables["measurement"]][self.properties["measurement"][self._column_uri(self.tables["measurement"], "value")]],
                         row["values"][self.tables["configuration"]][self.properties["configuration"][self._column_uri(self.tables["configuration"], "revision")]],
                         row["values"][self.tables["tool"]][self.properties["tool"][self._column_uri(self.tables["tool"], "family")]])
                        for row in result["rows"])
        with closing(sqlite3.connect(self.snapshot)) as db:
            expected = sorted(db.execute("""
                SELECT m.value,r.revision,t.family FROM measurement m
                JOIN configuration r ON m.tool_id=r.tool_id AND m.revision=r.revision
                JOIN tool t ON r.tool_id=t.tool_id
            """).fetchall())
        self.assertEqual(actual, expected)
        self.assertTrue(all(row["provenance"]["evidence_ids"] for row in result["rows"]))
        self.assertEqual(result["rows"][0]["provenance"]["release_sha256"], self.approved["release_sha256"])
        self.assertEqual(set(result["rows"][0]["provenance"]["source_records"]), set(self.request["tables"]))
        self.assertEqual(len(self.provider_calls), 1)
        self.assertEqual(self.provider_calls[0][0:2], ("v", "sample_alpha"))

    def test_multi_table_query_verifies_and_opens_snapshot_once(self):
        with patch.object(mapped_query, "verified_snapshot", wraps=mapped_query.verified_snapshot) as verified, \
             patch.object(mapped_query, "read_projection", wraps=mapped_query.read_projection) as projections:
            result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "observed_snapshot_multi_join")
        verified.assert_called_once()
        self.assertEqual(projections.call_count, 3)
        snapshots = [call.kwargs["snapshot"] for call in projections.call_args_list]
        self.assertEqual(len({id(snapshot) for snapshot in snapshots}), 1)
        self.assertEqual(len({id(snapshot.connection) for snapshot in snapshots}), 1)

    def test_real_http_client_runs_mapped_query(self):
        tokens = {principal: principal * 40 for principal in ("c", "r", "p", "v")}
        server = make_server(self.runtime, tokens)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                conn.request("POST", "/v1/projects/sample_alpha/operations/mapped.query", json.dumps(self.request), {
                    "Content-Type": "application/json", "Authorization": "Bearer " + tokens["v"],
                })
                response = conn.getresponse()
                body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(body["status"], "observed_snapshot_multi_join")
            self.assertEqual(body["total"], 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_published_snapshot_cache_rechecks_state_and_audit_pins(self):
        store = self.runtime.research.stores["sample_alpha"]
        store._active_snapshot_cache = None
        with patch.object(store, "_active", wraps=store._active) as validate_active:
            first = store.published_snapshot("v")
            second = store.published_snapshot("v")
        self.assertEqual(first["release_sha256"], second["release_sha256"])
        self.assertEqual(validate_active.call_count, 1)
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("UPDATE audit SET detail='{}' WHERE operation='publish'")
            db.commit()
        with self.assertRaises(Invalid):
            store.published_snapshot("v")

    def test_untrusted_snapshot_fields_and_malformed_plan_never_reach_provider(self):
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", dict(self.request, snapshot=str(self.snapshot)))
        malformed = dict(self.request, tables=[self.tables["tool"], {"table": "injection"}])
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", malformed)
        disconnected = dict(self.request, joins=self.request["joins"][:1])
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", disconnected)
        over_budget = dict(self.request, row_limit=101)
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", over_budget)
        self.assertEqual(self.provider_calls, [])

    def _refresh_snapshot_pin(self):
        sha = hashlib.sha256(self.snapshot.read_bytes()).hexdigest()
        for grant in self.grants.values():
            grant["snapshot_sha256"] = sha

    def test_missing_composite_fk_column_is_rejected(self):
        malformed = json.loads(json.dumps(self.request))
        malformed["joins"][0]["left_keys"] = malformed["joins"][0]["left_keys"][:1]
        malformed["joins"][0]["right_keys"] = malformed["joins"][0]["right_keys"][:1]
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", malformed)
        self.assertEqual(len(self.provider_calls), 1)

    def test_null_primary_key_abstains_with_no_rows(self):
        with closing(sqlite3.connect(self.snapshot)) as db:
            db.execute("UPDATE measurement SET reading_id=NULL WHERE reading_id=1")
            db.commit()
        self._refresh_snapshot_pin()
        result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "abstain")
        self.assertEqual(result["reason"], "table_identity_projection_incomplete")
        self.assertEqual(result["rows"], [])

    def test_row_budget_overrun_abstains_with_no_partial_results(self):
        with closing(sqlite3.connect(self.snapshot)) as db:
            db.executemany("INSERT INTO measurement VALUES (?,?,?,?)", [
                (n, "T1", n, float(n)) for n in range(10, 111)
            ])
            db.commit()
        self._refresh_snapshot_pin()
        result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "abstain")
        self.assertEqual(result["reason"], "table_identity_projection_incomplete")
        self.assertEqual(result["rows"], [])

    def test_runtime_key_type_mismatch_abstains(self):
        with closing(sqlite3.connect(self.snapshot)) as db:
            db.execute("UPDATE measurement SET revision='unknown' WHERE reading_id=1")
            db.commit()
        self._refresh_snapshot_pin()
        result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "abstain")
        self.assertEqual(result["rows"], [])

    def test_alias_decoy_grant_is_rejected(self):
        table_id = self.tables["measurement"]
        column_uri = self._column_uri(table_id, "value")
        original = self.grants[table_id]["columns"][column_uri]
        self.grants[table_id]["columns"][column_uri] = "secret"
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.grants[table_id]["columns"][column_uri] = original

    def test_row_and_field_grant_denials_are_rejected(self):
        table_id = self.tables["measurement"]
        grant = self.grants[table_id]
        grant["all_rows_authorized"] = False
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        grant["all_rows_authorized"] = True
        value_uri = self._column_uri(table_id, "value")
        value_column = grant["columns"].pop(value_uri)
        with self.assertRaises(Invalid):
            self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        grant["columns"][value_uri] = value_column

    def test_stale_release_pin_conflicts_before_snapshot_adapter(self):
        with self.assertRaises(Conflict):
            self.runtime.call("v", "sample_alpha", "mapped.query", dict(self.request, release_sha256="0" * 64))
        self.assertEqual(self.provider_calls, [])

    def test_missing_snapshot_adapter_is_unavailable_and_uncertified(self):
        self.runtime.snapshot_providers.pop("sample_alpha")
        result = self.runtime.call("v", "sample_alpha", "mapped.query", self.request)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["identity_certified"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(result["rows"], [])


if __name__ == "__main__":
    unittest.main()
