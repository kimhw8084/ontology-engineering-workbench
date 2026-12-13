"""Bounded inspection of trusted, normalized object-centric event snapshots.

This is an adapter boundary and evidence view, not an OCEL parser, process
discovery algorithm, or conformance engine. Source adapters must enforce the
caller's effective read grants before returning a snapshot.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import re

from .core import Invalid, canonical, digest

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_EVENTS = 100_000
MAX_EVENT_BYTES = 64 * 1024
MAX_OBJECT_EDGES = 1_000_000
MAX_SOURCE_PINS = 1_000
MAX_GAPS = 100_000
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _shape(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise Invalid("Invalid normalized event snapshot")


def _text(value, maximum=2048):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise Invalid("Invalid normalized event field")
    return value


def _sha(value):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise Invalid("Invalid normalized event pin")
    return value


def _instant(value, *, nullable=False):
    if value is None and nullable:
        return None
    _text(value, 128)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Invalid("Invalid event timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Invalid("Timezone-aware event timestamp required")
    return parsed


def inspect_snapshot(snapshot, *, project, snapshot_id, offset=0, limit=50):
    """Validate an immutable adapter snapshot and return a bounded event page.

    Input fields are treated as source data. This function never executes them,
    infers causality from list order, or treats event timing as labor time.
    """
    if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 1_000_000 or not 1 <= limit <= 100:
        raise Invalid("Invalid event pagination")
    _shape(snapshot, ("schema_version", "project", "snapshot_id", "source_pins", "events", "gaps", "sha256"))
    if snapshot["schema_version"] != "1.0" or snapshot["project"] != project or snapshot["snapshot_id"] != snapshot_id:
        raise Invalid("Event snapshot pin mismatch")
    if len(canonical(snapshot).encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise Invalid("Event snapshot byte budget exceeded")
    body = {key: value for key, value in snapshot.items() if key != "sha256"}
    pin = _sha(snapshot["sha256"])
    if digest(body) != pin:
        raise Invalid("Event snapshot digest mismatch")

    source_pins = snapshot["source_pins"]
    events = snapshot["events"]
    gaps = snapshot["gaps"]
    if not isinstance(source_pins, list) or not 1 <= len(source_pins) <= MAX_SOURCE_PINS:
        raise Invalid("Invalid event source pins")
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise Invalid("Event count budget exceeded")
    if not isinstance(gaps, list) or len(gaps) > MAX_GAPS:
        raise Invalid("Event gap budget exceeded")

    source_by_pin = {}
    scopes = set()
    for source in source_pins:
        _shape(source, ("source", "scope", "version", "sha256", "coverage"))
        for field in ("source", "scope", "version"):
            _text(source[field])
        source_sha = _sha(source["sha256"])
        if source["coverage"] not in ("complete", "partial", "unknown"):
            raise Invalid("Invalid event source coverage")
        key = (source["source"], source["scope"])
        if key in scopes or source_sha in source_by_pin:
            raise Invalid("Duplicate event source pin")
        scopes.add(key)
        source_by_pin[source_sha] = source

    object_type_counts = Counter()
    activity_counts = Counter()
    event_ids = set()
    timestamp_events = defaultdict(list)
    late_ids = []
    untimed = 0
    edge_count = 0
    for event in events:
        _shape(event, ("namespace", "event_id", "revision", "activity", "event_time", "ingested_at",
                       "objects", "attributes", "object_changes", "evidence"))
        _text(event["namespace"], 512)
        _text(event["event_id"], 512)
        _text(event["revision"], 512)
        _text(event["activity"], 1000)
        event_key = (event["namespace"], event["event_id"])
        if event_key in event_ids:
            raise Invalid("Duplicate event identifier in pinned snapshot")
        event_ids.add(event_key)
        if len(canonical(event).encode("utf-8")) > MAX_EVENT_BYTES:
            raise Invalid("Event byte budget exceeded")

        event_time = _instant(event["event_time"], nullable=True)
        ingested_at = _instant(event["ingested_at"])
        if event_time is None:
            untimed += 1
        else:
            timestamp_events[event_time.astimezone(timezone.utc).isoformat()].append(event_key)
            if event_time < ingested_at:
                late_ids.append(event_key)

        evidence = event["evidence"]
        _shape(evidence, ("source_pin_sha256", "locator", "sha256"))
        evidence_pin = _sha(evidence["source_pin_sha256"])
        if evidence_pin not in source_by_pin:
            raise Invalid("Event evidence is outside the pinned snapshot")
        _text(evidence["locator"], 4096)
        _sha(evidence["sha256"])

        objects = event["objects"]
        if not isinstance(objects, list) or len(objects) > 256:
            raise Invalid("Invalid event object references")
        object_keys = set()
        for obj in objects:
            _shape(obj, ("namespace", "object_id", "object_type"), ("qualifier",))
            key = (_text(obj["namespace"], 512), _text(obj["object_type"], 512), _text(obj["object_id"], 1024))
            if key in object_keys:
                raise Invalid("Duplicate object reference in event")
            object_keys.add(key)
            if "qualifier" in obj:
                _text(obj["qualifier"], 2048)
            object_type_counts[key[1]] += 1
            edge_count += 1
        if edge_count > MAX_OBJECT_EDGES:
            raise Invalid("Event object relationship budget exceeded")

        attributes = event["attributes"]
        if not isinstance(attributes, list) or len(attributes) > 256:
            raise Invalid("Invalid event attributes")
        for attr in attributes:
            _shape(attr, ("name", "value_type", "value", "source_pin_sha256", "locator"))
            _text(attr["name"], 512)
            _text(attr["value_type"], 64)
            attr_pin = _sha(attr["source_pin_sha256"])
            if attr_pin not in source_by_pin:
                raise Invalid("Event attribute is outside the pinned snapshot")
            _text(attr["locator"], 4096)

        changes = event["object_changes"]
        if not isinstance(changes, list) or len(changes) > 256:
            raise Invalid("Invalid object changes")
        for change in changes:
            _shape(change, ("namespace", "object_id", "object_type", "attribute", "operation"), ("before", "after"))
            key = (_text(change["namespace"], 512), _text(change["object_type"], 512), _text(change["object_id"], 1024))
            _text(change["attribute"], 512)
            if change["operation"] not in ("set", "clear", "add", "remove") or key not in object_keys:
                raise Invalid("Object change must reference an event object")

        activity_counts[event["activity"]] += 1

    for gap in gaps:
        _shape(gap, ("scope", "kind", "reason"), ("evidence_locator",))
        _text(gap["scope"])
        _text(gap["kind"], 256)
        _text(gap["reason"], 2000)
        if "evidence_locator" in gap:
            _text(gap["evidence_locator"], 4096)

    ambiguous = [(instant, sorted(ids)) for instant, ids in timestamp_events.items() if len(ids) > 1]
    ambiguous.sort(key=lambda row: row[0])
    page = sorted(events, key=lambda event: (event["namespace"], event["event_id"]))[offset:offset + limit]
    coverage_complete = all(source["coverage"] == "complete" for source in source_pins) and not gaps
    return {
        "status": "available" if coverage_complete else "partial",
        "project": project,
        "snapshot_id": snapshot_id,
        "snapshot_sha256": pin,
        "source_pins": source_pins,
        "coverage_complete": coverage_complete,
        "counts": {
            "events": len(events), "object_event_edges": edge_count,
            "object_event_references_by_type": dict(sorted(object_type_counts.items())),
            "activities": dict(sorted(activity_counts.items())),
            "gaps": len(gaps), "late_arrivals": len(late_ids),
            "untimed_events": untimed, "ambiguous_timestamp_groups": len(ambiguous),
        },
        "late_arrival_event_ids": [{"namespace": namespace, "event_id": event_id}
                                    for namespace, event_id in sorted(late_ids)[:100]],
        "ambiguous_ordering": [
            {"event_time": instant,
             "event_ids": [{"namespace": namespace, "event_id": event_id} for namespace, event_id in ids[:100]],
             "events_at_time": len(ids)}
            for instant, ids in ambiguous[:100]
        ],
        "gaps": gaps[:100],
        "events": page,
        "total": len(events), "offset": offset, "limit": limit,
        "next_offset": offset + len(page) if offset + len(page) < len(events) else None,
        "event_graph_semantics": "event-to-object membership only; no causal edges inferred",
        "conformance": {"status": "not_evaluated", "reason": "qualified_process_engine_unavailable"},
        "replay_required": True,
        "source_content_trusted": False,
        "instructions_executed": False,
        "labor_time_measured": False,
        "policy_compliance_certified": False,
        "execution_authorized": False,
    }
