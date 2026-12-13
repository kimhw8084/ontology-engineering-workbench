"""Read-only, checkpointed source paging and normalization.

Transport implementations are trusted deployment adapters supplied by the host.
This module exposes only a page-fetch contract; it has no generic URL, SQL, shell,
or write operation. Source text and links are always treated as untrusted data.
"""
from datetime import datetime, timezone
import hashlib
import time
import uuid

from .core import Invalid, canonical
from .native_exports import document_store_record, issue_tracker_record
from .tri_source import validate_grant


class SourceDenied(Exception):
    pass


class SourceRevoked(Exception):
    pass


class SourceRateLimited(Exception):
    def __init__(self, retry_after=0):
        self.retry_after = retry_after


class SourceUnavailable(Exception):
    pass


def _capture(raw, locator, retrieved_at=None):
    # Capture metadata is produced by the trusted adapter boundary; similarly
    # named fields inside source content cannot impersonate adapter provenance.
    native = {k: v for k, v in raw.items() if k not in {"capture", "retrieved_at"}}
    raw_hash = hashlib.sha256(canonical(native).encode()).hexdigest()
    return dict(tool="configured_read_only_adapter", retrieved_at=retrieved_at or datetime.now(timezone.utc).isoformat(),
                native_sha256=raw_hash, native_locator=locator)


def _normalize(kind, raw, grant, scope, *, allow_text, retrieved_at=None, changelog_complete=False):
    if not isinstance(raw, dict):
        raise Invalid("Native source record must be an object")
    if {"id", "version", "locator", "title", "payload"} <= raw.keys():
        result = {k: raw[k] for k in ("id", "version", "locator", "title", "payload")}
        if "references" in raw:
            result["references"] = raw["references"]
        locator = raw["locator"]
        result["capture"] = _capture(raw, locator, retrieved_at)
        return result
    locator = raw.get("locator")
    if not isinstance(locator, str) or not locator:
        raise Invalid("Configured adapter must provide the exact native locator")
    if kind == "document_store":
        result = document_store_record(raw, expected_space=scope, locator=locator, allow_text=allow_text)
    elif kind == "issue_tracker":
        result = issue_tracker_record(raw, expected_project=scope, locator=locator, allow_text=allow_text, complete_changelog=changelog_complete)
    elif kind == "catalog":
        payload = raw.get("payload")
        if payload is None:
            payload = {k: raw[k] for k in ("columns", "foreign_keys", "description", "grain", "unit") if k in raw}
        if "columns" not in payload:
            raise Invalid("catalog adapter requires authorized schema metadata")
        result = dict(id=str(raw["id"]), version=str(raw["version"]), locator=locator,
                      title=str(raw.get("title", raw["id"])), payload=payload)
        if "references" in raw:
            result["references"] = raw["references"]
    else:
        raise Invalid("Unsupported source kind")
    if "references" in raw:
        result["references"] = raw["references"]
    result["capture"] = _capture(raw, locator, retrieved_at)
    return result


