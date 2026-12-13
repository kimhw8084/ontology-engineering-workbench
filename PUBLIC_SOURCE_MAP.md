# Public requirement-to-source map

This map identifies candidate code paths for each unchanged technical acceptance workstream. It records no pass status. Individual source obligation IDs map to these sections in `TRACEABILITY.csv`.

| Requirement | Public source paths |
|---|---|
| E01 Registry | `workbench/platform_store.py`, `workbench/module_pack.py`, `workbench/federation.py`, `tests/test_external_platform.py`, `tests/test_external_migration.py` |
| E02 Intake | `workbench/source_adapters.py`, `workbench/tri_source.py`, `workbench/tri_store.py`, source adapter contracts, `tests/test_external_intake.py` |
| E03 Mapping/query | `workbench/mapped_query.py`, `workbench/mapped_join.py`, `workbench/join_profile.py`, query and schema-match contracts, `tests/test_external_mapped_query.py` |
| E04 Construction | `workbench/construction.py`, `workbench/batch_construction.py`, `workbench/platform_store.py`, `tests/test_external_runtime.py` |
| E05 Standards | `workbench/instance_validation.py`, `workbench/model_rdf.py`, `workbench/semantic_export.py`, validation contracts |
| E06 Supply chain | `OSS_CANDIDATES.csv`, `PUBLIC_RUNBOOK.md`, `PUBLICATION_REVIEW_REQUIRED.md` |
| E07 Serving | `workbench/api.py`, `workbench/runtime_api.py`, `workbench/client.py`, `workbench/mcp_adapter.py`, generated REST/OpenAPI/MCP contracts |
| E08 Work/reuse | `workbench/object_work.py`, `workbench/runtime.py`, `contracts/object_event_snapshot_v1.schema.json`, `tests/test_external_runtime.py` |
| E09 Enterprise runtime | `workbench/deployment_config.py`, `workbench/runtime_backup.py`, `workbench/platform_store.py`, authorization and recovery tests |
| E10 Independent evaluation | `PUBLIC_ACCEPTANCE.md`, `TRACEABILITY.csv`, selected tests; independent gold remains separately supplied |
| E11 UI-ready handoff | `API_HANDOFF.md`, generated REST/OpenAPI/MCP contracts |
| E12 Release/pilot | `PUBLIC_RUNBOOK.md`, `tools/verify_public_candidate.py`, `tests/run_public.py` |

G0–G9 map to the corresponding `PUBLIC_ACCEPTANCE.md` sections. `TRACEABILITY.csv` maps each of the 116 original obligation IDs individually to one or more E workstreams and public source paths without copying private owner text or status evidence.
