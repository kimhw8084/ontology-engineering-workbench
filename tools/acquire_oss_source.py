"""Acquire an exact GitHub source commit without checking out or executing it.

Acquisition is blocked unless the host exposes an approved HTTPS proxy. This tool
fetches Git objects only, verifies the requested full commit, and records the
declared permissive license file. It never installs or runs upstream code.
"""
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
from urllib.parse import urlsplit


LICENSE_MARKERS = {
    "Apache-2.0": (b"Apache License", b"Version 2.0"),
    "BSD-3-Clause": (b"Redistribution and use in source and binary forms", b"Neither the name"),
    "MIT": (b"MIT License",),
}
LICENSE_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING", "COPYING.txt")
PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy")


def validate_pin(repository: str, commit: str, license_id: str) -> tuple[str, str]:
    parsed = urlsplit(repository)
    parts = [part for part in parsed.path.split("/") if part]
    if (parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.username
            or parsed.password or parsed.query or parsed.fragment or len(parts) != 2
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part.removesuffix(".git")) for part in parts)):
        raise ValueError("repository_must_be_a_public_github_repository_url")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("a_full_40_character_commit_sha_is_required")
    if license_id not in LICENSE_MARKERS:
        raise ValueError("license_requires_manual_review_before_automated_acquisition")
    return f"https://github.com/{parts[0]}/{parts[1].removesuffix('.git')}.git", license_id


def proxy_available(environ=None) -> bool:
    env = os.environ if environ is None else environ
    if any(env.get(key) for key in PROXY_NAMES):
        return True
    if environ is not None or not shutil.which("git"):
        return False
    result = subprocess.run(
        ["git", "config", "--get-urlmatch", "http.proxy", "https://github.com"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def _git(args: list[str], *, env: dict[str, str], timeout: int = 300) -> bytes:
    if not shutil.which("git"):
        raise RuntimeError("git_is_required_for_exact_source_acquisition")
    result = subprocess.run(["git", *args], capture_output=True, env=env, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError("exact_source_acquisition_failed; inspect the local git error without exposing credentials")
    return result.stdout


def acquire(repository: str, commit: str, license_id: str, destination: Path,
            *, environ=None) -> dict:
    normalized_repository, license_id = validate_pin(repository, commit, license_id)
    env = dict(os.environ if environ is None else environ)
    if not proxy_available(environ):
        raise RuntimeError("approved_https_proxy_unavailable; acquisition_not_attempted")
    if destination.exists():
        raise FileExistsError("destination_must_not_exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700)
    git_env = dict(env)
    git_env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
    })
    if not any(git_env.get(key) for key in PROXY_NAMES) and environ is None:
        configured_proxy = subprocess.run(
            ["git", "config", "--get-urlmatch", "http.proxy", "https://github.com"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if configured_proxy.returncode == 0 and configured_proxy.stdout.strip():
            git_env["GIT_CONFIG_COUNT"] = "1"
            git_env["GIT_CONFIG_KEY_0"] = "http.proxy"
            git_env["GIT_CONFIG_VALUE_0"] = configured_proxy.stdout.strip()
    git_dir = destination / "source.git"
    try:
        _git(["init", "--bare", str(git_dir)], env=git_env, timeout=30)
        _git(["--git-dir", str(git_dir), "fetch", "--no-tags", "--depth=1",
             normalized_repository, commit], env=git_env)
        actual_commit = _git(["--git-dir", str(git_dir), "rev-parse", "FETCH_HEAD"], env=git_env).decode().strip()
        if actual_commit != commit:
            raise RuntimeError("fetched_commit_does_not_match_requested_pin")
        license_path = None
        license_body = None
        for name in LICENSE_FILES:
            result = subprocess.run(
                ["git", "--git-dir", str(git_dir), "show", f"{commit}:{name}"],
                capture_output=True, env=git_env, timeout=30, check=False,
            )
            if result.returncode == 0:
                license_path, license_body = name, result.stdout
                break
        if license_body is None or len(license_body) > 1_000_000:
            raise RuntimeError("recognized_root_license_file_missing_or_too_large")
        if not all(marker in license_body for marker in LICENSE_MARKERS[license_id]):
            raise RuntimeError("declared_license_does_not_match_reviewed_root_license_text")
        tree = _git(["--git-dir", str(git_dir), "ls-tree", "-r", "-z", commit], env=git_env)
        entries = [entry for entry in tree.split(b"\0") if entry]
        dependencies = sorted({
            Path(entry.split(b"\t", 1)[1].decode("utf-8", "strict")).name
            for entry in entries if Path(entry.split(b"\t", 1)[1].decode("utf-8", "strict")).name.lower()
            in {"requirements.txt", "requirements.lock", "pyproject.toml", "poetry.lock", "uv.lock",
                "package.json", "cargo.toml", "go.mod"}
        })
        record = {
            "repository": normalized_repository,
            "commit": actual_commit,
            "license_id": license_id,
            "license_path": license_path,
            "license_sha256": hashlib.sha256(license_body).hexdigest(),
            "git_tree_entry_count": len(entries),
            "dependency_manifest_paths": dependencies,
            "source_execution_performed": False,
            "license_approval": "verified_identifier_only; human_rights_review_still_required",
        }
        (destination / "acquisition_record.json").write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        return record
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--commit", required=True, help="Full 40-character commit SHA")
    parser.add_argument("--license", required=True, choices=sorted(LICENSE_MARKERS))
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = acquire(args.repository, args.commit, args.license, args.destination)
    except (ValueError, RuntimeError, FileExistsError, OSError) as error:
        # Only fixed safe error categories are printed; git stderr may contain credentials.
        print(json.dumps({"status": "blocked", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps({"status": "source_acquired_not_executed", **result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
