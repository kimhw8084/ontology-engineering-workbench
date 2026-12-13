import tempfile
import unittest
from pathlib import Path

from tests.public_fixtures import fixture
from workbench.core import Invalid, canonical, digest
from workbench.module_pack import build
from workbench.platform_store import PlatformStore
from tools.migrate_module_pack import migrate


class CP10ModulePackMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle, self.grant = fixture()
        self.source = self.root / "source.json"
        self.grant_path = self.root / "grant.json"
        from workbench.tri_source import compile_export
        self.compiled = compile_export(self.bundle, self.grant)
        self.pack = build(self.compiled, batch_size=1)
        self.source.write_text(canonical(self.bundle))
        self.grant_path.write_text(canonical(self.grant))
        self.pack_path = self.root / "legacy_format-pack.json"
        self.pack_path.write_text(canonical(self.pack))

    def test_import_export_round_trip_is_exact_and_remains_draft(self):
        store_path = self.root / "platform.sqlite"
        export_path = self.root / "round-trip.json"
        result = migrate(store_path, "sample_alpha", "migration-operator", self.source, self.grant_path,
                         self.pack_path, export_path)
        self.assertTrue(result["export_import_equal"])
        self.assertFalse(result["published"])
        self.assertEqual(export_path.read_text().strip(), canonical(self.pack))
        reopened = PlatformStore(store_path)
        self.assertEqual(reopened.export_pack_bundle("sample_alpha", self.pack["sha256"]), self.pack)
        self.assertEqual(reopened.read_release("sample_alpha")["status"], "unavailable")

    def test_edited_or_wrong_source_pack_is_rejected_before_registration(self):
        changed = dict(self.pack)
        changed["modules"] = list(self.pack["modules"])
        changed["modules"][0] = dict(self.pack["modules"][0], status="published")
        changed["modules"][0]["sha256"] = digest(
            {k: v for k, v in changed["modules"][0].items() if k != "sha256"})
        changed["sha256"] = digest({k: v for k, v in changed.items() if k != "sha256"})
        self.pack_path.write_text(canonical(changed))
        store_path = self.root / "must-not-exist.sqlite"
        with self.assertRaises(Invalid):
            migrate(store_path, "sample_alpha", "migration-operator", self.source, self.grant_path, self.pack_path)
        self.assertFalse(store_path.exists())

    def test_export_copy_never_overwrites_existing_target(self):
        export_path = self.root / "existing.json"
        export_path.write_text("keep")
        with self.assertRaises(FileExistsError):
            migrate(self.root / "platform.sqlite", "sample_alpha", "migration-operator", self.source,
                    self.grant_path, self.pack_path, export_path)
        self.assertEqual(export_path.read_text(), "keep")
        self.assertFalse((self.root / "platform.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
