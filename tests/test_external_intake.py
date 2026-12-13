import tempfile
import unittest
from pathlib import Path

from tests.public_fixtures import fixture
from workbench.platform_store import PlatformStore
from workbench.source_adapters import RecordedPageTransport, SourceDenied, SourceIntake, SourceRateLimited
from workbench.tri_source import compile_export


class SourceIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bundle, self.grant = fixture()
        self.store = PlatformStore(Path(self.temp.name) / "platform.sqlite")
        self.scope = self.bundle["scopes"][2]
        self.key = (self.scope["kind"], self.scope["instance"], self.scope["scope"])

    def test_paged_scan_resumes_and_reuses_stable_capture(self):
        transport = RecordedPageTransport({self.key: self.scope["records"]}, rate_limit_once=1)
        intake = SourceIntake(self.store, self.grant, {self.key: transport}, page_size=1,
                              max_pages=1, max_retries=1, sleep=lambda _: None)
        first = intake.collect_scope(*self.key)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["checkpoint"]["cursor"], "1")
        self.assertFalse(first["checkpoint"]["complete"])
        first_id = first["records"][0]["id"]
        first_capture = first["records"][0]["capture"]

        intake.max_pages = 2
        resumed = intake.collect_scope(*self.key)
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(len(resumed["records"]), 2)
        self.assertTrue(resumed["checkpoint"]["complete"])
        self.assertTrue(any(call[3] == "1" for call in transport.calls))

        again = intake.collect_scope(*self.key)
        self.assertEqual(again["changed"], 0)
        self.assertEqual(again["reused"], 2)
        first_again = next(x for x in again["records"] if x["id"] == first_id)
        self.assertEqual(first_again["capture"], first_capture)

    def test_retry_exhaustion_keeps_resumable_checkpoint(self):
        transport = RecordedPageTransport({self.key: self.scope["records"]}, rate_limit_once=5)
        intake = SourceIntake(self.store, self.grant, {self.key: transport}, page_size=1,
                              max_pages=2, max_retries=1, sleep=lambda _: None)
        partial = intake.collect_scope(*self.key)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["reason"], "rate_limit_retry_budget_exhausted")
        self.assertFalse(partial["checkpoint"]["complete"])
        transport.rate_limit_once = 0
        complete = intake.collect_scope(*self.key)
        self.assertEqual(complete["status"], "complete")

    def test_nonadvancing_cursor_fails_closed(self):
        class Stuck:
            def fetch_read_only_page(self, kind, instance, scope, cursor, limit):
                return dict(records=[], next_cursor="same", scope_complete=False)

        # Start with a durable cursor so the adapter can detect a repeated cursor.
        self.store.begin_source_scan(self.grant["project"], *self.key, "scan_stuck")
        cp = self.store.source_checkpoint(self.grant["project"], *self.key)
        self.store.commit_source_page(self.grant["project"], *self.key, cp["scan_id"], [], "same", "partial")
        with self.assertRaisesRegex(Exception, "Source cursor did not advance"):
            SourceIntake(self.store, self.grant, {self.key: Stuck()}, page_size=1).collect_scope(*self.key)

    def test_ungranted_scope_is_denied_before_transport_access(self):
        class MustNotRun:
            def fetch_read_only_page(self, *args):
                raise AssertionError("ungranted source transport was called")

        intake = SourceIntake(self.store, self.grant, {self.key: MustNotRun()})
        with self.assertRaises(SourceDenied):
            intake.collect_scope(self.key[0], self.key[1], "outside-approved-scope")

    def test_paged_native_source_shapes_normalize_and_preserve_evidence_for_all_sources(self):
        scopes = { (s["kind"], s["instance"], s["scope"]): s for s in self.bundle["scopes"] }
        docs_key = next(k for k in scopes if k[0] == "document_store")
        issue_tracker_key = next(k for k in scopes if k[0] == "issue_tracker")
        lake_key = next(k for k in scopes if k[0] == "catalog")
        raw_by_scope = {
            docs_key: [dict(id="100", space={"key": docs_key[2]}, version={"number": 1}, type="page",
                            title="validation procedure", status="current", locator="document_store://synthetic/sample_alpha-docs/100",
                            body={"storage": {"value": "<p>Check the approved configuration revision.</p>"}},
                            references=[dict(target=dict(kind="issue_tracker", instance="synthetic", scope=issue_tracker_key[2], id="200"),
                                              relation="mentions", locator="recorded link")])],
            issue_tracker_key: [dict(id="200", locator="issue_tracker://synthetic/sample_alpha-issues/200", fields={
                "project": {"key": issue_tracker_key[2]}, "status": {"name": "Done"}, "issuetype": {"name": "Task"},
                "updated": "2026-01-01T01:00:00Z", "summary": "validation investigation",
                "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Revision checked."}]}]},
            }, changelog={"total": 1, "histories": [{"id": "event-1", "created": "2026-01-01T01:00:00Z",
                                                       "items": [{"field": "status", "fromString": "Open", "toString": "Done"}]}]},
                references=[dict(target=dict(kind="document_store", instance="synthetic", scope=docs_key[2], id="100"),
                                 relation="mentions", locator="recorded link")])],
            lake_key: [dict(id="configuration", version="1", title="configuration", locator="catalog://synthetic/sample_alpha-catalog/configuration",
                            columns=[dict(name="tool_id", type="TEXT", pk_position=1), dict(name="revision", type="INTEGER", pk_position=2)]),
                       dict(id="measurement", version="1", title="measurement", locator="catalog://synthetic/sample_alpha-catalog/measurement",
                            columns=[dict(name="tool_id", type="TEXT"), dict(name="revision", type="INTEGER"),
                                     dict(name="value", type="REAL", unit="unit_a")],
                            foreign_keys=[dict(target=dict(kind="catalog", instance="synthetic", scope=lake_key[2], id="configuration"),
                                               columns=["tool_id", "revision"], target_columns=["tool_id", "revision"])])],
        }

        class NativePages:
            def __init__(self, records):
                self.records = records

            def fetch_read_only_page(self, kind, instance, scope, cursor, limit):
                offset = int(cursor or 0)
                records = self.records[offset:offset + limit]
                next_offset = offset + len(records)
                next_cursor = str(next_offset) if next_offset < len(self.records) else None
                return dict(records=records, next_cursor=next_cursor, scope_complete=next_cursor is None,
                            changelog_complete=True, retrieved_at="2026-12-12T00:00:00Z")

        transports = {key: NativePages(records) for key, records in raw_by_scope.items()}
        collected = SourceIntake(self.store, self.grant, transports, page_size=1).collect_all()
        compiled = compile_export(collected["bundle"], self.grant)
        self.assertEqual({r["kind"] for r in compiled["records"]}, {"document_store", "issue_tracker", "catalog"})
        self.assertTrue(any(f["predicate"] == "observed_issue_transition" for f in compiled["facts"]))
        self.assertTrue(any(f["predicate"] == "declared_foreign_key" for f in compiled["facts"]))
        self.assertGreaterEqual(sum(f["predicate"] == "recorded_reference" for f in compiled["facts"]), 2)
        locators = {e["locator"] for e in compiled["evidence"]}
        self.assertIn("document_store://synthetic/sample_alpha-docs/100", locators)
        self.assertIn("issue_tracker://synthetic/sample_alpha-issues/200", locators)
        self.assertIn("catalog://synthetic/sample_alpha-catalog/measurement", locators)


if __name__ == "__main__":
    unittest.main()
