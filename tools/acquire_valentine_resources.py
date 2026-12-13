"""Acquire exact offline NLTK resources through an explicitly approved proxy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import zipfile


DATA_COMMIT = "550b6625bcef1f2abff2ff770a5a0d272c9c6b2a"
RESOURCES = {
    "stopwords": {
        "url": f"https://raw.githubusercontent.com/nltk/nltk_data/{DATA_COMMIT}/packages/corpora/stopwords.zip",
        "sha256": "48c0e52d8b52546e827f53761fb30300c0ab94f70660d28bd65ba0a86270946b",
        "size": 37733,
    },
    "wordnet": {
        "url": f"https://raw.githubusercontent.com/nltk/nltk_data/{DATA_COMMIT}/packages/corpora/wordnet.zip",
        "sha256": "cbda5ea6eef7f36a97a43d4a75f85e07fccbb4f23657d27b4ccbc93e2646ab59",
        "size": 10775600,
    },
}
PROXY_ENV = "OE_APPROVED_HTTPS_PROXY"
MAX_UNPACKED_BYTES = 40 * 1024 * 1024


def _digest_bytes(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _approved_opener(environ: dict[str, str]):
    value = environ.get(PROXY_ENV, "").strip()
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RuntimeError("explicit_approved_https_proxy_unavailable; acquisition_not_attempted")
    return build_opener(ProxyHandler({"https": value}))


def _download(name: str, opener, directory: Path) -> Path:
    pin = RESOURCES[name]
    request = Request(pin["url"], headers={"User-Agent": "ontology-workbench-resource-acquirer/1"})
    try:
        with opener.open(request, timeout=90) as response:
            final = urlsplit(response.geturl())
            if final.scheme != "https" or final.hostname != "raw.githubusercontent.com":
                raise RuntimeError("pinned_resource_redirect_outside_approved_host")
            body = response.read(pin["size"] + 1)
    except RuntimeError:
        raise
    except Exception as error:
        raise RuntimeError("pinned_resource_download_failed; response_details_withheld") from error
    if len(body) != pin["size"] or _digest_bytes(body) != pin["sha256"]:
        raise RuntimeError("pinned_resource_size_or_sha256_mismatch")
    path = directory / f"{name}.zip"
    path.write_bytes(body)
    return path


def _extract_package(archive_path: Path, name: str, destination: Path, expanded: list[int]) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        seen = set()
        for info in archive.infolist():
            relative = PurePosixPath(info.filename)
            if (relative.is_absolute() or ".." in relative.parts or "\\" in info.filename
                    or not relative.parts or relative.parts[0] != name or info.filename in seen):
                raise RuntimeError("pinned_resource_archive_contains_unsafe_or_unexpected_path")
            seen.add(info.filename)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise RuntimeError("pinned_resource_archive_contains_symlink")
            if info.is_dir():
                continue
            expanded[0] += info.file_size
            if expanded[0] > MAX_UNPACKED_BYTES:
                raise RuntimeError("pinned_resource_unpacked_size_limit_exceeded")
            target = destination / "corpora" / Path(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("xb") as sink:
                shutil.copyfileobj(source, sink, length=1024 * 1024)


def _resource_manifest(root: Path) -> tuple[str, int]:
    corpora = root / "corpora"
    required = (corpora / "stopwords" / "english", corpora / "wordnet" / "index.noun")
    if not all(path.is_file() and not path.is_symlink() for path in required):
        raise RuntimeError("pinned_resource_archive_missing_required_wordnet_or_stopwords_file")
    files = sorted(path for path in corpora.rglob("*") if path.is_file())
    if any(path.is_symlink() for path in files):
        raise RuntimeError("pinned_resource_tree_contains_symlink")
    rows = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {relative}")
    content = "\n".join(rows) + "\n"
    manifest = root / "RESOURCE_SHA256SUMS.txt"
    manifest.write_text(content, encoding="utf-8")
    return hashlib.sha256(content.encode("utf-8")).hexdigest(), len(files)


def acquire(destination: Path, *, environ=None, wordnet_rights_reviewed=False,
            stopwords_rights_reviewed=False, opener_factory=_approved_opener) -> dict:
    env = dict(os.environ if environ is None else environ)
    if not wordnet_rights_reviewed or not stopwords_rights_reviewed:
        raise RuntimeError("separate_wordnet_and_stopwords_rights_review_required; acquisition_not_attempted")
    opener = opener_factory(env)
    if destination.exists():
        raise FileExistsError("destination_must_not_exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_parent = Path(tempfile.mkdtemp(prefix="oe-valentine-resources-", dir=destination.parent))
    try:
        archives = {name: _download(name, opener, temp_parent) for name in RESOURCES}
        destination.mkdir(mode=0o700)
        expanded = [0]
        for name, path in archives.items():
            _extract_package(path, name, destination, expanded)
        manifest_sha, resource_file_count = _resource_manifest(destination)
        receipt = {
            "schema_version": "1.0",
            "status": "pinned_offline_resources_acquired_not_executed",
            "repository": "https://github.com/nltk/nltk_data",
            "commit": DATA_COMMIT,
            "resources": {name: {"sha256": pin["sha256"], "size_bytes": pin["size"]}
                          for name, pin in RESOURCES.items()},
            "resource_file_count": resource_file_count,
            "unpacked_bytes": expanded[0],
            "resource_manifest_sha256": manifest_sha,
            "wordnet_rights_reviewed": True,
            "stopwords_rights_reviewed": True,
            "source_execution_performed": False,
        }
        (destination / "RESOURCE_ACQUISITION_RECEIPT.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return receipt
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(temp_parent, ignore_errors=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--wordnet-rights-reviewed", action="store_true")
    parser.add_argument("--stopwords-rights-reviewed", action="store_true")
    args = parser.parse_args(argv)
    try:
        receipt = acquire(args.destination,
                          wordnet_rights_reviewed=args.wordnet_rights_reviewed,
                          stopwords_rights_reviewed=args.stopwords_rights_reviewed)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
