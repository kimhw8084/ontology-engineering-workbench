import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from workbench.core import Invalid
from workbench.deployment_config import generate_adapter_template, preflight_reference_config
from tools.generate_adapter_config import write_new_private


def grant(project="demo"):
    return {"project": project, "max_bytes": 1024 * 1024, "max_records": 100,
            "grants": [{"kind": kind, "instance": "internal", "scope": kind + "-scope",
                        "authorization_ref": "synthetic-only", "allow_text": False}
                       for kind in ("document_store", "issue_tracker", "catalog")]}


def config():
    projects = {}
    for project in ("sample_alpha", "sample_beta"):
        projects[project] = {"grant": grant(project), "members": {
            "collector": "collector", "reviewer": "reviewer",
            "publisher": "publisher", "viewer": "viewer"}}
    return {"projects": projects, "token_env": {
        key: "OE_" + key.upper() + "_TOKEN"
        for key in ("collector", "reviewer", "publisher", "viewer")}}


class DeploymentConfigTests(unittest.TestCase):
    def test_generated_organization_template_is_bounded_and_non_executable(self):
        input_grant = grant("sample_alpha")
        input_grant["grants"][0]["authorization_ref"] = "vault://private/credential-name"
        result = generate_adapter_template(input_grant)
        self.assertEqual(result["status"], "TEMPLATE_ONLY_NOT_EXECUTABLE")
        self.assertFalse(result["runtime_api_compatible"])
        self.assertEqual(len(result["transport_factories"]), 3)
        self.assertEqual({x["transport_key"]["kind"] for x in result["transport_factories"]},
                         {"document_store", "issue_tracker", "catalog"})
        serialized = json.dumps(result).lower()
        for forbidden in ("password", "bearer ", "https://", "select *", "subprocess"):
            self.assertNotIn(forbidden, serialized)
        self.assertNotIn("vault://private/credential-name", serialized)
        self.assertIn("runtime_api", serialized)

    def test_generator_creates_private_new_file_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "adapter.json"
            template = generate_adapter_template(grant())
            body = json.dumps(template)
            write_new_private(target, body)
            self.assertEqual(json.loads(target.read_text()), template)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                write_new_private(target, "{}")
            self.assertEqual(json.loads(target.read_text()), template)

    def test_generator_cli_redacts_references_and_reports_template_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_grant = grant()
            input_grant["grants"][0]["authorization_ref"] = "vault://private/credential-name"
            grant_path = root / "grant.json"
            target = root / "adapter.json"
            grant_path.write_text(json.dumps(input_grant))
            result = subprocess.run([sys.executable, "tools/generate_adapter_config.py",
                                     "--grant", str(grant_path), "--out", str(target)],
                                    capture_output=True, text=True, check=True)
            output = target.read_text()
            self.assertIn("TEMPLATE_ONLY_NOT_EXECUTABLE", output)
            self.assertNotIn("vault://private/credential-name", output)
            self.assertIn("scopes=3", result.stdout)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)

    def test_synthetic_preflight_returns_only_counts(self):
        c = config()
        env = {name: principal * 40 for principal, name in c["token_env"].items()}
        summary = preflight_reference_config(c, env)
        self.assertEqual(summary, {"status": "ready_synthetic_only", "projects": 2,
                                   "scopes": 6, "principals": 4,
                                   "token_values_checked": 4})
        for secret in env.values():
            self.assertNotIn(secret, json.dumps(summary))
        self.assertNotIn("OE_", json.dumps(summary))

    def test_preflight_cli_prints_only_safe_summary(self):
        c = config()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime.json"
            path.write_text(json.dumps(c))
            env = dict(os.environ)
            for principal, env_name in c["token_env"].items():
                env[env_name] = principal * 40
            result = subprocess.run([sys.executable, "tools/preflight_runtime.py",
                                     "--config", str(path)], env=env,
                                    capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["status"], "ready_synthetic_only")
            for principal in c["token_env"]:
                self.assertNotIn(principal * 40, result.stdout)

    def test_preflight_rejects_organization_grant_without_leaking_secret_or_reference(self):
        c = config()
        c["projects"]["sample_alpha"]["grant"]["grants"][0]["authorization_ref"] = "vault://private/credential-name"
        env = {name: principal * 40 for principal, name in c["token_env"].items()}
        with self.assertRaisesRegex(Invalid, "synthetic-only") as caught:
            preflight_reference_config(c, env)
        self.assertNotIn("vault://", str(caught.exception))

    def test_preflight_rejects_missing_duplicate_and_weak_tokens(self):
        c = config()
        env = {name: principal * 40 for principal, name in c["token_env"].items()}
        with self.assertRaises(Invalid):
            preflight_reference_config(c, {})
        env[c["token_env"]["reviewer"]] = env[c["token_env"]["collector"]]
        with self.assertRaises(Invalid):
            preflight_reference_config(c, env)
        env[c["token_env"]["reviewer"]] = "short"
        with self.assertRaises(Invalid):
            preflight_reference_config(c, env)

    def test_preflight_requires_separate_reviewer_and_publisher_roles(self):
        c = config()
        c["projects"]["sample_alpha"]["members"]["publisher"] = "reviewer"
        env = {name: principal * 40 for principal, name in c["token_env"].items()}
        with self.assertRaises(Invalid):
            preflight_reference_config(c, env)


if __name__ == "__main__":
    unittest.main()
