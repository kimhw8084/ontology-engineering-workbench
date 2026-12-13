"""Import/export the legacy_format deterministic module-pack artifact without publishing it."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.core import Invalid, canonical
from workbench.module_pack import verify
from workbench.platform_store import PlatformStore
from workbench.tri_source import compile_export, read_json


def migrate(store_path, project, actor, export_path, grant_path, pack_path, output_path=None):
    target = Path(output_path) if output_path is not None else None
    if target is not None:
        if target.is_symlink():
            raise Invalid("Unsafe export target")
        if target.exists():
            raise FileExistsError(target)
    source = compile_export(read_json(export_path), read_json(grant_path))
    pack = read_json(pack_path)
    verify(source, pack)
    if pack["project"] != project:
        raise Invalid("Migration project does not match source pack")
    store = PlatformStore(store_path)
    store.register_pack(project, actor, pack)
    exported = store.export_pack_bundle(project, pack["sha256"])
    if canonical(exported) != canonical(pack):
        raise Invalid("Module-pack export/import round trip failed")
    if target is not None:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as output:
            output.write(canonical(exported) + "\n")
    return dict(status="draft_pack_imported_and_exported", project=project,
                source_digest=source["sha256"], pack_sha256=pack["sha256"],
                modules=len(pack["modules"]), export_import_equal=True,
                approval_granted=False, published=False, semantic_certified=False,
                execution_authorized=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--actor", required=True, help="Local migration operator identifier; no credentials are read")
    parser.add_argument("--source-export", required=True, type=Path)
    parser.add_argument("--source-grant", required=True, type=Path)
    parser.add_argument("--legacy_format-pack", required=True, type=Path)
    parser.add_argument("--export-copy", type=Path)
    args = parser.parse_args()
    print(json.dumps(migrate(args.store, args.project, args.actor, args.source_export,
                             args.source_grant, args.cp10_pack, args.export_copy), indent=2))


if __name__ == "__main__":
    main()
