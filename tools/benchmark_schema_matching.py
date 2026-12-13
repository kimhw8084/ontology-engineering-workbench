"""Measure integrated schema candidate rankings against a separately held gold file.

The command is local-only. It reports aggregate metrics and fixture hashes; it
never prints or stores source labels, values, locators, evidence, or gold pairs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workbench.valentine_adapter import EngineUnavailable, propose


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _validated_labels(bundle: dict, gold: dict) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    if not isinstance(gold, dict) or set(gold) != {"positive_pairs", "critical_negative_pairs"}:
        raise ValueError("gold_must_contain_positive_pairs_and_critical_negative_pairs")
    left, right = bundle["tables"]
    left_ids = {column["id"] for column in left["columns"]}
    right_ids = {column["id"] for column in right["columns"]}

    def pairs(key):
        raw = gold[key]
        if not isinstance(raw, list):
            raise ValueError("gold_pair_lists_must_be_arrays")
        parsed = set()
        for item in raw:
            if (not isinstance(item, list) or len(item) != 2
                    or not all(isinstance(value, str) for value in item)):
                raise ValueError("gold_pairs_must_be_two_string_identifiers")
            pair = (item[0], item[1])
            if pair[0] not in left_ids or pair[1] not in right_ids or pair in parsed:
                raise ValueError("gold_pair_is_duplicate_or_outside_the_two_authorized_tables")
            parsed.add(pair)
        return parsed

    positives = pairs("positive_pairs")
    negatives = pairs("critical_negative_pairs")
    if not positives or positives & negatives:
        raise ValueError("gold_requires_disjoint_nonempty_positive_pairs")
    return positives, negatives


def evaluate_ranked_pairs(ranked, positives, critical_negatives) -> dict:
    """Return precision/recall at the number of gold positives, with no label output."""
    k = len(positives)
    predicted = {tuple(pair) for pair in ranked[:k]}
    true_positive = len(predicted & positives)
    return {
        "k": k,
        "predicted": len(predicted),
        "true_positive": true_positive,
        "false_positive": len(predicted - positives),
        "false_negative": len(positives - predicted),
        "precision_at_k": true_positive / len(predicted) if predicted else 0.0,
        "recall_at_k": true_positive / len(positives),
        "critical_false_merge_candidates_at_k": len(predicted & critical_negatives),
    }


def run(bundle_path: Path, gold_path: Path, output_path: Path) -> tuple[int, dict]:
    if output_path.exists():
        raise FileExistsError("output_must_not_exist")
    bundle = _read_json(bundle_path)
    gold = _read_json(gold_path)
    positives, negatives = _validated_labels(bundle, gold)
    if len(positives) > 100:
        raise ValueError("gold_positive_pair_count_exceeds_current_candidate_limit")
    input_hash = hashlib.sha256((bundle_path.read_bytes() + gold_path.read_bytes())).hexdigest()
    started = time.perf_counter()
    try:
        proposals = propose(bundle, bundle["release_sha256"], 100,
                            include_benchmark_rankings=True, allow_partial_engine=True)
    except EngineUnavailable as error:
        report = {
            "schema_version": "1.0",
            "status": "blocked_engine_unavailable",
            "fixture_sha256": input_hash,
            "reason_code": str(error),
            "positive_pair_count": len(positives),
            "critical_negative_pair_count": len(negatives),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            "acceptance_credit": False,
        }
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
        return 2, report

    evaluation = proposals["benchmark_rankings"]
    metrics = {name: evaluate_ranked_pairs(ranked, positives, negatives)
               for name, ranked in evaluation["channels"].items()}
    metrics["integrated"] = evaluate_ranked_pairs(evaluation["integrated"], positives, negatives)
    metrics["integrated_plus_physical"] = evaluate_ranked_pairs(
        evaluation["integrated_plus_physical"], positives, negatives)
    metrics["ablation_without"] = {
        name: evaluate_ranked_pairs(ranked, positives, negatives)
        for name, ranked in evaluation["ablation_without"].items()
    }
    metrics["baseline_name_exact"] = _name_exact_baseline(bundle, positives, negatives)
    report = {
        "schema_version": "1.0",
        "status": "measured_partial_candidate_rankings" if proposals["status"] == "partial"
                  else "measured_candidate_rankings",
        "fixture_sha256": input_hash,
        "engine": proposals["engine"],
        "engine_resource_status": proposals["engine_resource_status"],
        "engine_resource_reason_code": proposals["engine_resource_reason_code"],
        "method_statuses": proposals["method_statuses"],
        "positive_pair_count": len(positives),
        "critical_negative_pair_count": len(negatives),
        "metrics": metrics,
        "physical_sample_overlap_integrated": False,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        "acceptance_credit": False,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    return 0, report


def _name_exact_baseline(bundle, positives, negatives) -> dict:
    import re
    left, right = bundle["tables"]
    normalize = lambda value: re.sub(r"[^a-z0-9]", "", (value or "").lower())
    ranked = []
    for a in left["columns"]:
        for b in right["columns"]:
            if normalize(a["name"]) and normalize(a["name"]) == normalize(b["name"]):
                ranked.append([a["id"], b["id"]])
    return evaluate_ranked_pairs(ranked, positives, negatives)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path, help="Authorized two-table provider projection JSON")
    parser.add_argument("--gold", required=True, type=Path, help="Private, held-out label JSON; stays local")
    parser.add_argument("--output", required=True, type=Path, help="New local aggregate receipt path")
    args = parser.parse_args(argv)
    try:
        code, report = run(args.bundle, args.gold, args.output)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({"status": "invalid_or_unavailable", "reason": str(error)}, sort_keys=True))
        return 2
    summary = {key: report[key] for key in ("status", "fixture_sha256", "engine",
                                            "engine_resource_status", "engine_resource_reason_code",
                                            "method_statuses", "positive_pair_count",
                                            "critical_negative_pair_count", "elapsed_ms", "acceptance_credit")
               if key in report}
    if "metrics" in report:
        summary["integrated"] = report["metrics"]["integrated"]
        summary["integrated_plus_physical"] = report["metrics"]["integrated_plus_physical"]
    if "reason_code" in report:
        summary["reason_code"] = report["reason_code"]
    print(json.dumps(summary, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
