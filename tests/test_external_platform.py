import tempfile
import unittest
from pathlib import Path

from workbench.core import Conflict, Invalid, digest
from workbench.platform_store import PlatformStore


def packed(project, module_specs):
    modules = []
    for module_id, bridges in module_specs:
        module = dict(id=module_id, record_ids=[module_id], model=None, status="draft_only", bridges=bridges, cross_module_support=[])
        module["sha256"] = digest(module)
        modules.append(module)
    pack = dict(schema_version="1.0", project=project, source_digest="a" * 64, batch_size=64,
                modules=modules, bridges=[], cross_module_support=[], unresolved_sources=[],
                record_count=len(modules), model_element_count=0, status="physical_draft_modules_only",
                approval_granted=False, execution_authorized=False, complete_semantics=False)
    pack["sha256"] = digest(pack)
    return pack


class ModuleRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = PlatformStore(Path(self.tmp.name) / "platform.sqlite")
        self.pack = packed("sample_alpha", [("mod_a", [dict(left_module="mod_a", right_module="mod_b")]), ("mod_b", [])])
        self.store.register_pack("sample_alpha", "author", self.pack)
        self.pins = [{"id": x["id"], "sha256": x["sha256"]} for x in self.pack["modules"]]

    def review(self):
        for pin in self.pins:
            self.store.review_module("sample_alpha", "reviewer", pin["id"], pin["sha256"])

    def test_exact_pins_and_independent_review(self):
        with self.assertRaises(Invalid):
            self.store.review_module("sample_alpha", "author", self.pins[0]["id"], self.pins[0]["sha256"])
        self.review()
        r = self.store.publish("sample_alpha", "publisher", 0, self.pins)
        self.assertEqual(r["revision"], 1)
        self.assertFalse(r["semantic_certified"])
        self.assertEqual(self.store.read_release("sample_alpha")["status"], "available")
        with self.assertRaises(Conflict):
            self.store.publish("sample_alpha", "publisher", 0, self.pins)

    def test_release_membership_projection_corruption_invalidates_query_cache(self):
        self.review()
        release = self.store.publish("sample_alpha", "publisher", 0, self.pins)
        self.assertEqual(self.store.query_release("sample_alpha")["status"], "available")
        with self.store._db() as db:
            db.execute("DELETE FROM module_release_members WHERE project=? AND revision=? AND module_id=?",
                       ("sample_alpha", release["revision"], "mod_a"))
        view = self.store.read_release("sample_alpha")
        self.assertEqual(view["status"], "unavailable")
        self.assertEqual(view["reason"], "release_membership_invalid")
        self.assertEqual(self.store.query_release("sample_alpha")["status"], "unavailable")

    def test_dependency_closure_and_crash_atomicity(self):
        self.review()
        with self.assertRaises(Invalid):
            self.store.publish("sample_alpha", "publisher", 0, self.pins[:1])
        with self.assertRaises(RuntimeError):
            self.store.publish("sample_alpha", "publisher", 0, self.pins, crash_at="before_commit")
        self.assertEqual(self.store.read_release("sample_alpha")["revision"], 0)
        with self.assertRaises(RuntimeError):
            self.store.publish("sample_alpha", "publisher", 0, self.pins, crash_at="after_commit")
        current = self.store.read_release("sample_alpha")
        self.assertEqual(current["revision"], 1)
        self.assertEqual(current["release"]["modules"], sorted(current["release"]["modules"], key=lambda x: x["id"]))

    def test_round_trip_and_restore(self):
        store = PlatformStore(Path(self.tmp.name) / "simple.sqlite")
        pack = packed("sample_alpha", [("mod_a", []), ("mod_b", [])])
        store.register_pack("sample_alpha", "author", pack)
        pins = [{"id": x["id"], "sha256": x["sha256"]} for x in pack["modules"]]
        for pin in pins:
            store.review_module("sample_alpha", "reviewer", pin["id"], pin["sha256"])
        first = store.publish("sample_alpha", "publisher", 0, pins)
        exported = store.export_pack("sample_alpha", pins[0]["id"], pins[0]["sha256"])
        self.assertEqual(exported["sha256"], pins[0]["sha256"])
        second = store.withdraw("sample_alpha", "publisher", 1, "mod_b")
        self.assertEqual(second["action"], "withdraw")
        self.assertEqual([m["id"] for m in second["modules"]], ["mod_a"])
        restored = store.restore("sample_alpha", "publisher", 2, first["revision"])
        self.assertEqual(restored["revision"], 3)
        self.assertEqual(len(restored["modules"]), 2)

    def test_unreviewed_stale_or_forged_pins_rejected(self):
        with self.assertRaises(Invalid):
            self.store.publish("sample_alpha", "publisher", 0, self.pins)
        self.review()
        with self.assertRaises(Invalid):
            self.store.publish("sample_alpha", "publisher", 0, [dict(self.pins[0], sha256="0" * 64)])
        forged = dict(self.pack)
        forged["modules"] = [dict(self.pack["modules"][0], sha256="0" * 64)]
        forged["sha256"] = digest({k: v for k, v in forged.items() if k != "sha256"})
        with self.assertRaises(Invalid):
            self.store.register_pack("sample_alpha", "author", forged)

    def test_federation_mapping_requires_other_reviewer_and_current_release_pins(self):
        other = packed("sample_beta", [("sample_beta_mod", [])])
        self.store.register_pack("sample_beta", "sample_beta_author", other)
        op = {"id": "sample_beta_mod", "sha256": other["modules"][0]["sha256"]}
        self.store.review_module("sample_beta", "sample_beta_reviewer", op["id"], op["sha256"])
        sample_beta_release = self.store.publish("sample_beta", "sample_beta_publisher", 0, [op])
        self.review()
        sample_alpha_release = self.store.publish("sample_alpha", "publisher", 0, self.pins)
        body = {"pairs": [{"left": "mod_a", "right": "sample_beta_mod"}]}
        self.store.propose_mapping("sample_alpha", "mapper", "map1", "sample_alpha", "sample_beta", sample_alpha_release["sha256"], sample_beta_release["sha256"], body)
        with self.assertRaises(Invalid):
            self.store.review_mapping("sample_alpha", "mapper", "map1", True)
        self.store.review_mapping("sample_alpha", "independent", "map1", True)
        with self.assertRaises(Invalid):
            self.store.publish("sample_alpha", "independent", 1, self.pins, ["map1"])
        mapped_release = self.store.publish("sample_alpha", "publisher", 1, self.pins, ["map1"])
        self.store.publish("sample_beta", "sample_beta_publisher", 1, [op])
        self.assertEqual(self.store.read_release("sample_alpha")["status"], "unavailable")
        with self.assertRaises(Invalid):
            self.store.publish("sample_alpha", "publisher", mapped_release["revision"], self.pins, ["map1"])


class DurableJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "platform.sqlite"
        self.store = PlatformStore(self.path)

    def test_checkpoint_resume_restart_and_lease_fencing(self):
        self.store.enqueue("sample_alpha", "job1", "construct", "request1", {"selection": ["a"]}, now=100)
        claimed = self.store.claim_job("sample_alpha", "worker1", lease_seconds=5, now=100)
        self.assertEqual(claimed["attempt"], 1)
        self.store.checkpoint_job("sample_alpha", "job1", "worker1", {"completed": ["packet-a"]}, lease_seconds=5, now=101)
        restarted = PlatformStore(self.path)
        resumed = restarted.claim_job("sample_alpha", "worker2", lease_seconds=5, now=106)
        self.assertEqual(resumed["cursor"], {"completed": ["packet-a"]})
        with self.assertRaises(Conflict):
            restarted.finish_job("sample_alpha", "job1", "worker1", {"ok": True}, now=107)
        result = restarted.finish_job("sample_alpha", "job1", "worker2", {"ok": True}, now=107)
        self.assertEqual(result["state"], "complete")

    def test_bounded_retries_idempotency_and_cancel(self):
        first = self.store.enqueue("sample_alpha", "job1", "construct", "request1", {"a": 1}, max_attempts=2, now=100)
        duplicate = self.store.enqueue("sample_alpha", "different-id", "construct", "request1", {"a": 1}, now=101)
        self.assertEqual(duplicate["id"], first["id"])
        c = self.store.claim_job("sample_alpha", "w1", lease_seconds=10, now=102)
        self.assertEqual(self.store.fail_job("sample_alpha", c["id"], "w1", "retryable", now=103)["state"], "retry")
        c = self.store.claim_job("sample_alpha", "w2", lease_seconds=10, now=104)
        self.assertEqual(c["attempt"], 2)
        self.assertEqual(self.store.fail_job("sample_alpha", c["id"], "w2", "still-failed", now=105)["state"], "failed")
        self.store.enqueue("sample_alpha", "job2", "research", "request2", {}, now=106)
        self.assertEqual(self.store.cancel_job("sample_alpha", "job2")["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
