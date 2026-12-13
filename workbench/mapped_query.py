"""Bounded 2–4 table query over one trusted, pinned, read-only SQLite snapshot.

The deployment injects the snapshot and per-principal row/field grants. Requests
carry semantic IDs and exact keys only; they never carry SQL, URLs or file paths.
"""
from collections import defaultdict

from .core import Invalid
from .mapped_join import _join as join_two
from .mapped_snapshot import read_projection, verified_snapshot

MAX_TABLES = 4
MAX_EDGES = 3
MAX_WORK = 100000
MAX_INTERMEDIATE = 1000


def _element_maps(approved, compiled):
    elements = {x["id"]: x for x in approved["model"]["elements"]}
    facts = {x["id"]: x for x in compiled["facts"]}
    evidence = {x["id"]: x for x in compiled["evidence"]}
    return elements, facts, evidence


def _identity_properties(table_id, grant, approved, compiled, elements, facts, evidence):
    reviewed = set(approved["published_fact_ids"])
    if grant.get("native_table") != table_id:
        raise Invalid("Snapshot grant targets a different table")
    table_facts = [f for f in facts.values() if f["predicate"] == "has_physical_column" and f["subject"]["value"] == table_id]
    column_fact = {f["object"]["value"]: f for f in table_facts}
    pk = []
    for fact in facts.values():
        if fact["predicate"] != "declared_pk_position" or fact["id"] not in reviewed:
            continue
        column = fact["subject"]["value"]
        pos = fact["object"]["value"]
        if column in column_fact and type(pos) is int and pos > 0:
            pk.append((pos, column, fact))
    pk.sort(key=lambda x: x[0])
    if not pk or [x[0] for x in pk] != list(range(1, len(pk) + 1)):
        raise Invalid("Complete reviewed primary key required for multi-table query")
    concepts = [e for e in elements.values() if e["kind"] == "concept" and any(
        facts[s]["predicate"] == "physical_table" and facts[s]["subject"]["value"] == table_id
        for s in e["support"] if s in facts)]
    if len(concepts) != 1:
        raise Invalid("Unique reviewed table concept required")
    identity = []
    for _, column, pk_fact in pk:
        cf = column_fact[column]
        if cf["id"] not in reviewed or len(cf["evidence_ids"]) != 1:
            raise Invalid("Reviewed primary-key column evidence required")
        native_name = evidence[cf["evidence_ids"][0]]["observed"].get("name")
        matches = [e for e in elements.values() if e["kind"] == "mapping" and e["spec"]["physical_column"] == column]
        if len(matches) != 1:
            raise Invalid("Unique primary-key property mapping required")
        mapping = matches[0]
        prop = elements.get(mapping["spec"]["property"])
        if not prop or prop["kind"] != "property" or prop["spec"]["domain"] != concepts[0]["id"] or prop["spec"]["value_type"] not in ("string", "integer", "boolean"):
            raise Invalid("Typed primary-key property required")
        if cf["id"] not in mapping["support"]:
            raise Invalid("Mapping lacks physical column support")
        if column not in grant.get("columns", {}) or grant["columns"][column] != native_name:
            raise Invalid("Primary-key field grant does not match native column")
        identity.append(prop["id"])
    return concepts[0]["id"], identity


def _identity(row, properties):
    values = tuple(row[p] for p in properties)
    if any(x is None for x in values):
        raise Invalid("Null primary-key value")
    return tuple((type(x).__name__, x) for x in values)


