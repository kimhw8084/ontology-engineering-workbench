"""Dependency-free runner for selected integrated headless tests."""
import sys
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

warnings.filterwarnings("error", category=ResourceWarning)
MODULES = [
    "tests.test_deployment_config",
    "tests.test_external_backup",
    "tests.test_external_intake",
    "tests.test_external_mapped_query",
    "tests.test_external_migration",
    "tests.test_external_platform",
    "tests.test_external_runtime",
    "tests.test_public_tools",
]

def main():
    suite = unittest.TestSuite()
    loader = unittest.defaultTestLoader
    for name in MODULES:
        suite.addTests(loader.loadTestsFromName(name))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1

if __name__ == "__main__":
    raise SystemExit(main())
