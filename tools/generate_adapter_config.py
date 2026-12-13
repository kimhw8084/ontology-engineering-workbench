"""Generate a non-executable organization read-only adapter composition template."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.core import Invalid
from workbench.deployment_config import generate_adapter_template
from workbench.tri_source import read_json


def write_new_private(path, body):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--grant", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    grant = read_json(args.grant, 256 * 1024)
    template = generate_adapter_template(grant)
    write_new_private(args.out, json.dumps(template, ensure_ascii=False, indent=2) + "\n")
    print(f"template generated: project={template['project']} scopes={len(template['transport_factories'])} status={template['status']}")


if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, ValueError) as exc:
        raise SystemExit(f"adapter template generation failed: {exc}")
