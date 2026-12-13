"""Build a deterministic source ZIP while excluding caches and OS metadata."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import tempfile
import zipfile


EXCLUDED_PARTS = {".git", "__pycache__", "__MACOSX"}
EXCLUDED_NAMES = {".DS_Store", "Thumbs.db", "Desktop.ini"}


def _included(path: Path, root: Path) -> bool:
    relative = PurePosixPath(path.relative_to(root).as_posix())
    return not (
        any(part in EXCLUDED_PARTS for part in relative.parts)
        or relative.suffix == ".pyc"
        or relative.name in EXCLUDED_NAMES
        or relative.name.startswith("._")
    )


def package(root: Path, output: Path) -> dict:
    root = root.resolve(strict=True)
    output = output.resolve()
    if not root.is_dir() or output.is_relative_to(root):
        raise ValueError("output_must_be_outside_candidate_directory")
    if output.exists():
        raise FileExistsError("output_must_not_exist")
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not _included(path, root):
            continue
        if path.is_symlink():
            raise ValueError("candidate_must_not_contain_file_symlinks")
        files.append(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".candidate-", suffix=".zip", dir=output.parent,
                                         delete=False) as temp:
            temp_path = Path(temp.name)
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for path in files:
                relative = path.relative_to(root).as_posix()
                info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = (0o100644 | 0o444) << 16
                archive.writestr(info, path.read_bytes())
        temp_path.replace(output)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        return {"status": "source_archive_created", "file_count": len(files),
                "size_bytes": output.stat().st_size, "sha256": digest,
                "compression": "stored", "excluded_os_metadata": True}
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        output.unlink(missing_ok=True)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        receipt = package(args.candidate, args.output)
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "failed", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
