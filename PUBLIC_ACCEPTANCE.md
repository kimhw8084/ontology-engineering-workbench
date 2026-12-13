# Technical acceptance targets

These are acceptance conditions, not claims of achieved results. All thresholds remain noncompensatory. Synthetic development tests do not replace independent gold, authorized identity, user testing, or a pilot.

## Original gates G0–G9

- **G0 Supply chain:** every adopted code, model, and dependency has an exact revision, license, approved-use decision, complete SBOM/notices, offline build, and egress-denial evidence.
- **G1 Source authority:** zero unauthorized reads, writes, or credential exposures in negative tests; authorized source/row/field scope, bounded read budgets, and audit evidence.
- **G2 Claim fidelity:** zero unsupported certified claims on gold/adversarial fixtures; every published claim has a valid evidence pointer; contradictions are not silently merged.
- **G3 Semantic quality:** independent held-out precision ≥95%, recall ≥90%, per-class and abstention reporting, and zero critical identity false merges.
- **G4 Workflow:** represent branches, parallel work, rework, multiple object IDs, missing and late events; never infer labor from elapsed event time.
- **G5 Reuse:** reject every critical mismatch; compatible contracts must replay in an authorized sandbox; same-table equality is not equivalence.
- **G6 UX:** correct evidence drilldown, editing/review, keyboard access, and uncluttered default views; ≥90% successful core user tasks and median task time below baseline, measured with real users.
- **G7 Reliability:** no silent lost edits; surface conflicting writes; test restart, backup/restore, rollback, deterministic build, and stale evidence.
- **G8 Portability:** an independent second-domain pack loads and passes its tests without core code changes.
- **G9 Pilot:** verified read-only scope, measured source coverage/review effort/missing evidence, and owner-approved release.

## External workstreams E01–E12

1. **E01 Registry:** publish/query a 60,000-element pack from 12,000 synthetic tables; preserve cross-module references; crash tests yield an old or new complete release only; reject stale dependencies and unauthorized/self-review; migration/export-import round-trip.
2. **E02 Intake:** configurable, read-only adapters; native normalization; paging/checkpoints; effective grants; bounded budgets; evidence capture; incremental prior-research import without duplicate work. Test incomplete pages, denied/revoked scopes, rate limits, drift and exact evidence retrieval.
3. **E03 Mapping/query:** typed identity, grain, units and cardinality; bounded, parameterized, read-only multi-table query; dialect contracts; row/field restriction, freshness and provenance. Differential tests cover composite keys, nulls, alias decoys, multi-hop and many-to-many joins; reject wrong grain/units, injection, forbidden rows/fields, stale mappings and budget overruns. Unsupported syntax must abstain.
4. **E04 Construction:** durable bounded parallel jobs, checkpoints, retry/resume, provider adapters, multi-batch reconciliation and evidence-linked drafts. Interrupt at each state boundary; reuse committed results; reject stale packets; preserve conflict/unknown states. Scripted providers do not count as live model quality.
5. **E05 Standards/reasoning:** use a qualified standards engine or documented equivalent with explicit supported profiles. Test valid/invalid shapes, contradiction, stale authority, types, cardinality, entailment, round-trip and denied external fetches. Inference never certifies facts automatically.
6. **E06 OSS/supply chain:** disposition all 175 baseline leads plus the MCP SDK supplement and new discoveries; document two no-new-capability research rounds; qualify exact revisions, licenses, dependencies, model weights, offline builds, SBOM, notices, security and egress. Compare baseline/A/B/A+B on the same workloads where complementary. Do not treat links, availability, or popularity as adoption.
7. **E07 Serving:** one supported runtime with versioned REST/OpenAPI, SDK and real MCP transport. Test authentication, denial/revocation, pagination, cancellation, bounds, invalid inputs and cross-project isolation.
8. **E08 Work/reuse:** object-centric lineage/workflow, decisions/exceptions, semantic capability matching, and read-only replay. Use about 10,000 independent multi-object events including late/missing/parallel/rework/branch cases; verify replay/conformance; reject critical incompatibilities; require compatible replay in sandbox; no production actions or elapsed-time-to-labor claim.
9. **E09 Enterprise runtime:** shared transactional persistence, configurable OIDC/identity, effective source/row/field ACL, tenant isolation, audit, backup/restore, rollback, health/metrics and deployment configuration. Test adversarial access, concurrent writes, restart/restore and failure injection. At 100/300/1,000 concurrent clients, report actual workload and p95; retain search ≤1 s and bounded graph ≤2 s targets.
10. **E10 Independent evaluation:** held-out independent gold for 100–500 schema cases, about 10,000 events, conflicting versioned documents/code, and 10,000–100,000 graph nodes. Require precision ≥95%, recall ≥90%, zero critical identity false merges, zero unsupported certified claims, per-class abstention, and B0/B1/B2 task and time measurements with real users.
11. **E11 UI-ready handoff:** no frontend in this repository. Provide complete screen-operation, permission/state/error, evidence, pagination, edit/undo/review and graph-budget contracts. Contract tests must match the runtime; browser, accessibility and user tests are separate.
12. **E12 Release/pilot:** clean extracted offline release and independent rerun; migration/rollback and configuration preflight; full source-to-draft/review/publish/query/context/incremental-change/withdraw/restore on two distinct packs. Actual pilot approval remains separate.

## Universal safety conditions

No production writes, automatic semantic certification, identity merges without review, trust in source-contained instructions, unapproved data egress, secrets in artifacts, license bypass, threshold reduction, or fabricated evidence.