def validate_plan(tables, joins, select, row_limit=100, limit=100):
    """Validate caller-controlled query shape before invoking a trusted adapter."""
    if type(row_limit) is not int or not 1 <= row_limit <= 100 or type(limit) is not int or not 1 <= limit <= 100:
        raise Invalid("Invalid multi-table query budget")
    if not isinstance(tables, list) or not 2 <= len(tables) <= MAX_TABLES or any(not isinstance(x, str) for x in tables) or len(set(tables)) != len(tables):
        raise Invalid("Two to four distinct tables required")
    if not isinstance(joins, list) or len(joins) != len(tables) - 1 or len(joins) > MAX_EDGES:
        raise Invalid("A connected join tree is required")
    if not isinstance(select, dict) or set(select) != set(tables):
        raise Invalid("Explicit property selection required for every table")
    for property_ids in select.values():
        if not isinstance(property_ids, list) or len(property_ids) > 32 or any(not isinstance(x, str) for x in property_ids) or len(set(property_ids)) != len(property_ids):
            raise Invalid("Invalid selected property list")
    adjacency = {x: set() for x in tables}
    seen_pairs = set()
    for edge in joins:
        if not isinstance(edge, dict) or set(edge) != {"relation", "left_table", "right_table", "left_keys", "right_keys"}:
            raise Invalid("Invalid join edge")
        left, right = edge["left_table"], edge["right_table"]
        left_keys, right_keys = edge["left_keys"], edge["right_keys"]
        if not isinstance(left, str) or not isinstance(right, str) or left not in adjacency or right not in adjacency or left == right:
            raise Invalid("Join edge table is outside query scope")
        if not isinstance(edge["relation"], str) or not isinstance(left_keys, list) or not isinstance(right_keys, list) or not 1 <= len(left_keys) == len(right_keys) <= 8:
            raise Invalid("Invalid reviewed relation or key list")
        if any(not isinstance(x, str) for x in left_keys + right_keys) or len(set(left_keys)) != len(left_keys) or len(set(right_keys)) != len(right_keys):
            raise Invalid("Invalid join key list")
        pair = frozenset((left, right))
        if pair in seen_pairs:
            raise Invalid("Duplicate join edge")
        seen_pairs.add(pair)
        adjacency[left].add(right)
        adjacency[right].add(left)
    reached = set()
    todo = [tables[0]]
    while todo:
        node = todo.pop()
        if node in reached:
            continue
        reached.add(node)
        todo.extend(adjacency[node] - reached)
    if reached != set(tables) or len(seen_pairs) != len(tables) - 1:
        raise Invalid("Join edges must form a connected acyclic tree")


