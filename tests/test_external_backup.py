import tempfile
import unittest
from pathlib import Path

from tests.public_fixtures import fixture, MEMBERS
from tests.test_external_runtime import event_snapshot, transports
from workbench.core import Invalid
from workbench.runtime import IntegratedRuntime
from workbench.runtime_backup import backup_runtime, restore_runtime


class RuntimeBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bundle, self.grant = fixture()
        self.projects = {"sample_alpha": dict(grant=self.grant, members=MEMBERS)}
        self.transport_map = {"sample_alpha": transports(self.bundle)}
        self.runtime = IntegratedRuntime(Path(self.temp.name) / "live", self.projects,
                                         transports=self.transport_map)
        self.collected = self.runtime.call("c", "sample_alpha", "source.collect", {"expected": 0})

    def test_backup_requires_quiescence_and_restore_rebuilds_integrated_state(self):
        with self.assertRaises(Invalid):
            backup_runtime(self.runtime, Path(self.temp.name) / "unquiesced")
        snapshot = event_snapshot(count=12)
        self.runtime.event_snapshot_providers["sample_alpha"] = lambda principal, project, pin: snapshot
        captured = self.runtime.call("c", "sample_alpha", "work.snapshot.capture", {"snapshot_id": snapshot["snapshot_id"]})
        self.assertEqual(captured["status"], "captured")
        backup_path = Path(self.temp.name) / "backup"
        report = backup_runtime(self.runtime, backup_path, quiesced=True)
        self.assertEqual(report["status"], "verified_local_runtime_backup")
        restored, restore_report = restore_runtime(backup_path, Path(self.temp.name) / "restored", self.projects,
                                                   transports=self.transport_map)
        self.assertEqual(restore_report["status"], "verified_local_runtime_restore")
        draft = restored.research.stores["sample_alpha"].draft("c")
        self.assertEqual(draft["compiled"]["sha256"], self.collected["source_digest"])
        coverage = restored.call("v", "sample_alpha", "source.coverage", {})
        self.assertEqual(sum(x["active_records"] for x in coverage["scopes"]), 4)
        self.assertEqual(restored.platform.read_object_event_snapshot("sample_alpha", snapshot["snapshot_id"]), snapshot)

    def test_tampered_backup_rejected_without_creating_restore_target(self):
        backup_path = Path(self.temp.name) / "backup"
        backup_runtime(self.runtime, backup_path, quiesced=True)
        db = backup_path / "platform.sqlite"
        with db.open("ab") as stream:
            stream.write(b"tampered")
        target = Path(self.temp.name) / "bad_restore"
        with self.assertRaises(Invalid):
            restore_runtime(backup_path, target, self.projects)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
