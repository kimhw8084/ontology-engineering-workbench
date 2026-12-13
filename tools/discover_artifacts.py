"""Report dependency and approved-download capabilities without exposing paths or secrets."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit


PACKAGE_NAMES = ("valentine", "nltk", "pandas", "rdflib", "pyshacl", "owlrl", "mcp")
PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy")
ARCHIVE_SUFFIXES = (".whl", ".zip", ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tgz", ".crate")


def _git_proxy_configured() -> bool:
    if not shutil.which("git"):
        return False
    result = subprocess.run(
        ["git", "config", "--get-urlmatch", "http.proxy", "https://github.com"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def _pip_setting_present(name: str) -> bool:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "config", "get", name],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def _cached_pip_candidate_count() -> int:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "cache", "list"],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0
    if result.returncode:
        return 0
    names = tuple(name.replace("_", "-") for name in PACKAGE_NAMES)
    return sum(1 for line in result.stdout.splitlines()
               if ".whl" in line.lower() and any(name in line.lower() for name in names))


def _uv_cache_candidate_count() -> int:
    root = Path.home() / ".cache" / "uv"
    if not root.is_dir():
        return 0
    names = tuple(name.replace("_", "-") for name in PACKAGE_NAMES)
    return sum(1 for path in root.rglob("*") if path.is_file()
               and any(name in path.name.lower() for name in names)
               and path.name.lower().endswith(ARCHIVE_SUFFIXES))


def _nltk_resource_directory_present() -> bool:
    configured = os.environ.get("OE_VALENTINE_NLTK_DATA")
    candidates = [Path(configured)] if configured else []
    candidates.extend((
        Path(__file__).resolve().parents[1] / "oss" / "valentine-nltk-data",
        Path.home() / "nltk_data",
        Path.home() / "share" / "nltk_data",
        Path("/usr/share/nltk_data"),
        Path("/opt/homebrew/share/nltk_data"),
    ))
    return any(path.is_dir() for path in candidates)


def discover() -> dict:
    packages = {}
    for name in PACKAGE_NAMES:
        try:
            version = importlib.metadata.version(name)
            installed = importlib.util.find_spec(name) is not None
        except (importlib.metadata.PackageNotFoundError, ImportError, ValueError):
            version, installed = None, False
        packages[name] = {"installed": installed, "version": version if installed else None}
    pip_proxy_configured = any(os.environ.get(key) for key in PROXY_NAMES) or _pip_setting_present("global.proxy")
    git_proxy_configured = any(os.environ.get(key) for key in PROXY_NAMES) or _git_proxy_configured()
    uv_cache = Path.home() / ".cache" / "uv"
    approved_proxy = urlsplit(os.environ.get("OE_APPROVED_HTTPS_PROXY", ""))
    return {
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "git_available": shutil.which("git") is not None,
        "pip_available": importlib.util.find_spec("pip") is not None,
        "git_https_proxy_configured": git_proxy_configured,
        "pip_https_proxy_configured": pip_proxy_configured,
        "approved_https_proxy_configured": approved_proxy.scheme in ("http", "https") and bool(approved_proxy.hostname),
        "candidate_wheels_in_pip_cache": _cached_pip_candidate_count(),
        "uv_executable_available": shutil.which("uv") is not None,
        "uv_cache_present": uv_cache.is_dir(),
        "candidate_named_archives_in_uv_cache": _uv_cache_candidate_count(),
        "nltk_resource_directory_present": _nltk_resource_directory_present(),
        "packages": packages,
    }


def main() -> int:
    print(json.dumps(discover(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