def query_many(approved, compiled, *, snapshot, grants, tables, joins, select, row_limit=100, limit=100):
    """Execute one connected tree of 2–4 authorized tables using reviewed mappings."""
    validate_plan(tables, joins, select, row_limit, limit)
    if approved.get("status") != "reviewed_interpretation" or approved["model"]["source_digest"] != compiled["sha256"]:
        raise Invalid("Current reviewed model required")
    if not isinstance(grants, dict) or set(grants) != set(tables):
        raise Invalid("Per-table trusted grants required")
    if any(not isinstance(grants[t], dict) or grants[t].get("native_table") != t or not isinstance(grants[t].get("columns"), dict)
           for t in tables):
        raise Invalid("Invalid trusted table grant")
    snapshot_shas = {g.get("snapshot_sha256") for g in grants.values()}
    if len(snapshot_shas) != 1 or None in snapshot_shas:
        raise Invalid("All table grants must pin the same snapshot")
    elements, facts, evidence = _element_maps(approved, compiled)
    reviewed = set(approved["published_fact_ids"])
    domains = {}
    identity_props = {}
    for table_id in tables:
        if table_id not in grants:
            raise Invalid("Missing table grant")
        domains[table_id], identity_props[table_id] = _identity_properties(
            table_id, grants[table_id], approved, compiled, elements, facts, evidence)
        for prop_id in select[table_id]:
            prop = elements.get(prop_id)
            if not prop or prop["kind"] != "property" or prop["spec"]["domain"] != domains[table_id]:
                raise Invalid("Selected property is outside its table concept")

    checked_edges = joins

    base = dict(release_sha256=approved["release_sha256"], snapshot_sha256=next(iter(snapshot_shas)),
                tables=tables, identity_certified=False, execution_authorized=False)

    # Read each table once. Besides reducing repeated snapshot opens/copies,
    # this gives every edge the same bounded, pinned table projection.
    projection_properties = {
        table_id: set(identity_props[table_id] + select[table_id]) for table_id in tables
    }
    for edge in checked_edges:
        projection_properties[edge["left_table"]].update(edge["left_keys"])
        projection_properties[edge["right_table"]].update(edge["right_keys"])
    if any(len(properties) > 32 for properties in projection_properties.values()):
        raise Invalid("Mapped query property budget exceeded")

    projections = {}
    # Materialize and fingerprint the same immutable snapshot once for all tables.
    # Each table still receives its own exact column grants and SQLite authorizer.
    with verified_snapshot(snapshot, next(iter(snapshot_shas))) as pinned_snapshot:
        for table_id in tables:
            projection = read_projection(approved, compiled, snapshot=pinned_snapshot, grant=grants[table_id],
                                         properties=sorted(projection_properties[table_id]),
                                         row_limit=row_limit, limit=100)
            if projection["status"] != "observed_snapshot_projection" or projection["truncated"]:
                return dict(base, status="abstain", reason="table_identity_projection_incomplete", rows=[])
            ids = [_identity(row, identity_props[table_id]) for row in projection["rows"]]
            if len(ids) != len(set(ids)):
                return dict(base, status="abstain", reason="primary_key_not_unique", rows=[])
            projections[table_id] = projection

    edge_rows = []
    work = 0
    for edge in checked_edges:
        left, right = edge["left_table"], edge["right_table"]
        # Include identity columns so edge results can be joined on the complete
        # declared primary key of an intermediate table.
        lp = list(dict.fromkeys(identity_props[left] + select[left]))
        rp = list(dict.fromkeys(identity_props[right] + select[right]))
        result = join_two(approved, compiled, snapshot=snapshot, left_grant=grants[left], right_grant=grants[right],
                          relation=edge["relation"], left_keys=edge["left_keys"], right_keys=edge["right_keys"],
                          left_properties=lp, right_properties=rp, row_limit=row_limit, limit=100,
                          projected_rows=(projections[left], projections[right]))
        if result["status"] != "observed_snapshot_join" or result["truncated"]:
            return dict(base, status="abstain", reason=result.get("reason", "edge_join_incomplete"), rows=[])
        pair_rows = [(r["left"], r["right"]) for r in result["rows"]]
        edge_rows.append((left, right, pair_rows, result["relation_id"], result["foreign_key_fact_id"]))
        work += len(pair_rows)
        if work > MAX_WORK:
            return dict(base, status="abstain", reason="query_work_budget_exceeded", rows=[])

    # Start from one edge then extend rows along the validated tree using exact
    # primary-key tuples. The work budget is checked before every expansion.
    left0, right0, pairs0, _, _ = edge_rows[0]
    partial = [{left0: l, right0: r} for l, r in pairs0]
    used = {0}
    if len(partial) > MAX_INTERMEDIATE:
        return dict(base, status="abstain", reason="intermediate_result_budget_exceeded", rows=[])
    while len(used) < len(edge_rows):
        progress = False
        for index, (left, right, pairs, _, _) in enumerate(edge_rows):
            if index in used:
                continue
            if not (any(left in row or right in row for row in partial)):
                continue
            next_rows = []
            for current in partial:
                if left in current and right in current:
                    candidates = [(l, r) for l, r in pairs
                                  if _identity(current[left], identity_props[left]) == _identity(l, identity_props[left])
                                  and _identity(current[right], identity_props[right]) == _identity(r, identity_props[right])]
                elif left in current:
                    key = _identity(current[left], identity_props[left])
                    candidates = [(l, r) for l, r in pairs if _identity(l, identity_props[left]) == key]
                elif right in current:
                    key = _identity(current[right], identity_props[right])
                    candidates = [(l, r) for l, r in pairs if _identity(r, identity_props[right]) == key]
                else:
                    next_rows.append(current)
                    continue
                work += len(pairs)
                if work > MAX_WORK:
                    return dict(base, status="abstain", reason="query_work_budget_exceeded", rows=[])
                for l, r in candidates:
                    expanded = dict(current)
                    expanded.setdefault(left, l)
                    expanded.setdefault(right, r)
                    next_rows.append(expanded)
                    if len(next_rows) > MAX_INTERMEDIATE:
                        return dict(base, status="abstain", reason="intermediate_result_budget_exceeded", rows=[])
            partial = next_rows
            used.add(index)
            progress = True
        if not progress:
            raise Invalid("Join plan could not be ordered as a connected tree")

    used_properties = {table_id: set(identity_props[table_id] + select[table_id]) for table_id in tables}
    for edge in checked_edges:
        used_properties[edge["left_table"]].update(edge["left_keys"])
        used_properties[edge["right_table"]].update(edge["right_keys"])
    mapping_ids = {}
    provenance_evidence = set()
    for table_id in tables:
        table_columns = {f["object"]["value"]: f for f in facts.values()
                         if f["predicate"] == "has_physical_column" and f["subject"]["value"] == table_id}
        chosen = []
        for prop_id in sorted(used_properties[table_id]):
            matches = [e for e in elements.values() if e["kind"] == "mapping" and e["spec"]["property"] == prop_id]
            if len(matches) != 1:
                raise Invalid("Unique reviewed property mapping required")
            mapping = matches[0]
            column_fact = table_columns.get(mapping["spec"]["physical_column"])
            if not column_fact or column_fact["id"] not in reviewed:
                raise Invalid("Reviewed physical column evidence required")
            chosen.append(mapping["id"])
            provenance_evidence.update(column_fact["evidence_ids"])
            provenance_evidence.update(mapping["evidence_ids"])
            for fact in facts.values():
                if fact["subject"]["value"] == mapping["spec"]["physical_column"] and fact["predicate"] in ("declared_type", "declared_unit") and fact["id"] in reviewed:
                    provenance_evidence.update(fact["evidence_ids"])
            for fact in facts.values():
                if fact["predicate"] == "declared_pk_position" and fact["subject"]["value"] == mapping["spec"]["physical_column"] and fact["id"] in reviewed:
                    provenance_evidence.update(fact["evidence_ids"])
        mapping_ids[table_id] = sorted(set(chosen))
    foreign_key_evidence = set()
    for relation_id in [x[3] for x in edge_rows]:
        relation = elements[relation_id]
        for fact_id in relation["support"]:
            fact = facts.get(fact_id)
            if fact and fact["predicate"] == "declared_foreign_key" and fact_id in reviewed:
                foreign_key_evidence.update(fact["evidence_ids"])
    provenance_evidence.update(foreign_key_evidence)
    source_records = {table_id: dict(source_id=table_id, source_sha256=grants[table_id]["source_sha256"])
                      for table_id in tables}
    row_provenance = dict(release_sha256=approved["release_sha256"], snapshot_sha256=next(iter(snapshot_shas)),
                          source_records=source_records, mapping_ids=mapping_ids,
                          evidence_ids=sorted(provenance_evidence),
                          relation_ids=[x[3] for x in edge_rows],
                          foreign_key_fact_ids=[x[4] for x in edge_rows],
                          foreign_key_evidence_ids=sorted(foreign_key_evidence))
    rows = [dict(values={table_id: {prop: current[table_id][prop] for prop in select[table_id]} for table_id in tables},
                 provenance=row_provenance) for current in partial]
    return dict(base, status="observed_snapshot_multi_join", rows=rows[:limit], total=len(rows),
                truncated=len(rows) > limit, table_count=len(tables), join_count=len(edge_rows),
                relation_ids=[x[3] for x in edge_rows], foreign_key_fact_ids=[x[4] for x in edge_rows],
                foreign_key_evidence_ids=sorted(foreign_key_evidence), mapping_ids=mapping_ids,
                evidence_ids=sorted(provenance_evidence), source_records=source_records,
                work_steps=work, semantics="exact typed inner joins; no business identity certification")
