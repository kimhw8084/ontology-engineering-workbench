"""Preflight the synthetic loopback reference runtime without displaying secrets."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.core import Invalid
from workbench.deployment_config import preflight_reference_config
from workbench.tri_source import read_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    summary = preflight_reference_config(read_json(args.config, 2 * 1024 * 1024), os.environ)
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, ValueError) as exc:
        raise SystemExit(f"runtime preflight failed: {exc}")
