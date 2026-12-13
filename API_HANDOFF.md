# Headless API handoff

`workbench.runtime.IntegratedRuntime` is the supported integration owner. The runtime exposes versioned operation contracts shared by REST/OpenAPI and MCP. A standard-library Python client is provided. No frontend is included.

The API includes evidence intake and inspection, draft construction and review, model validation/export, typed module registry and federation, bounded semantic/multi-table query, object-event evidence, agent context and backup/recovery operations. The checked-in contracts are `contracts/runtime_operations_v1.json`, `contracts/openapi.runtime_v1.json`, and `contracts/mcp_server_v1.json`; regenerate them with `python3 tools/build_runtime_contracts.py`.

Clients provide a principal token through the trusted host. Requests cannot choose source credentials, URLs, prompts, providers or grants. Access is role-scoped and read-only for external source adapters. Responses preserve evidence identifiers, source/version pins, pagination and explicit denied, stale, incomplete, conflict, review-required and abstention states. Client code must not turn a proposed mapping, inferred claim, successful validation, or replay result into automatic certification or execution.

See `contracts/source_adapter_v1.json`, `contracts/multi_table_query_v1.json`, `contracts/object_event_snapshot_v1.schema.json`, and `contracts/schema_match_provider_v1.json` for the adapter and query boundaries.

The current operation inventory contains 48 operations; schemas are generated and parity-tested. The count describes this candidate snapshot, not independent acceptance.
