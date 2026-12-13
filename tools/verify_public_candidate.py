"""Verify the candidate manifest and run its public regression suite offline."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "SHA256SUMS.txt"

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def verify_manifest():
    rows = MANIFEST.read_text(encoding="utf-8").splitlines()
    expected = {}
    for row in rows:
        m = re.fullmatch(r"([a-f0-9]{64})  ([A-Za-z0-9_./-]+)", row)
        if not m:
            raise ValueError("invalid checksum manifest row")
        sha, rel = m.groups()
        path = PurePosixPath(rel)
        if path.is_absolute() or ".." in path.parts or rel in expected:
            raise ValueError("unsafe or duplicate manifest path")
        expected[rel] = sha
    actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file() and
              p != MANIFEST and ".git" not in p.parts and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    if actual != set(expected):
        raise ValueError("manifest coverage mismatch")
    for rel, sha in expected.items():
        p = ROOT / rel
        if p.is_symlink() or digest(p) != sha:
            raise ValueError("checksum mismatch: " + rel)
        if PurePosixPath(rel).name.startswith("._") or PurePosixPath(rel).name in {".DS_Store", "Thumbs.db", "Desktop.ini"} or "__MACOSX" in PurePosixPath(rel).parts:
            raise ValueError("OS metadata in candidate")
    return len(expected)

def run_tests(python):
    result = subprocess.run([str(python), "tests/run_public.py"], cwd=ROOT, text=True, capture_output=True, timeout=900)
    output = result.stdout + result.stderr
    matches = re.findall(r"Ran (\d+) tests? in [^\n]+\n\n(OK(?: \(skipped=(\d+)\)?)?|FAILED[^\n]*)", output)
    tests = sum(int(x[0]) for x in matches) if matches else None
    skipped = sum(int(x[2] or 0) for x in matches) if matches else None
    passed = result.returncode == 0 and bool(matches) and all(x[1].startswith("OK") for x in matches)
    return passed, tests, skipped, output

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--require-no-skips", action="store_true")
    args=parser.parse_args()
    checked=verify_manifest()
    passed, tests, skipped, output=run_tests(args.python)
    status="pass" if passed and not (args.require_no_skips and skipped != 0) else "fail"
    print(json.dumps({"status":status,"manifest_entries":checked,"tests_run":tests,"tests_skipped":skipped,"test_exit_code":0 if passed else 1,"python":Path(args.python).name},indent=2))
    print(output,end="")
    return 0 if status=="pass" else 1

if __name__ == "__main__":
    raise SystemExit(main())
