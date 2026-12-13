# Public technical continuation runbook

This runbook describes work on public code and synthetic or independently licensed public fixtures only. It does not authorize access to private systems, publication, production changes, or automatic execution of downloaded code.

## Workflow

1. Read `PUBLIC_ACCEPTANCE.md`, `PUBLIC_SOURCE_MAP.md`, and `PUBLICATION_REVIEW_REQUIRED.md`. Keep every threshold unchanged.
2. Use an isolated branch/worktree per workstream; keep one owner for shared API/schema changes. Work concurrently only on independent files and bounded local resources.
3. Use public or synthetic fixtures with verified redistribution terms. Inspect exact source commits, license files, transitive dependencies, model weights, security findings and offline build behavior before execution. Do not fetch floating HEAD or run unreviewed repository instructions.
4. Compare candidates on the same fixtures and budgets. Preserve baseline results and negative outcomes. Do not convert a weak result into a pass by changing labels, thresholds or denominators.
5. Integrate only reviewed changes into `workbench.runtime.IntegratedRuntime`; isolated demonstrations do not count as completion. Regenerate operation contracts with `python3 tools/build_runtime_contracts.py` and run `python3 tools/verify_public_candidate.py`.
6. Keep independent evaluation labels held out from implementation and prompt development. Report real task-time measures separately from synthetic elapsed time.
7. This repository is published at the owner's direction without a project license; public visibility grants no reuse rights. Before adding a project license or bundled third-party artifacts, complete an independent source/license review and obtain the required rights approvals.

## Dependency discovery and pinned acquisition

`python3 tools/discover_artifacts.py` prints interpreter/tool availability, package versions, whether a policy-designated HTTPS proxy is configured, whether filename-matched wheel/archive artifacts are present in local caches, and whether a local NLTK resource directory exists. It never prints proxy values, user names, or machine paths.

`tools/acquire_oss_source.py` requires a full 40-character commit, a public GitHub URL, one of the reviewed permissive SPDX identifiers, and an HTTPS proxy in the environment. For example:

```sh
python3 tools/acquire_oss_source.py \
  --repository https://github.com/delftdata/valentine \
  --commit 19029e3c9b1c3d5fc514ab601f658307c37c8e1c \
  --license Apache-2.0 \
  --destination /approved-cache/valentine-1.1.1
```

The tool acquires Git objects without a checkout and never executes upstream instructions. It refuses direct network access when the approved proxy is absent, checks the requested commit and root license text, and records dependency-manifest paths. Human rights review, full dependency closure, security review, model/data rights, offline build, SBOM and artifact hashes remain required before adoption. See `OSS_PIN_RECORDS.csv` for current review pins.

For Python wheels, first produce an organization-reviewed lock in which every direct and transitive requirement is pinned with `==` and each allowed wheel has a SHA-256 hash. Then run `python3 tools/acquire_python_wheelhouse.py --lock /approved/locks/qualification.lock --destination /approved-cache/ontology-wheels`. The tool honors the approved HTTPS proxy or pip proxy setting, refuses direct acquisition, requires binary wheels, checks the downloaded hashes against the lock, and never installs or runs package code. No placeholder lock is shipped because dependency selection and redistribution have not been approved.

For Valentine's offline matcher data, inspect `OSS_OFFLINE_RESOURCE_PINS.csv` and complete a separate rights review for both corpora. Then set the policy-designated `OE_APPROVED_HTTPS_PROXY` variable and run `python3 tools/acquire_valentine_resources.py --destination /approved-cache/valentine-nltk-data --wordnet-rights-reviewed --stopwords-rights-reviewed`. The tool downloads only the exact pinned archives through that proxy, checks their SHA-256 and size, rejects unsafe ZIP paths, extracts the required files, and writes the hash manifest consumed by the runtime. It never installs or executes downloaded code. The stopwords package has no declared license in its pinned package metadata, so do not acquire it until its source rights are resolved.

## Workload-equivalent schema evaluation

Prepare a locally authorized two-table provider projection matching `contracts/schema_match_provider_v1.json` and a separate held-out gold JSON containing only `positive_pairs` and `critical_negative_pairs`. Keep both outside the source tree. Run:

```sh
python3 tools/benchmark_schema_matching.py \
  --bundle /approved-local-fixtures/schema-projection.json \
  --gold /approved-local-fixtures/held-out-gold.json \
  --output /approved-local-results/schema-benchmark.json
```

The harness reports precision/recall at the number of gold positives for each matcher channel, the integrated reciprocal-rank result, a physical-overlap alternative, leave-one-channel-out ablations, and an exact-name baseline. It stores hashes and aggregate counts only. `physical_sample_overlap` remains outside the production ranking until independent gold shows that it improves the accepted operating point. The production mapping API remains unavailable without exact offline NLTK resources. The benchmark-only partial mode blocks every NLTK download, runs only methods that execute with installed pinned code, records per-method failures, and marks the receipt `measured_partial_candidate_rankings` with no acceptance credit. A missing engine package still produces a blocked receipt. Synthetic smoke fixtures and provider-authored labels do not satisfy independent gold or live-model gates.

## Parallel work

The `public_candidate_launch/` directory contains 19 generic task prompts. They assume isolated workspaces, public/synthetic data, reviewed dependencies, and no private-system access. They are task templates, not evidence, approvals, or authority to publish.

## Local commands

```sh
python3 tools/build_runtime_contracts.py
python3 tools/verify_public_candidate.py
python3 tools/package_public_candidate.py --output /approved-output/ontology-workbench-source.zip
```

The packager creates a deterministic stored ZIP outside the candidate tree. It omits `.git`, Python caches, and operating-system metadata. Extract the ZIP into a clean directory and run `python3 tools/verify_public_candidate.py --require-no-skips` again before treating the archive as reproducible.

Optional third-party integrations are not bundled or implicitly approved. Review their exact current pins, licenses and dependencies before enabling an optional test or runtime provider.
