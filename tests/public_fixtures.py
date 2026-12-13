"""Neutral, synthetic fixtures for public runtime contract tests."""
from pathlib import Path
from workbench.core import digest
from workbench.tri_source import read_json

ROOT = Path(__file__).resolve().parent / "fixtures" / "tri_source"
MEMBERS = dict(c="collector", r="reviewer", p="publisher", v="viewer")

def fixture(name="sample_alpha"):
    return tuple(read_json(ROOT / f"{name}_{part}.json") for part in ("export", "grant"))

def schema_match_bundle(release_sha256, table_ids):
    sources = [
        {"source_id": "fixture-schema-left", "scope_id": "fixture-left", "version": "v1", "sha256": "a" * 64},
        {"source_id": "fixture-schema-right", "scope_id": "fixture-right", "version": "v1", "sha256": "b" * 64},
    ]
    evidence = [
        {"id": "schema-left", "source_pin_sha256": "a" * 64, "scope_id": "fixture-left", "locator": "table:sample_a/schema", "basis": "reviewed"},
        {"id": "rows-left", "source_pin_sha256": "a" * 64, "scope_id": "fixture-left", "locator": "table:sample_a/rows:0-2", "basis": "observed"},
        {"id": "schema-right", "source_pin_sha256": "b" * 64, "scope_id": "fixture-right", "locator": "table:sample_b/schema", "basis": "reviewed"},
        {"id": "rows-right", "source_pin_sha256": "b" * 64, "scope_id": "fixture-right", "locator": "table:sample_b/rows:0-2", "basis": "observed"},
    ]

    def column(table, suffix, name, datatype, values, evidence_id, key_position=None):
        return {"id": f"{table}.{suffix}", "name": name, "datatype": datatype,
                "description": f"Synthetic {name} fixture column", "unit": None,
                "nullable": False, "unique": key_position is not None, "key_position": key_position,
                "role": "identifier" if key_position else "display_name", "sample_values": values,
                "relationship_context": ([{"direction": "out", "role": "identifier",
                                           "relation_type": "primary_key", "target_entity": "customer",
                                           "evidence_ids": [evidence_id]}] if key_position else []),
                "evidence_ids": [evidence_id]}

    left, right = table_ids
    return {
        "schema_version": "1.0", "release_sha256": release_sha256,
        "authorization": {"scope_grants": ["fixture-left", "fixture-right"], "source_pins": sources,
                          "allow_schema_text": True, "allow_instance_samples": True,
                          "allow_llm_reasoning": True, "read_only": True},
        "evidence": evidence,
        "tables": [
            {"id": left, "name": "Customer A", "description": "Synthetic customer rows", "entity": "customer", "grain": "one customer per row",
             "columns": [column(left, "id", "customer_id", "integer", [101, 102, 103], "rows-left", 1),
                         column(left, "name", "display_name", "string", ["Fixture Ada", "Fixture Bo", "Fixture Cy"], "rows-left")]},
            {"id": right, "name": "Customer B", "description": "Synthetic customer rows", "entity": "customer", "grain": "one customer per row",
             "columns": [column(right, "id", "id", "integer", [101, 102, 103], "rows-right", 1),
                         column(right, "name", "name", "string", ["Fixture Ada", "Fixture Bo", "Fixture Cy"], "rows-right")]},
        ],
        "semantic_assessments": [{"left_column_id": f"{left}.id", "right_column_id": f"{right}.id",
                                  "score": 0.91, "status": "candidate", "evidence_ids": ["schema-left", "schema-right"],
                                  "reason_codes": ["entity_and_key_role_agree"]}],
    }

def model_fixture(compiled):
    facts = compiled["facts"]
    doc = next(x for x in facts if x["predicate"] == "document_excerpt")
    table = next(x for x in facts if x["predicate"] == "physical_table" and x["object"]["value"] == "measurement")
    col = next(x for x in facts if x["predicate"] == "has_physical_column" and x["object"]["value"].endswith(":column:value"))
    ticket = next(x for x in facts if x["predicate"] == "issue_excerpt")
    fk = next(x for x in facts if x["predicate"] == "declared_foreign_key")
    def item(i, kind, support, spec):
        return dict(id=i, kind=kind, label=i, description="Synthetic reviewed interpretation", support=[x["id"] for x in support], spec=spec)
    return [
        item("measurement", "concept", [table], dict(identity_domain="synthetic-sample-alpha-measurement", grain="one reading")),
        item("configuration", "concept", [fk], dict(identity_domain="synthetic-sample-alpha-configuration", grain="one revision")),
        item("value", "property", [col], dict(domain="measurement", value_type="number", unit="unit_a", required=True)),
        item("hasConfiguration", "relation", [fk], dict(domain="measurement", range="configuration", cardinality="unknown")),
        item("valueMap", "mapping", [col], dict(property="value", physical_column=col["object"]["value"], transform="identity_candidate")),
        item("validation", "work", [doc, ticket], dict(trigger="Validation request", inputs=["measurement", "configuration"], outputs=["value"], completion="Revision checked", exceptions=[])),
        item("checkRevision", "decision", [doc], dict(work="validation", condition="Revision not approved", outcome="Do not validate", exceptions=[], authority="synthetic procedure")),
        item("readRevision", "capability", [doc, ticket], dict(work="validation", inputs=["configuration"], outputs=["value"], permission="read only example", preconditions=[], exceptions=[])),
    ]

def pages(bundle):
    output = []
    for scope in bundle["scopes"]:
        base = {k: scope[k] for k in ("kind", "instance", "scope")}
        previous = None
        for index, record in enumerate(scope["records"]):
            page = dict(base, project=bundle["project"], run_id="fixture-run", index=index,
                        previous_sha256=previous, terminal=index == len(scope["records"]) - 1,
                        coverage=scope["coverage"] if index == len(scope["records"]) - 1 else "unknown",
                        records=[record])
            page["sha256"] = digest(page)
            previous = page["sha256"]
            output.append(page)
    return output

def rehash(item):
    item["sha256"] = digest({k: v for k, v in item.items() if k != "sha256"})
