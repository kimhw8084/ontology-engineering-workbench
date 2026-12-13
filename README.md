# Ontology Engineering Workbench — public source candidate

This is a public source candidate published to `kimhw8084/ontology-engineering-workbench` at the owner's direction. No project license is included, so this repository grants no additional reuse rights. Review ownership, attribution, and applicable policies before reuse.

The candidate contains the integrated headless runtime, typed API contracts, source-adapter interfaces, selected synthetic tests, generic acceptance thresholds, and a link-only OSS lead catalog. It contains no organization data, credentials, internal status/evaluation results, private history, bundled third-party source/data/model weights, or frontend. Optional adapter code requires separate dependency and license review before use.

The runtime is an engineering reference, not production-ready. It does not claim the acceptance targets have passed. The targets are documented in [PUBLIC_ACCEPTANCE.md](PUBLIC_ACCEPTANCE.md); the public path map and 116-ID trace mapping are in [PUBLIC_SOURCE_MAP.md](PUBLIC_SOURCE_MAP.md) and [TRACEABILITY.csv](TRACEABILITY.csv).

## Verify locally

Use a supported Python 3 interpreter. The core uses the Python standard library and SQLite. The optional MCP SDK client test is separate from the dependency-free default run.

```sh
python3 tools/verify_public_candidate.py
python3 tools/discover_artifacts.py
python3 -m unittest -v tests.test_mcp_integration  # only after separately reviewing/installing the optional SDK
```

For an approved acquisition environment, `tools/acquire_oss_source.py` fetches only a full pinned commit through a configured HTTPS proxy, verifies a recognized root license file, and writes a record. It does not check out, install, or execute upstream source. `tools/acquire_python_wheelhouse.py` accepts a complete exact-version/hash lock and downloads binary wheels only; it does not build, install, or execute them. `tools/acquire_valentine_resources.py` retrieves only the two exact NLTK data archives listed in `OSS_OFFLINE_RESOURCE_PINS.csv`, through the policy-designated proxy and after separate rights acknowledgments. `tools/benchmark_schema_matching.py` accepts local authorized schema projections and a separate held-out gold file, then writes aggregate metrics and fixture hashes without copying labels or source text into the receipt. Its benchmark-only partial mode disables NLTK downloads and measures only candidate methods that execute with installed pinned code; it is never used by the production API and grants no acceptance credit. See [PUBLIC_RUNBOOK.md](PUBLIC_RUNBOOK.md) for commands and limitations.

Read [PUBLIC_RUNBOOK.md](PUBLIC_RUNBOOK.md) and [PUBLICATION_REVIEW_REQUIRED.md](PUBLICATION_REVIEW_REQUIRED.md) before using this candidate.
