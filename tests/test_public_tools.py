import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tests.public_fixtures import schema_match_bundle
from tools.acquire_oss_source import acquire, validate_pin
from tools.acquire_python_wheelhouse import acquire as acquire_wheels, parse_hash_lock
from tools.benchmark_schema_matching import evaluate_ranked_pairs, run
from tools.discover_artifacts import discover
from tools.package_public_candidate import package
from tools.acquire_valentine_resources import acquire as acquire_nltk_resources, _extract_package
from workbench.valentine_adapter import EngineUnavailable


class PublicToolTests(unittest.TestCase):
    def test_environment_discovery_reports_capabilities_without_paths_or_secret_values(self):
        result = discover()
        self.assertEqual(set(result), {
            "python_version", "git_available", "pip_available", "git_https_proxy_configured",
            "pip_https_proxy_configured", "approved_https_proxy_configured", "candidate_wheels_in_pip_cache", "uv_executable_available",
            "uv_cache_present", "candidate_named_archives_in_uv_cache",
            "nltk_resource_directory_present", "packages",
        })
        self.assertIn("valentine", result["packages"])
        self.assertNotIn(str(Path.home()), json.dumps(result))

    def test_exact_source_pin_validation_rejects_floating_refs_and_unreviewed_licenses(self):
        repo, license_id = validate_pin(
            "https://github.com/delftdata/valentine",
            "19029e3c9b1c3d5fc514ab601f658307c37c8e1c", "Apache-2.0",
        )
        self.assertEqual(repo, "https://github.com/delftdata/valentine.git")
        self.assertEqual(license_id, "Apache-2.0")
        with self.assertRaisesRegex(ValueError, "full_40_character"):
            validate_pin("https://github.com/delftdata/valentine", "v1.1.1", "Apache-2.0")
        with self.assertRaisesRegex(ValueError, "manual_review"):
            validate_pin("https://github.com/RDFLib/OWL-RL", "a977632202b0cbc5dd271661104c7b75ea1ba880", "W3C-20150513")
        with self.assertRaisesRegex(ValueError, "public_github"):
            validate_pin("https://example.invalid/org/repo", "a" * 40, "MIT")

    def test_acquisition_does_not_attempt_direct_egress_without_approved_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "source"
            with self.assertRaisesRegex(RuntimeError, "approved_https_proxy_unavailable"):
                acquire("https://github.com/delftdata/valentine", "19029e3c9b1c3d5fc514ab601f658307c37c8e1c",
                        "Apache-2.0", destination, environ={})
            self.assertFalse(destination.exists())

    def test_wheelhouse_lock_requires_exact_versions_and_hashes_before_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / "lock.txt"
            lock.write_text("example-package==1.2.3 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
            requirements, hashes = parse_hash_lock(lock)
            self.assertEqual(requirements, ["example-package==1.2.3"])
            self.assertEqual(hashes, {"a" * 64})
            lock.write_text("example-package>=1.2\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exact_version_and_sha256"):
                parse_hash_lock(lock)
            lock.write_text("example-package==1.2.3 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
            destination = root / "wheelhouse"
            with self.assertRaisesRegex(RuntimeError, "approved_https_proxy_unavailable"):
                acquire_wheels(lock, destination, environ={})
            self.assertFalse(destination.exists())

    def test_rank_metrics_are_aggregate_and_count_critical_false_merge_candidates(self):
        positives = {("left.id", "right.id"), ("left.name", "right.name")}
        negatives = {("left.id", "right.name")}
        result = evaluate_ranked_pairs([
            ["left.id", "right.id"], ["left.id", "right.name"], ["left.name", "right.name"],
        ], positives, negatives)
        self.assertEqual(result["k"], 2)
        self.assertEqual(result["true_positive"], 1)
        self.assertEqual(result["false_positive"], 1)
        self.assertEqual(result["precision_at_k"], 0.5)
        self.assertEqual(result["recall_at_k"], 0.5)
        self.assertEqual(result["critical_false_merge_candidates_at_k"], 1)

    def test_benchmark_records_unavailable_engine_without_acceptance_credit_or_labels(self):
        bundle = schema_match_bundle("c" * 64, ["sample_a", "sample_b"])
        gold = {
            "positive_pairs": [["sample_a.id", "sample_b.id"]],
            "critical_negative_pairs": [["sample_a.id", "sample_b.name"]],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle_path, gold_path, output_path = root / "bundle.json", root / "gold.json", root / "receipt.json"
            bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
            gold_path.write_text(json.dumps(gold), encoding="utf-8")
            with patch("tools.benchmark_schema_matching.propose",
                       side_effect=EngineUnavailable("pinned_offline_nltk_manifest_missing")):
                code, receipt = run(bundle_path, gold_path, output_path)
            self.assertEqual(code, 2)
            self.assertEqual(receipt["status"], "blocked_engine_unavailable")
            self.assertFalse(receipt["acceptance_credit"])
            serialized = output_path.read_text()
            self.assertNotIn("sample_a.id", serialized)
            self.assertNotIn("sample_b.name", serialized)

    def test_benchmark_uses_partial_matchers_only_in_offline_evaluation_mode(self):
        bundle = schema_match_bundle("c" * 64, ["sample_a", "sample_b"])
        gold = {
            "positive_pairs": [["sample_a.id", "sample_b.id"]],
            "critical_negative_pairs": [["sample_a.id", "sample_b.name"]],
        }
        proposals = {
            "status": "partial", "engine": "Valentine 1.1.1",
            "engine_resource_status": "unavailable",
            "engine_resource_reason_code": "pinned_offline_nltk_resources_unavailable",
            "method_statuses": {"coma_schema": "available", "cupid": "failed"},
            "benchmark_rankings": {
                "channels": {"coma_schema": [["sample_a.id", "sample_b.id"]]},
                "integrated": [["sample_a.id", "sample_b.id"]],
                "integrated_plus_physical": [["sample_a.id", "sample_b.id"]],
                "ablation_without": {"physical_sample_overlap": [["sample_a.id", "sample_b.id"]]},
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle_path, gold_path, output_path = root / "bundle.json", root / "gold.json", root / "receipt.json"
            bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
            gold_path.write_text(json.dumps(gold), encoding="utf-8")
            with patch("tools.benchmark_schema_matching.propose", return_value=proposals) as engine:
                code, receipt = run(bundle_path, gold_path, output_path)
            self.assertEqual(code, 0)
            engine.assert_called_once_with(bundle, "c" * 64, 100,
                                           include_benchmark_rankings=True, allow_partial_engine=True)
            self.assertEqual(receipt["status"], "measured_partial_candidate_rankings")
            self.assertEqual(receipt["metrics"]["integrated"]["precision_at_k"], 1.0)
            self.assertEqual(receipt["metrics"]["integrated"]["critical_false_merge_candidates_at_k"], 0)
            self.assertFalse(receipt["acceptance_credit"])
            serialized = output_path.read_text()
            self.assertNotIn("sample_a.id", serialized)
            self.assertNotIn("sample_b.name", serialized)

    def test_source_archive_is_deterministic_and_excludes_os_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "candidate"
            root.mkdir()
            (root / "README.md").write_text("public source\n", encoding="utf-8")
            (root / ".DS_Store").write_bytes(b"metadata")
            (root / "._README.md").write_bytes(b"metadata")
            pycache = root / "tests" / "__pycache__"
            pycache.mkdir(parents=True)
            (pycache / "sample.pyc").write_bytes(b"cache")
            first, second = Path(directory) / "first.zip", Path(directory) / "second.zip"
            receipt_a = package(root, first)
            receipt_b = package(root, second)
            self.assertEqual(receipt_a["file_count"], 1)
            self.assertEqual(receipt_a["sha256"], receipt_b["sha256"])
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(archive.namelist(), ["README.md"])
            with self.assertRaisesRegex(ValueError, "outside_candidate"):
                package(root, root / "nested.zip")

    def test_nltk_resource_acquisition_requires_rights_review_and_approved_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "resources"
            with self.assertRaisesRegex(RuntimeError, "rights_review_required"):
                acquire_nltk_resources(destination, environ={})
            with self.assertRaisesRegex(RuntimeError, "approved_https_proxy_unavailable"):
                acquire_nltk_resources(destination, environ={}, wordnet_rights_reviewed=True,
                                       stopwords_rights_reviewed=True)
            self.assertFalse(destination.exists())

    def test_nltk_resource_extractor_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive_path = root / "bad.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("wordnet/../../escape.txt", "untrusted")
            with self.assertRaisesRegex(RuntimeError, "unsafe_or_unexpected_path"):
                _extract_package(archive_path, "wordnet", root / "out", [0])


if __name__ == "__main__":
    unittest.main()
