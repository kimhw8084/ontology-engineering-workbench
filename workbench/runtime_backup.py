"""Quiesced local backup/restore for the integrated SQLite reference runtime."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from contextlib import closing

from .core import Invalid, canonical
from .runtime import IntegratedRuntime


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup_db(source, destination):
    if source.is_symlink() or not source.is_file():
        raise Invalid("Runtime database missing or unsafe")
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(source, timeout=10)) as src, closing(sqlite3.connect(destination, timeout=10)) as dst:
            src.backup(dst, pages=256)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Invalid("Runtime backup integrity check failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def backup_runtime(runtime, destination, *, quiesced=False):
    """Create an exclusive verified local snapshot; caller must stop writes/workers."""
    if not quiesced:
        raise Invalid("Stop API mutations and construction workers before backup")
    target = Path(destination)
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = []
    try:
        platform_dest = target / "platform.sqlite"
        _backup_db(runtime.platform.path, platform_dest)
        files.append(dict(path="platform.sqlite", sha256=_sha(platform_dest)))
        research_dir = target / "research"
        research_dir.mkdir(mode=0o700)
        for project, store in sorted(runtime.research.stores.items()):
            name = f"research/{project}.research.sqlite"
            dest = target / name
            _backup_db(Path(store.path), dest)
            files.append(dict(path=name, sha256=_sha(dest)))
        manifest = dict(schema_version="1.0", created_at=time.time(), projects=sorted(runtime.research.stores),
                        files=files, includes_secrets=False, connectors_included=False,
                        consistency="quiesced cross-database snapshot; API writes and workers must be stopped")
        manifest["sha256"] = hashlib.sha256(canonical(manifest).encode()).hexdigest()
        manifest_path = target / "manifest.json"
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(manifest, indent=2) + "\n")
        return dict(status="verified_local_runtime_backup", path=str(target), sha256=manifest["sha256"],
                    databases=len(files), projects=manifest["projects"], production_dr=False)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise


def restore_runtime(source, destination, projects, *, transports=None):
    """Restore to a new path only after verifying every digest and SQLite database."""
    src = Path(source)
    target = Path(destination)
    if src.is_symlink() or not src.is_dir() or target.exists() or target.is_symlink():
        raise Invalid("Restore source must be safe and destination must be new")
    manifest_path = src / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise Invalid("Runtime backup manifest missing")
    try:
        manifest = json.loads(manifest_path.read_text())
    except (ValueError, UnicodeError):
        raise Invalid("Runtime backup manifest invalid")
    unsigned = {k: v for k, v in manifest.items() if k != "sha256"}
    expected_sha = hashlib.sha256(canonical(unsigned).encode()).hexdigest()
    if manifest.get("sha256") != expected_sha or manifest.get("schema_version") != "1.0":
        raise Invalid("Runtime backup manifest digest invalid")
    if manifest.get("projects") != sorted(projects):
        raise Invalid("Runtime backup project scope mismatch")
    expected_paths = {"platform.sqlite", *(f"research/{project}.research.sqlite" for project in projects)}
    entries = manifest.get("files")
    if not isinstance(entries, list) or {x.get("path") for x in entries if isinstance(x, dict)} != expected_paths:
        raise Invalid("Runtime backup file inventory invalid")
    actual_paths = {str(path.relative_to(src)) for path in src.rglob("*") if path.is_file()}
    if actual_paths != expected_paths | {"manifest.json"} or any(path.is_symlink() for path in src.rglob("*")):
        raise Invalid("Runtime backup contains unexpected files")
    for item in entries:
        rel = Path(item["path"])
        path = src / rel
        if rel.is_absolute() or ".." in rel.parts or path.is_symlink() or not path.is_file() or _sha(path) != item.get("sha256"):
            raise Invalid("Runtime backup database digest invalid")
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Invalid("Runtime backup database integrity invalid")
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        (target / "research").mkdir(mode=0o700)
        for item in entries:
            rel = Path(item["path"])
            shutil.copyfile(src / rel, target / rel)
            (target / rel).chmod(0o600)
        runtime = IntegratedRuntime(target, projects, transports=transports)
        return runtime, dict(status="verified_local_runtime_restore", projects=sorted(projects),
                             databases=len(entries), secrets_restored=False, production_dr=False)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
