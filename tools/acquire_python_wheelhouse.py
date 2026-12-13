"""Acquire a fully pinned, hash-locked wheelhouse through the configured HTTPS proxy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy")
LOCK_LINE = re.compile(
    r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9][A-Za-z0-9_.+-]*)"
    r"((?:\s+--hash=sha256:[a-f0-9]{64})+)$"
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_hash_lock(path: Path) -> tuple[list[str], set[str]]:
    requirements, allowed_hashes = [], set()
    for line_number, original in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-", "--")) or " @ " in line or " ; " in line:
            raise ValueError(f"unsupported_or_unpinned_lock_line_{line_number}")
        match = LOCK_LINE.fullmatch(line)
        if not match:
            raise ValueError(f"exact_version_and_sha256_hashes_required_on_line_{line_number}")
        package, version, hashes = match.groups()
        requirements.append(f"{package}=={version}")
        allowed_hashes.update(re.findall(r"--hash=sha256:([a-f0-9]{64})", hashes))
    if not requirements:
        raise ValueError("hash_lock_must_not_be_empty")
    if len(requirements) != len(set(x.split("==", 1)[0].lower().replace("_", "-") for x in requirements)):
        raise ValueError("duplicate_package_in_hash_lock")
    return requirements, allowed_hashes


def proxy_available(environ=None) -> bool:
    env = os.environ if environ is None else environ
    if any(env.get(key) for key in PROXY_NAMES):
        return True
    if environ is not None:
        return False
    result = subprocess.run(
        [sys.executable, "-m", "pip", "config", "get", "global.proxy"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def acquire(lock: Path, destination: Path, *, environ=None) -> dict:
    env = dict(os.environ if environ is None else environ)
    requirements, allowed_hashes = parse_hash_lock(lock)
    if not proxy_available(environ):
        raise RuntimeError("approved_https_proxy_unavailable; wheel_acquisition_not_attempted")
    if destination.exists():
        raise FileExistsError("destination_must_not_exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700)
    try:
        command = [sys.executable, "-m", "pip", "download", "--require-hashes",
                   "--only-binary=:all:", "--no-deps", "--dest", str(destination),
                   "--disable-pip-version-check", "-r", str(lock)]
        result = subprocess.run(command, capture_output=True, env=env, timeout=900, check=False)
        if result.returncode:
            raise RuntimeError("wheel_acquisition_failed; package-manager_output_withheld")
        wheels = sorted(path for path in destination.glob("*.whl") if path.is_file() and not path.is_symlink())
        if len(wheels) != len(requirements):
            raise RuntimeError("wheel_count_does_not_match_exact_lock")
        records = []
        for path in wheels:
            digest = _sha256(path)
            if digest not in allowed_hashes:
                raise RuntimeError("downloaded_wheel_hash_not_in_approved_lock")
            records.append({"filename": path.name, "sha256": digest, "size_bytes": path.stat().st_size})
        receipt = {
            "schema_version": "1.0",
            "status": "hash_verified_wheelhouse_acquired_not_installed",
            "locked_requirement_count": len(requirements),
            "wheels": records,
            "source_execution_performed": False,
        }
        (destination / "wheelhouse_receipt.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        return receipt
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path, help="Exact package==version and sha256 lock")
    parser.add_argument("--destination", required=True, type=Path, help="New local wheelhouse path")
    args = parser.parse_args(argv)
    try:
        receipt = acquire(args.lock, args.destination)
    except (ValueError, RuntimeError, OSError, FileExistsError) as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