class SourceIntake:
    """Collects granted scopes and stores resumable per-scope snapshots."""
    def __init__(self, store, grant, transports, *, page_size=100, max_pages=1000, max_retries=3,
                 sleep=time.sleep, clock=lambda: datetime.now(timezone.utc).isoformat()):
        self.store = store
        self.grant = grant
        self.grants = validate_grant(grant)
        self.transports = transports or {}
        if type(page_size) is not int or not 1 <= page_size <= 1000 or type(max_pages) is not int or not 1 <= max_pages <= 10000 or type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise Invalid("Invalid source intake budget")
        self.page_size = page_size
        self.max_pages = max_pages
        self.max_retries = max_retries
        self.sleep = sleep
        self.clock = clock

    @staticmethod
    def _key(grant):
        return (grant["kind"], grant["instance"], grant["scope"])

    def collect_scope(self, kind, instance, scope):
        key = (kind, instance, scope)
        g = self.grants.get(key)
        if g is None:
            raise SourceDenied("Source scope is not granted")
        transport = self.transports.get(key)
        if transport is None:
            cp = self.store.source_checkpoint(self.grant["project"], *key)
            return dict(status="unavailable", reason="approved_transport_not_configured", coverage="unknown",
                        records=self.store.list_source_records(self.grant["project"], *key), pages=0,
                        changed=0, reused=0, checkpoint=cp)
        if not callable(getattr(transport, "fetch_read_only_page", None)):
            raise Invalid("Read-only page transport contract required")
        project = self.grant["project"]
        checkpoint = self.store.source_checkpoint(project, *key)
        scan_id = checkpoint["scan_id"] if checkpoint and not checkpoint["complete"] and not checkpoint["revoked"] else "scan_" + uuid.uuid4().hex
        begun = self.store.begin_source_scan(project, *key, scan_id)
        checkpoint = self.store.source_checkpoint(project, *key)
        cursor = checkpoint["cursor"] if begun["resumed"] else None
        changed = reused = pages = 0
        coverage = "partial"
        current_records = {x["id"]: x for x in self.store.list_source_records(project, *key)}
        current_bytes = sum(len(canonical(x).encode()) for x in current_records.values())
        while pages < self.max_pages:
            attempt = 0
            while True:
                try:
                    page = transport.fetch_read_only_page(kind, instance, scope, cursor, self.page_size)
                    break
                except SourceRateLimited as e:
                    if attempt >= self.max_retries:
                        return dict(status="partial", reason="rate_limit_retry_budget_exhausted", coverage="partial",
                                    records=self.store.list_source_records(project, *key), pages=pages, changed=changed, reused=reused,
                                    checkpoint=self.store.source_checkpoint(project, *key))
                    attempt += 1
                    delay = e.retry_after if isinstance(e.retry_after, (int, float)) and e.retry_after >= 0 else 0
                    self.sleep(min(float(delay), 5.0))
                except (SourceDenied, SourceRevoked):
                    self.store.revoke_source_scan(project, *key, scan_id)
                    return dict(status="denied", reason="source_access_revoked", coverage="unknown", records=[], pages=pages,
                                changed=changed, reused=reused, checkpoint=self.store.source_checkpoint(project, *key))
                except SourceUnavailable:
                    return dict(status="partial", reason="source_unavailable", coverage="partial",
                                records=self.store.list_source_records(project, *key), pages=pages, changed=changed, reused=reused,
                                checkpoint=self.store.source_checkpoint(project, *key))
            if not isinstance(page, dict) or set(page) - {"records", "next_cursor", "scope_complete", "changelog_complete", "retrieved_at"} or not {"records", "next_cursor", "scope_complete"} <= set(page):
                raise Invalid("Invalid source page response")
            records = page["records"]
            if not isinstance(records, list) or len(records) > self.page_size or type(page["scope_complete"]) is not bool:
                raise Invalid("Invalid source page bounds")
            normalized = [_normalize(kind, item, g, scope, allow_text=g["allow_text"], retrieved_at=page.get("retrieved_at"), changelog_complete=page.get("changelog_complete", False)) for item in records]
            projected_bytes = current_bytes
            for record in normalized:
                old = current_records.get(record["id"])
                if old:
                    projected_bytes -= len(canonical(old).encode())
                projected_bytes += len(canonical(record).encode())
            if projected_bytes > self.grant["max_bytes"] or len(current_records | {r["id"]: r for r in normalized}) > self.grant["max_records"]:
                raise Invalid("Source page byte budget exceeded")
            next_cursor = page["next_cursor"]
            if next_cursor is not None and (not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 2000):
                raise Invalid("Invalid source cursor")
            if next_cursor is not None and next_cursor == cursor:
                raise Invalid("Source cursor did not advance")
            page_coverage = "complete" if page["scope_complete"] and next_cursor is None else "partial"
            delta = self.store.commit_source_page(project, *key, scan_id, normalized, next_cursor, page_coverage)
            changed += delta["changed"]
            reused += delta["reused"]
            for record in normalized:
                current_records[record["id"]] = record
            current_bytes = projected_bytes
            pages += 1
            cursor = next_cursor
            if next_cursor is None:
                coverage = page_coverage
                self.store.complete_source_scan(project, *key, scan_id, coverage=coverage)
                break
        else:
            coverage = "partial"
        records = self.store.list_source_records(project, *key)
        if len(records) > self.grant["max_records"]:
            raise Invalid("Source record budget exceeded")
        return dict(status="complete" if coverage == "complete" else "partial", reason=None, coverage=coverage,
                    records=records, pages=pages, changed=changed, reused=reused,
                    checkpoint=self.store.source_checkpoint(project, *key))

    def collect_all(self):
        scopes = []
        reports = []
        for key in sorted(self.grants):
            report = self.collect_scope(*key)
            scopes.append(dict(kind=key[0], instance=key[1], scope=key[2], coverage=report["coverage"], records=report["records"]))
            reports.append(dict(kind=key[0], instance=key[1], scope=key[2], status=report["status"], reason=report["reason"],
                                coverage=report["coverage"], records=len(report["records"]), pages=report["pages"],
                                changed=report["changed"], reused=report["reused"], checkpoint=report["checkpoint"]))
        return dict(bundle=dict(schema_version="1.0", project=self.grant["project"], scopes=scopes), report=reports)


class RecordedPageTransport:
    """Local protocol fixture for authorized, already-normalized pages."""
    def __init__(self, pages, *, rate_limit_once=0, revoked=False):
        self.pages = pages
        self.rate_limit_once = rate_limit_once
        self.revoked = revoked
        self.calls = []

    def fetch_read_only_page(self, kind, instance, scope, cursor, limit):
        if self.revoked:
            raise SourceRevoked()
        self.calls.append((kind, instance, scope, cursor, limit))
        if self.rate_limit_once > 0:
            self.rate_limit_once -= 1
            raise SourceRateLimited(0)
        page_index = int(cursor or 0)
        records = self.pages.get((kind, instance, scope), [])
        chunk = records[page_index:page_index + limit]
        nxt = str(page_index + len(chunk)) if page_index + len(chunk) < len(records) else None
        return dict(records=chunk, next_cursor=nxt, scope_complete=nxt is None,
                    retrieved_at=datetime.now(timezone.utc).isoformat())
