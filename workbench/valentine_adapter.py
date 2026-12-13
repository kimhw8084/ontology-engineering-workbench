"""Offline, evidence-only candidate generation through Valentine 1.1.1.

The adapter never merges or certifies mappings. It accepts only a trusted
in-process source provider's authorized projection; API callers cannot send
table contents, URLs, paths, credentials, model prompts, or engine settings.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import importlib.metadata
from functools import lru_cache
import math
import os
from pathlib import Path
import re

from .core import Invalid, canonical

METHODS = ("coma_schema", "coma_hybrid", "cupid", "similarity_flooding", "jaccard_values")
ID_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")


class EngineUnavailable(Exception):
    pass


def _offline_resources() -> None:
    directory = os.environ.get("OE_VALENTINE_NLTK_DATA")
    root = (Path(directory) if directory else Path(__file__).resolve().parents[1] / "oss" / "valentine-nltk-data")
    if not root.is_absolute():
        raise EngineUnavailable("pinned_offline_nltk_data_path_must_be_absolute")
    _verify_offline_resources(str(root))


def _disable_nltk_download_fallbacks(root: Path | None = None) -> None:
    """Keep diagnostic matcher calls local when optional NLTK data is absent."""
    try:
        import nltk
        if root is not None:
            nltk.data.path[:] = [str(root)]
        nltk.download = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("NLTK downloads are disabled"))
        nltk.word_tokenize = lambda text, *args, **kwargs: nltk.tokenize.word_tokenize(
            text, preserve_line=True)
        import valentine.utils.utils as valentine_utils
        valentine_utils.ensure_nltk_data = lambda: (_ for _ in ()).throw(
            RuntimeError("NLTK downloads are disabled"))
        from valentine.algorithms.cupid import linguistic_matching
        linguistic_matching._ensure_nltk_data = valentine_utils.ensure_nltk_data
        from valentine.algorithms.coma.similarity import tfidf
        tfidf.ensure_nltk_data = valentine_utils.ensure_nltk_data
    except Exception as error:
        raise EngineUnavailable("valentine_engine_unavailable") from error


@lru_cache(maxsize=4)
def _verify_offline_resources(directory: str) -> None:
    root = Path(directory)
    try:
        root = root.resolve(strict=True)
    except OSError as error:
        raise EngineUnavailable("pinned_offline_nltk_resources_unavailable") from error
    stopwords = root / "corpora/stopwords/english"
    wordnet_dir = root / "corpora/wordnet"
    manifest = root / "RESOURCE_SHA256SUMS.txt"
    if not manifest.is_file() or manifest.is_symlink():
        raise EngineUnavailable("pinned_offline_nltk_manifest_missing")
    expected = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  (corpora/[A-Za-z0-9_./-]+)", line)
        if not match or ".." in Path(match.group(2)).parts or match.group(2) in expected:
            raise EngineUnavailable("pinned_offline_nltk_manifest_invalid")
        expected[match.group(2)] = match.group(1)
    actual = {path.relative_to(root).as_posix() for path in (root / "corpora").rglob("*")
              if path.is_file() and not path.is_symlink()}
    if actual != set(expected):
        raise EngineUnavailable("pinned_offline_nltk_resources_incomplete")
    for relative, checksum in expected.items():
        path = root / relative
        if path.is_symlink() or _sha256(path) != checksum:
            raise EngineUnavailable("pinned_offline_nltk_resource_changed")
    if not stopwords.is_file() or not (wordnet_dir / "index.noun").is_file():
        raise EngineUnavailable("pinned_offline_nltk_layout_invalid")
    try:
        _disable_nltk_download_fallbacks(root)
        nltk.data.find("corpora/stopwords/english")
        nltk.data.find("corpora/wordnet")
        from nltk.corpus import wordnet
        if wordnet.get_version() != "3.0":
            raise EngineUnavailable("pinned_offline_wordnet_version_mismatch")
    except Exception as error:
        raise EngineUnavailable("pinned_offline_nltk_resources_unavailable") from error


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _id(value, label: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise Invalid(f"Invalid {label}")
    return value


def _sha(value, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise Invalid(f"Invalid {label}")
    return value


def _validate_bundle(bundle: object, release_sha256: str) -> tuple[dict, dict]:
    if not isinstance(bundle, dict) or set(bundle) != {
        "schema_version", "release_sha256", "tables", "authorization", "evidence", "semantic_assessments"
    }:
        raise Invalid("Invalid trusted schema matching provider response")
    if bundle["schema_version"] != "1.0" or bundle["release_sha256"] != release_sha256:
        raise Invalid("Schema matching source release changed")
    auth = bundle["authorization"]
    if not isinstance(auth, dict) or set(auth) != {
        "scope_grants", "source_pins", "allow_schema_text", "allow_instance_samples",
        "allow_llm_reasoning", "read_only"
    }:
        raise Invalid("Invalid schema matching authorization envelope")
    if (auth["read_only"] is not True or type(auth["allow_schema_text"]) is not bool
            or type(auth["allow_instance_samples"]) is not bool or type(auth["allow_llm_reasoning"]) is not bool):
        raise Invalid("Schema matching must have explicit read-only grants")
    scopes, pins = auth["scope_grants"], auth["source_pins"]
    if not isinstance(scopes, list) or not 1 <= len(scopes) <= 100 or not isinstance(pins, list) or not 1 <= len(pins) <= 100:
        raise Invalid("Schema matching authorization budget exceeded")
    scope_ids = {_id(scope, "source scope grant") for scope in scopes}
    normalized_pins = []
    for pin in pins:
        if not isinstance(pin, dict) or set(pin) != {"source_id", "scope_id", "version", "sha256"}:
            raise Invalid("Invalid schema matching source pin")
        item = {key: _id(pin[key], f"source pin {key}") for key in ("source_id", "scope_id", "version")}
        item["sha256"] = _sha(pin["sha256"], "source pin digest")
        if item["scope_id"] not in scope_ids:
            raise Invalid("Unauthorized schema matching source pin")
        normalized_pins.append(item)
    evidence = bundle["evidence"]
    if not isinstance(evidence, list) or len(evidence) > 20000:
        raise Invalid("Schema matching evidence budget exceeded")
    pin_hashes = {pin["sha256"] for pin in normalized_pins}
    evidence_by_id = {}
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"id", "source_pin_sha256", "scope_id", "locator", "basis"}:
            raise Invalid("Invalid schema matching evidence reference")
        eid = _id(item["id"], "evidence id")
        if eid in evidence_by_id or _sha(item["source_pin_sha256"], "evidence source pin") not in pin_hashes:
            raise Invalid("Unpinned or duplicate schema matching evidence")
        if item["scope_id"] not in scope_ids or item["basis"] not in ("observed", "reviewed"):
            raise Invalid("Unauthorized schema matching evidence scope")
        if not isinstance(item["locator"], str) or not item["locator"] or len(item["locator"]) > 2000:
            raise Invalid("Invalid schema matching evidence locator")
        evidence_by_id[eid] = item
    tables = bundle["tables"]
    if not isinstance(tables, list) or len(tables) != 2:
        raise Invalid("Exactly two source tables are required")
    table_ids = set()
    total_values = 0
    for table in tables:
        if not isinstance(table, dict) or set(table) != {"id", "name", "description", "entity", "grain", "columns"}:
            raise Invalid("Invalid matching table projection")
        table["id"] = _id(table["id"], "table id")
        if table["id"] in table_ids:
            raise Invalid("Duplicate matching table id")
        table_ids.add(table["id"])
        for field in ("name", "description", "entity", "grain"):
            if table[field] is not None and (not isinstance(table[field], str) or len(table[field]) > 4000):
                raise Invalid("Invalid matching table metadata")
            if table[field] is not None and not auth["allow_schema_text"]:
                raise Invalid("Schema text is not authorized")
        columns = table["columns"]
        if not isinstance(columns, list) or not 1 <= len(columns) <= 250:
            raise Invalid("Matching table column budget exceeded")
        seen = set()
        for column in columns:
            expected = {"id", "name", "datatype", "description", "unit", "nullable", "unique", "key_position",
                        "role", "sample_values", "relationship_context", "evidence_ids"}
            if not isinstance(column, dict) or set(column) != expected:
                raise Invalid("Invalid matching column projection")
            column["id"] = _id(column["id"], "column id")
            if column["id"] in seen:
                raise Invalid("Duplicate matching column id")
            seen.add(column["id"])
            for field in ("name", "datatype", "description", "unit", "role"):
                if column[field] is not None and (not isinstance(column[field], str) or len(column[field]) > 4000):
                    raise Invalid("Invalid matching column metadata")
                if column[field] is not None and not auth["allow_schema_text"] and field != "datatype":
                    raise Invalid("Schema text is not authorized")
            if type(column["nullable"]) not in (bool, type(None)) or type(column["unique"]) not in (bool, type(None)):
                raise Invalid("Invalid matching column constraints")
            if column["key_position"] is not None and (type(column["key_position"]) is not int or not 0 <= column["key_position"] <= 250):
                raise Invalid("Invalid matching key position")
            if not isinstance(column["evidence_ids"], list) or len(column["evidence_ids"]) > 100:
                raise Invalid("Matching column evidence budget exceeded")
            if any(eid not in evidence_by_id for eid in column["evidence_ids"]):
                raise Invalid("Unresolved matching column evidence reference")
            samples = column["sample_values"]
            if not isinstance(samples, list) or len(samples) > 100:
                raise Invalid("Physical verification sample budget exceeded")
            if samples and not auth["allow_instance_samples"]:
                raise Invalid("Physical samples are not authorized")
            for value in samples:
                if not isinstance(value, (str, int, float, bool)) and value is not None:
                    raise Invalid("Invalid physical sample value")
                if isinstance(value, str) and len(value) > 4000:
                    raise Invalid("Physical sample value too large")
                if isinstance(value, float) and not math.isfinite(value):
                    raise Invalid("Non-finite physical sample value")
            total_values += len(samples)
            relationships = column["relationship_context"]
            if not isinstance(relationships, list) or len(relationships) > 100:
                raise Invalid("Matching graph context budget exceeded")
            for relation in relationships:
                if not isinstance(relation, dict) or set(relation) != {"direction", "role", "relation_type", "target_entity", "evidence_ids"}:
                    raise Invalid("Invalid matching graph relationship")
                if relation["direction"] not in ("in", "out") or not isinstance(relation["evidence_ids"], list):
                    raise Invalid("Invalid matching graph relationship")
                for key in ("role", "relation_type", "target_entity"):
                    if relation[key] is not None and (not isinstance(relation[key], str) or len(relation[key]) > 4000):
                        raise Invalid("Invalid graph relationship metadata")
                    if relation[key] is not None and not auth["allow_schema_text"] and key != "relation_type":
                        raise Invalid("Graph context text is not authorized")
                if any(eid not in evidence_by_id for eid in relation["evidence_ids"]):
                    raise Invalid("Unresolved relationship evidence reference")
    if total_values > 25000 or len(canonical(bundle).encode("utf-8")) > 8 * 1024 * 1024:
        raise Invalid("Schema matching bundle size budget exceeded")
    assessments = bundle["semantic_assessments"]
    if not isinstance(assessments, list) or len(assessments) > 62500:
        raise Invalid("Semantic assessment budget exceeded")
    if assessments and not auth["allow_llm_reasoning"]:
        raise Invalid("Approved semantic reasoning is not authorized")
    for assessment in assessments:
        if not isinstance(assessment, dict) or set(assessment) != {
            "left_column_id", "right_column_id", "score", "status", "evidence_ids", "reason_codes"
        }:
            raise Invalid("Invalid approved semantic assessment")
        if type(assessment["score"]) not in (int, float) or not 0 <= assessment["score"] <= 1:
            raise Invalid("Invalid semantic assessment score")
        if assessment["status"] not in ("candidate", "abstain"):
            raise Invalid("Invalid semantic assessment status")
        if not isinstance(assessment["evidence_ids"], list) or any(eid not in evidence_by_id for eid in assessment["evidence_ids"]):
            raise Invalid("Semantic assessment lacks pinned evidence")
        if not isinstance(assessment["reason_codes"], list) or len(assessment["reason_codes"]) > 20:
            raise Invalid("Invalid semantic assessment reasons")
        if any(not isinstance(code, str) or not ID_PATTERN.fullmatch(code) for code in assessment["reason_codes"]):
            raise Invalid("Invalid semantic assessment reason code")
    assessment_map = {(item["left_column_id"], item["right_column_id"]): item for item in assessments}
    if len(assessment_map) != len(assessments):
        raise Invalid("Duplicate approved semantic assessment")
    left_column_ids = {column["id"] for column in tables[0]["columns"]}
    right_column_ids = {column["id"] for column in tables[1]["columns"]}
    if any(left not in left_column_ids or right not in right_column_ids for left, right in assessment_map):
        raise Invalid("Semantic assessment references a column outside the authorized table pair")
    return {"tables": tables, "authorization": auth, "evidence": evidence_by_id,
            "pins": normalized_pins, "assessments": assessment_map}


def _engine_frame(table: dict, table_index: int, authorization: dict):
    import pandas as pd

    columns = []
    values_by_name = {}
    id_by_name = {}
    duplicate_count = {}
    for index, column in enumerate(table["columns"]):
        terms = []
        if authorization["allow_schema_text"]:
            terms.extend(value for value in (column["name"], column["description"], column["datatype"],
                                              column["unit"], column["role"]) if value)
            if table["name"]:
                terms.append(table["name"])
            if table["description"]:
                terms.append(table["description"])
            if table["entity"]:
                terms.append(table["entity"])
            if table["grain"]:
                terms.append(table["grain"])
        label = " ".join(terms) if terms else f"opaque_{table_index}_{index}"
        count = duplicate_count.get(label, 0)
        duplicate_count[label] = count + 1
        if count:
            label = f"{label} __duplicate_{table_index}_{count + 1}__"
        columns.append(label)
        id_by_name[label] = column["id"]
        values_by_name[label] = [str(value) if value is not None else "" for value in column["sample_values"]]
    row_count = max((len(values) for values in values_by_name.values()), default=0)
    records = [{name: values_by_name[name][row] if row < len(values_by_name[name]) else ""
                for name in columns} for row in range(row_count)]
    return pd.DataFrame.from_records(records, columns=columns), id_by_name


def _matcher(name: str):
    from valentine.algorithms import Coma, Cupid, JaccardDistanceMatcher, SimilarityFlooding
    if name == "coma_schema":
        return Coma(use_instances=False, use_schema=True)
    if name == "coma_hybrid":
        return Coma(use_instances=True, use_schema=True)
    if name == "cupid":
        return Cupid(process_num=1)
    if name == "similarity_flooding":
        return SimilarityFlooding()
    if name == "jaccard_values":
        from valentine.algorithms.jaccard_distance import StringDistanceFunction
        return JaccardDistanceMatcher(process_num=1, distance_fun=StringDistanceFunction.Levenshtein)
    raise KeyError(name)


def _physical_sample_check(left: dict, right: dict, authorization: dict) -> dict:
    base = {
        "status": "unavailable",
        "method": "exact_typed_sample_value_overlap",
        "semantics": "bounded authorized sample equality only; not business identity or a verified join",
        "sampled_value_equality_is_business_identity": False,
        "evidence_ids": [],
        "metrics": None,
    }
    if not authorization["allow_instance_samples"]:
        return {**base, "status": "not_authorized"}
    left_values, right_values = left["sample_values"], right["sample_values"]
    if not left_values or not right_values:
        return base

    def typed_counts(values):
        nulls = sum(value is None for value in values)
        counts = Counter((type(value).__name__, value) for value in values if value is not None)
        return nulls, counts

    left_nulls, left_counts = typed_counts(left_values)
    right_nulls, right_counts = typed_counts(right_values)
    shared = left_counts.keys() & right_counts.keys()
    left_total, right_total = sum(left_counts.values()), sum(right_counts.values())
    left_overlap = sum(left_counts[key] for key in shared)
    right_overlap = sum(right_counts[key] for key in shared)
    return {
        **base,
        "status": "sampled",
        "evidence_ids": sorted(set(left["evidence_ids"] + right["evidence_ids"])),
        "metrics": {
            "left_sample_count": len(left_values),
            "right_sample_count": len(right_values),
            "left_null_count": left_nulls,
            "right_null_count": right_nulls,
            "left_distinct_non_null_values": len(left_counts),
            "right_distinct_non_null_values": len(right_counts),
            "shared_distinct_typed_values": len(shared),
            "left_matching_sample_values": left_overlap,
            "right_matching_sample_values": right_overlap,
            "left_non_null_overlap_fraction": left_overlap / left_total if left_total else None,
            "right_non_null_overlap_fraction": right_overlap / right_total if right_total else None,
        },
    }


def propose(bundle: object, release_sha256: str, candidate_limit: int = 50,
            *, include_benchmark_rankings: bool = False,
            allow_partial_engine: bool = False) -> dict:
    """Return top review-only candidates and their independent evidence signals."""
    if type(candidate_limit) is not int or not 1 <= candidate_limit <= 100:
        raise Invalid("Invalid schema matching candidate limit")
    _sha(release_sha256, "reviewed release pin")
    if allow_partial_engine and not include_benchmark_rankings:
        raise Invalid("Partial schema engines are restricted to local benchmark mode")
    normalized = _validate_bundle(bundle, release_sha256)
    try:
        installed_version = importlib.metadata.version("valentine")
    except importlib.metadata.PackageNotFoundError as error:
        raise EngineUnavailable("valentine_engine_unavailable") from error
    if installed_version != "1.1.1":
        raise EngineUnavailable("valentine_version_pin_mismatch")
    resource_status, resource_reason = "verified", None
    try:
        _offline_resources()
    except EngineUnavailable as error:
        if not allow_partial_engine:
            raise
        _disable_nltk_download_fallbacks()
        resource_status, resource_reason = "unavailable", str(error)
    try:
        import warnings
        from valentine import valentine_match
        from valentine.algorithms.similarity_flooding.similarity_flooding import SimilarityFlooding
        import dateutil.parser
        from dateutil.parser import UnknownTimezoneWarning
        warnings.filterwarnings("ignore", category=UnknownTimezoneWarning)
    except ImportError as error:
        raise EngineUnavailable("valentine_engine_unavailable") from error
    left_table, right_table = normalized["tables"]
    left, left_name_to_id = _engine_frame(left_table, 0, normalized["authorization"])
    right, right_name_to_id = _engine_frame(right_table, 1, normalized["authorization"])
    scores: dict[str, dict[tuple[str, str], float]] = {method: {} for method in METHODS}
    method_statuses = {}
    for method in METHODS:
        try:
            result = valentine_match([left, right], _matcher(method), df_names=["source", "target"], instance_sample_size=100)
            for pair, raw_score in result.items():
                left_name, right_name = str(pair.source_column), str(pair.target_column)
                if left_name not in left_name_to_id or right_name not in right_name_to_id:
                    continue
                score = float(raw_score)
                if math.isfinite(score):
                    scores[method][(left_name_to_id[left_name], right_name_to_id[right_name])] = score
            method_statuses[method] = "available"
        except Exception:
            # A single optional matcher failure must not discard independent signals.
            method_statuses[method] = "failed"
    pairs = [(left_column["id"], right_column["id"])
             for left_column in left_table["columns"]
             for right_column in right_table["columns"]]
    rankings: dict[str, dict[tuple[str, str], int]] = {}
    for method in METHODS:
        ranked = sorted(((pair, score) for pair, score in scores[method].items() if score > 0),
                        key=lambda item: (-item[1], item[0]))
        distinct = sorted({score for _, score in ranked}, reverse=True)
        rank_by_score = {score: 1 + sum(other > score for other in distinct) for score in distinct}
        rankings[method] = {pair: rank_by_score[score] for pair, score in ranked}
    metadata = {(c["id"]): c for table in (left_table, right_table) for c in table["columns"]}
    assessments = normalized["assessments"]
    metadata_counts = {}
    graph_counts = {}
    semantic_scores = {}
    for left_column in left_table["columns"]:
        for right_column in right_table["columns"]:
            pair = left_column["id"], right_column["id"]
            exact = lambda key: (left_column[key] == right_column[key]
                                 if left_column[key] is not None and right_column[key] is not None else None)
            count = sum(value is True for value in (exact("datatype"), exact("unit"), exact("nullable"),
                                                     exact("unique"), exact("role"), exact("key_position")))
            if count:
                metadata_counts[pair] = count
            shared = {(entry["direction"], entry["role"], entry["relation_type"])
                      for entry in left_column["relationship_context"]
                      for other in right_column["relationship_context"]
                      if entry["direction"] == other["direction"] and entry["role"] is not None
                      and entry["role"] == other["role"] and entry["relation_type"] == other["relation_type"]}
            if shared:
                graph_counts[pair] = len(shared)
            assessment = assessments.get(pair)
            if assessment and assessment["status"] == "candidate" and assessment["score"] > 0:
                semantic_scores[pair] = float(assessment["score"])
    def descending_ranks(values):
        ordered = sorted(values.items(), key=lambda item: (-item[1], item[0]))
        return {pair: index + 1 for index, (pair, _) in enumerate(ordered)}
    rankings["metadata_exact"] = descending_ranks(metadata_counts)
    rankings["graph_relationship"] = descending_ranks(graph_counts)
    rankings["approved_semantics"] = descending_ranks(semantic_scores)
    physical_checks = {}
    physical_scores = {}
    for left_id, right_id in pairs:
        check = _physical_sample_check(metadata[left_id], metadata[right_id], normalized["authorization"])
        physical_checks[(left_id, right_id)] = check
        metrics = check["metrics"]
        if (check["status"] == "sampled" and metrics is not None
                and metrics["left_distinct_non_null_values"] >= 2
                and metrics["right_distinct_non_null_values"] >= 2
                and metrics["shared_distinct_typed_values"] >= 2):
            left_overlap = metrics["left_non_null_overlap_fraction"]
            right_overlap = metrics["right_non_null_overlap_fraction"]
            if left_overlap is not None and right_overlap is not None and left_overlap + right_overlap > 0:
                physical_scores[(left_id, right_id)] = (
                    2 * left_overlap * right_overlap / (left_overlap + right_overlap))
    physical_rankings = descending_ranks(physical_scores)
    output = []
    for left_id, right_id in pairs:
        method_scores = {method: scores[method].get((left_id, right_id)) for method in METHODS}
        left_column, right_column = metadata[left_id], metadata[right_id]
        exact = lambda key: (left_column[key] == right_column[key]
                             if left_column[key] is not None and right_column[key] is not None else None)
        shared_graph_roles = sorted({(entry["direction"], entry["role"], entry["relation_type"])
                                     for entry in left_column["relationship_context"]
                                     for other in right_column["relationship_context"]
                                     if entry["direction"] == other["direction"]
                                     and entry["role"] is not None and entry["role"] == other["role"]
                                     and entry["relation_type"] == other["relation_type"]})
        assessment = assessments.get((left_id, right_id))
        evidence_ids = set(left_column["evidence_ids"] + right_column["evidence_ids"])
        for entry in left_column["relationship_context"]:
            for other in right_column["relationship_context"]:
                if (entry["direction"], entry["role"], entry["relation_type"]) in shared_graph_roles and (
                    entry["direction"], entry["role"], entry["relation_type"]
                ) == (other["direction"], other["role"], other["relation_type"]):
                    evidence_ids.update(entry["evidence_ids"])
                    evidence_ids.update(other["evidence_ids"])
        if assessment:
            evidence_ids.update(assessment["evidence_ids"])
        ranking_score = sum(1.0 / (60 + rankings[method][(left_id, right_id)])
                            for method in rankings if (left_id, right_id) in rankings[method])
        if ranking_score == 0:
            continue
        output.append({
            "left_column_id": left_id,
            "right_column_id": right_id,
            "ranking_score": ranking_score,
            "ranking_score_is_probability": False,
            "method_scores": method_scores,
            "metadata_signals": {"datatype_exact": exact("datatype"), "unit_exact": exact("unit"),
                                 "nullable_equal": exact("nullable"), "unique_equal": exact("unique"),
                                 "role_exact": exact("role"), "key_position_equal": exact("key_position")},
            "shared_graph_role_count": len(shared_graph_roles),
            "semantic_assessment": ({"status": assessment["status"], "score": assessment["score"],
                                      "reason_codes": assessment["reason_codes"],
                                      "evidence_ids": assessment["evidence_ids"],
                                      "score_is_probability": False}
                                     if assessment else {"status": "not_configured", "score": None,
                                                         "reason_codes": [], "evidence_ids": [],
                                                         "score_is_probability": False}),
            "physical_sample_check": physical_checks[(left_id, right_id)],
            "evidence_ids": sorted(evidence_ids),
            "status": "review_required",
            "merge_authorized": False,
            "semantic_certified": False,
        })
    output.sort(key=lambda item: (-item["ranking_score"], item["left_column_id"], item["right_column_id"]))
    truncated = len(output) > candidate_limit
    selected = output[:candidate_limit]
    evidence = []
    for eid in sorted({eid for item in selected for eid in item["evidence_ids"]}):
        source = normalized["evidence"][eid]
        pin = next(pin for pin in normalized["pins"] if pin["sha256"] == source["source_pin_sha256"])
        evidence.append({"id": eid, "source_id": pin["source_id"], "scope_id": source["scope_id"],
                         "source_pin_sha256": source["source_pin_sha256"], "basis": source["basis"]})
    response = {
        "status": "partial" if resource_status == "unavailable" else "available",
        "engine": "Valentine 1.1.1",
        "engine_resource_status": resource_status,
        "engine_resource_reason_code": resource_reason,
        "methods": [method for method in METHODS if method_statuses[method] == "available"],
        "method_statuses": method_statuses,
        "release_sha256": release_sha256,
        "left_table_id": left_table["id"],
        "right_table_id": right_table["id"],
        "candidates": selected,
        "total": len(output),
        "truncated": truncated,
        "source_pins": normalized["pins"],
        "evidence": evidence,
        "semantic_reasoning": "approved provider assessments only; absent means not configured",
        "review_required": True,
        "merge_authorized": False,
        "semantic_certified": False,
        "execution_authorized": False,
    }
    if include_benchmark_rankings:
        response["benchmark_rankings"] = _benchmark_rankings(rankings, physical_rankings)
    return response


def _benchmark_rankings(rankings: dict, physical_rankings: dict) -> dict:
    """Return full local ranking channels and leave-one-channel-out ablations."""
    channels = dict(rankings)
    extended = {**channels, "physical_sample_overlap": physical_rankings}
    names = sorted(extended)
    pair_universe = set().union(*(set(ranks) for ranks in extended.values())) if extended else set()

    def fused(source_channels, excluded=()):
        omitted = set(excluded)
        combined = {}
        for pair in pair_universe:
            score = sum(1.0 / (60 + ranks[pair]) for name, ranks in source_channels.items()
                        if name not in omitted and pair in ranks)
            if score:
                combined[pair] = score
        return [list(pair) for pair, _ in sorted(combined.items(), key=lambda item: (-item[1], item[0]))]

    ordered = {
        name: [list(pair) for pair, _ in sorted(ranks.items(), key=lambda item: (item[1], item[0]))]
        for name, ranks in extended.items()
    }
    return {
        "channels": ordered,
        "integrated": fused(channels),
        "integrated_plus_physical": fused(extended),
        "ablation_without": {name: fused(extended, (name,)) for name in names},
        "physical_sample_overlap_is_integrated": False,
    }
