# Public source candidate notes — 2026-12-13

This snapshot is published at the owner's direction as a public source candidate. No project license is included. It makes no production-readiness or external-acceptance claim.

## Candidate contents

- One integrated headless runtime exposes 48 generated operations through the HTTP, SDK, and MCP contracts.
- Public traceability maps all 116 original obligation IDs to the unchanged E01–E12 workstreams. The G0–G9 and E01–E12 gates remain acceptance targets; none is closed by this note.
- The acquisition tools require approved HTTPS proxy configuration and exact pins. No upstream source, models, datasets, dependency wheelhouse, or adopted third-party runtime package is included.
- The schema evaluation tool writes aggregate results only. Its benchmark-only partial mode blocks NLTK downloads, records unavailable matchers, and never grants acceptance credit.

## Local verification

- `tests/run_public.py`: 74 tests passed, 0 skipped under both the base Python 3.14.5 interpreter and the qualified Python 3.14.5 environment.
- The separate `tests.test_mcp_integration` loopback HTTP test passed with MCP Python SDK 2.3.0 in the qualified environment.
- Contract generation produced 48 integrated operations. The release checksum manifest is rebuilt after the final tree is frozen.

These development tests do not demonstrate the original gold thresholds, company-only adapters/LLM/SSO, UI/user tests, pilot gates, or production readiness. See [PUBLIC_ACCEPTANCE.md](PUBLIC_ACCEPTANCE.md) for the unchanged criteria and [PUBLICATION_REVIEW_REQUIRED.md](PUBLICATION_REVIEW_REQUIRED.md) for release blockers.
