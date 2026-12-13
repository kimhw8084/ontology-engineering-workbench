"""Integrated headless runtime for V4 research, construction, and module releases.

All public calls use one project identity boundary and one REST transport. Provider
callbacks are injected by trusted deployment composition; requests cannot supply a
URL, command, token, or source grant.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import threading

from .construction import construct, plan, raw
from .core import Conflict, Invalid, canonical, digest
from .model_contract import model_contract, verify_model
from .model_quality import diagnose
from .model_seed import seed
from .mapped_query import query_many, validate_plan
from .module_pack import build as build_module_pack
from .object_work import inspect_snapshot
from .platform_store import PlatformStore
from .research_service import OPS as RESEARCH_OPS, ResearchService
from .source_adapters import SourceIntake
from .studio import Denied
from .tri_source import compile_export, shape


EXTRA_OPS = {
    "module.build": ("collector", ("expected",), ("batch_size",)),
    "module.registry.list": ("member", (), ("offset", "limit")),
    "module.release.read": ("member", (), ()),
    "module.review": ("reviewer", ("module_id", "module_sha256"), ()),
    "module.review_pack": ("reviewer", ("pins",), ()),
    "module.publish": ("publisher", ("expected", "pins"), ("mapping_ids",)),
    "module.withdraw": ("publisher", ("expected", "module_id"), ()),
    "module.restore": ("publisher", ("expected", "target"), ()),
    "module.mapping.propose": ("collector", ("mapping_id", "left_project", "right_project", "left_release_sha256", "right_release_sha256", "body"), ()),
    "module.mapping.review": ("reviewer", ("mapping_id", "approve"), ()),
    "mapping.candidates": ("collector", ("release_sha256", "table_ids"), ("candidate_limit",)),
    "module.query": ("member", (), ("kind", "label_prefix", "offset", "limit")),
    "module.element": ("member", ("module_id", "module_sha256", "element_id"), ()),
    "mapped.query": ("member", ("release_sha256", "tables", "joins", "select"), ("row_limit", "limit")),
    "construction.enqueue": ("collector", ("expected", "request_id"), ("record_ids", "batch_size", "provider_attempts")),
    "construction.jobs": ("member", (), ("offset", "limit")),
    "construction.read": ("member", ("job_id",), ()),
    "construction.evidence": ("member", ("job_id",), ()),
    "construction.cancel": ("collector", ("job_id",), ()),
    "source.collect": ("collector", ("expected",), ()),
    "source.coverage": ("member", (), ()),
    "work.snapshot.capture": ("collector", ("snapshot_id",), ()),
    "work.snapshot.inspect": ("member", ("snapshot_id",), ("offset", "limit")),
}


class IntegratedRuntime:
    """CP08–legacy_format service plus durable construction and transactional module release."""
    def __init__(self, root, projects, transports=None, snapshot_providers=None, event_snapshot_providers=None,
                 instance_graph_providers=None, schema_match_providers=None):
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.research = ResearchService(root / "research", projects, instance_graph_providers)
        self.platform = PlatformStore(root / "platform.sqlite")
        self._source_digest_cache = {}
        self._source_digest_cache_lock = threading.Lock()
        transports = transports or {}
        snapshot_providers = snapshot_providers or {}
        self.snapshot_providers = dict(snapshot_providers)
        self.event_snapshot_providers = dict(event_snapshot_providers or {})
        self.schema_match_providers = dict(schema_match_providers or {})
        self.source_intake = {
            project: SourceIntake(self.platform, config["grant"], transports.get(project, {}))
            for project, config in projects.items()
        }

    def _store(self, project, principal, role="member"):
        state = self.research.stores.get(project)
        if state is None or principal not in state.members:
            raise Denied("Project access denied")
        if role != "member" and state.members[principal] != role:
            raise Denied("Operation access denied")
        return state

    @staticmethod
    def _pagination(payload):
        offset = payload.get("offset", 0)
        limit = payload.get("limit", 50)
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            raise Invalid("Invalid pagination")
        return offset, limit

    def call(self, principal, project, operation, payload):
        if operation in RESEARCH_OPS:
            return self.research.call(principal, project, operation, payload)
        if operation not in EXTRA_OPS:
            raise Invalid("Unknown operation")
        role, required, optional = EXTRA_OPS[operation]
        state = self._store(project, principal, role)
        shape(payload, required, optional)
        p = payload
        if "expected" in p and (type(p["expected"]) is not int or p["expected"] < 0):
            raise Invalid("Invalid revision")
        if operation == "module.build":
            batch_size = p.get("batch_size", 64)
            if type(batch_size) is not int or not 1 <= batch_size <= 100:
                raise Invalid("Invalid module batch size")
            draft = state.draft(principal)
            if draft["revision"] != p["expected"]:
                raise Conflict("Draft changed")
            if draft["compiled"] is None:
                raise Invalid("No compiled source snapshot")
            pack = build_module_pack(draft["compiled"], batch_size=batch_size)
            registered = self.platform.register_pack(project, principal, pack)
            return dict(status="draft_only", **registered,
                        module_pins=[dict(id=m["id"], sha256=m["sha256"]) for m in pack["modules"]],
                        bridges=len(pack["bridges"]), cross_module_support=len(pack["cross_module_support"]),
                        approval_granted=False, semantic_certified=False, execution_authorized=False)
        if operation == "source.collect":
            intake = self.source_intake[project]
            result = intake.collect_all()
            reports = result["report"]
            if reports and all(x["status"] == "unavailable" for x in reports):
                draft = state.draft(principal)
                if draft["revision"] != p["expected"]:
                    raise Conflict("Draft changed")
                return dict(status="unavailable", reason="approved_source_transports_not_configured",
                            revision=draft["revision"], report=reports)
            compiled = compile_export(result["bundle"], state.grant)
            draft = state.draft(principal)
            if draft["revision"] != p["expected"]:
                raise Conflict("Draft changed")
            if draft["compiled"] and draft["compiled"]["sha256"] == compiled["sha256"]:
                return dict(status="unchanged", unchanged=True, revision=draft["revision"], source_digest=compiled["sha256"],
                            report=reports, changed=0, reused=sum(x["reused"] for x in reports))
            ingested = self.research.call(principal, project, "research.ingest",
                                          dict(expected=p["expected"], export=result["bundle"]))
            status = "collected" if reports and all(x["status"] == "complete" for x in reports) else "partial"
            return dict(status=status, **ingested, report=reports,
                        changed=sum(x["changed"] for x in reports), reused=sum(x["reused"] for x in reports),
                        complete=bool(reports) and all(x["coverage"] == "complete" for x in reports))
        if operation == "source.coverage":
            grant = self.source_intake[project].grant
            scopes = self.platform.source_coverage(project, grant["grants"])
            return dict(project=project, scopes=scopes, transport_configured=sum(
                1 for key in self.source_intake[project].grants if key in self.source_intake[project].transports))
        if operation in ("work.snapshot.capture", "work.snapshot.inspect"):
            snapshot_id = p["snapshot_id"]
            if not isinstance(snapshot_id, str) or not snapshot_id or len(snapshot_id) > 512:
                raise Invalid("Invalid event snapshot identifier")
            provider = self.event_snapshot_providers.get(project)
            if not callable(provider):
                if operation == "work.snapshot.capture":
                    return dict(status="unavailable", project=project, snapshot_id=snapshot_id,
                                snapshot_sha256=None, source_pins=[], coverage_complete=False, counts={},
                                snapshot_saved=False, snapshot_reused=False, execution_authorized=False)
                return dict(status="unavailable", reason="authorized_event_snapshot_adapter_not_configured",
                            project=project, snapshot_id=snapshot_id, events=[], total=0,
                            conformance=dict(status="not_evaluated", reason="qualified_process_engine_unavailable"),
                            replay_required=True, execution_authorized=False)
            try:
                snapshot = provider(principal, project, snapshot_id)
            except Denied:
                raise
            except Exception:
                if operation == "work.snapshot.capture":
                    return dict(status="unavailable", project=project, snapshot_id=snapshot_id,
                                snapshot_sha256=None, source_pins=[], coverage_complete=False, counts={},
                                snapshot_saved=False, snapshot_reused=False, execution_authorized=False)
                return dict(status="unavailable", reason="authorized_event_snapshot_unavailable",
                            project=project, snapshot_id=snapshot_id, events=[], total=0,
                            conformance=dict(status="not_evaluated", reason="qualified_process_engine_unavailable"),
                            replay_required=True, execution_authorized=False)
            if operation == "work.snapshot.capture":
                report = inspect_snapshot(snapshot, project=project, snapshot_id=snapshot_id, offset=0, limit=1)
                persisted = self.platform.store_object_event_snapshot(project, snapshot)
                return dict(status="captured" if persisted["saved"] else "reused", project=project,
                            snapshot_id=snapshot_id, snapshot_sha256=report["snapshot_sha256"],
                            source_pins=report["source_pins"], coverage_complete=report["coverage_complete"],
                            counts=report["counts"], snapshot_saved=persisted["saved"],
                            snapshot_reused=persisted["reused"], execution_authorized=False)
            result = inspect_snapshot(snapshot, project=project, snapshot_id=snapshot_id,
                                      offset=p.get("offset", 0), limit=p.get("limit", 50))
            return result
        if operation == "module.registry.list":
            offset, limit = self._pagination(p)
            return self.platform.list_modules(project, offset, limit)
        if operation == "module.release.read":
            return self.platform.read_release(project, current_source_digest=self._current_source_digest(project))
        if operation == "module.review":
            return self.platform.review_module(project, principal, p["module_id"], p["module_sha256"])
        if operation == "module.review_pack":
            return self.platform.review_pack(project, principal, p["pins"])
        if operation == "module.publish":
            return self.platform.publish(project, principal, p["expected"], p["pins"], p.get("mapping_ids", []), current_source_digest=self._current_source_digest(project))
        if operation == "module.withdraw":
            return self.platform.withdraw(project, principal, p["expected"], p["module_id"], current_source_digest=self._current_source_digest(project))
        if operation == "module.restore":
            return self.platform.restore(project, principal, p["expected"], p["target"], current_source_digest=self._current_source_digest(project))
        if operation == "module.mapping.propose":
            for other in (p["left_project"], p["right_project"]):
                self._store(other, principal)
            return self.platform.propose_mapping(project, principal, p["mapping_id"], p["left_project"], p["right_project"], p["left_release_sha256"], p["right_release_sha256"], p["body"])
        if operation == "mapping.candidates":
            table_ids = p["table_ids"]
            if (not isinstance(table_ids, list) or len(table_ids) != 2
                    or any(not isinstance(value, str) or not value or len(value) > 512 for value in table_ids)
                    or table_ids[0] == table_ids[1]):
                raise Invalid("Exactly two distinct authorized table IDs are required")
            candidate_limit = p.get("candidate_limit", 50)
            if type(candidate_limit) is not int or not 1 <= candidate_limit <= 100:
                raise Invalid("Invalid candidate limit")
            release = state.published_model(principal)
            def unavailable(reason, release_sha=None):
                return dict(status="unavailable", reason=reason, release_sha256=release_sha,
                            left_table_id=table_ids[0], right_table_id=table_ids[1], engine=None, methods=[],
                            method_statuses={},
                            candidates=[], total=0, truncated=False, source_pins=[], evidence=[],
                            semantic_reasoning="unavailable", review_required=True, semantic_certified=False,
                            merge_authorized=False, execution_authorized=False)
            if release.get("status") != "reviewed_interpretation":
                return unavailable("no_current_reviewed_release")
            if p["release_sha256"] != release["release_sha256"]:
                raise Conflict("Reviewed release pin changed")
            provider = self.schema_match_providers.get(project)
            if not callable(provider):
                return unavailable("authorized_schema_match_provider_not_configured", release["release_sha256"])
            try:
                bundle = provider(principal, project, release["release_sha256"], table_ids)
            except Denied:
                raise
            except Exception:
                return unavailable("authorized_schema_matching_source_unavailable", release["release_sha256"])
            if not isinstance(bundle, dict) or not isinstance(bundle.get("tables"), list) or [
                table.get("id") if isinstance(table, dict) else None for table in bundle["tables"]
            ] != table_ids:
                raise Invalid("Schema matching provider returned a different table pair")
            try:
                from .valentine_adapter import EngineUnavailable, propose
                return propose(bundle, release["release_sha256"], candidate_limit)
            except EngineUnavailable as error:
                return unavailable(str(error), release["release_sha256"])
        if operation == "module.mapping.review":
            return self.platform.review_mapping(project, principal, p["mapping_id"], p["approve"])
        if operation == "module.query":
            offset, limit = self._pagination(p)
            return self.platform.query_release(project, kind=p.get("kind"), label_prefix=p.get("label_prefix"), offset=offset, limit=limit, current_source_digest=self._current_source_digest(project))
        if operation == "module.element":
            return self.platform.get_release_element(project, p["module_id"], p["module_sha256"], p["element_id"], current_source_digest=self._current_source_digest(project))
        if operation == "mapped.query":
            if not isinstance(p["release_sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", p["release_sha256"]):
                raise Invalid("Invalid reviewed release pin")
            validate_plan(p["tables"], p["joins"], p["select"], p.get("row_limit", 100), p.get("limit", 100))
            approved = state.published_snapshot(principal)
            if approved.get("status") != "reviewed_interpretation":
                return dict(status="unavailable", reason="no_current_reviewed_release", rows=[], identity_certified=False,
                            execution_authorized=False)
            if p["release_sha256"] != approved["release_sha256"]:
                raise Conflict("Reviewed release pin changed")
            provider = self.snapshot_providers.get(project)
            if not callable(provider):
                return dict(status="unavailable", reason="snapshot_adapter_not_configured", rows=[], identity_certified=False,
                            execution_authorized=False)
            try:
                context = provider(principal, project, p["release_sha256"], p["tables"])
            except Denied:
                raise
            except Exception:
                return dict(status="unavailable", reason="snapshot_adapter_unavailable", rows=[], identity_certified=False,
                            execution_authorized=False)
            if not isinstance(context, dict) or set(context) != {"snapshot", "grants"}:
                raise Invalid("Invalid trusted snapshot adapter response")
            result = query_many(approved, approved["compiled"], snapshot=context["snapshot"], grants=context["grants"],
                                tables=p["tables"], joins=p["joins"], select=p["select"],
                                row_limit=p.get("row_limit", 100), limit=p.get("limit", 100))
            return result
        if operation == "construction.enqueue":
            request_id = p["request_id"]
            if not isinstance(request_id, str) or not request_id or len(request_id) > 160:
                raise Invalid("Invalid idempotency key")
            batch_size = p.get("batch_size", 32)
            attempts = p.get("provider_attempts", 3)
            if type(batch_size) is not int or not 1 <= batch_size <= 100 or type(attempts) is not int or not 1 <= attempts <= 3:
                raise Invalid("Invalid construction budget")
            record_ids = p.get("record_ids")
            draft = state.draft(principal)
            if draft["revision"] != p["expected"] or not draft["compiled"]:
                raise Conflict("Draft changed or source snapshot unavailable")
            plan_value = plan(draft["compiled"], record_ids, batch_size)
            task_count = len(plan_value["batches"]) + len(plan_value["cross_batch_edges"])
            if not 1 <= task_count <= 1000:
                raise Invalid("Construction task budget exceeded")
            request = dict(owner=principal, base_revision=draft["revision"], source_digest=draft["compiled"]["sha256"],
                           record_ids=record_ids, batch_size=batch_size, provider_attempts=attempts,
                           plan_sha256=digest(plan_value), task_count=task_count)
            job_id = "job_" + digest([project, request_id])[:24]
            job = self.platform.enqueue(project, job_id, "construction", request_id, request, max_attempts=3)
            return self._job_view(job)
        if operation == "construction.jobs":
            offset, limit = self._pagination(p)
            result = self.platform.list_jobs(project, offset, limit)
            result["items"] = [self._job_view(x) for x in result["items"]]
            return result
        if operation == "construction.read":
            job = self.platform.get_job(project, p["job_id"])
            if not job:
                raise Invalid("Unknown construction job")
            return self._job_view(job)
        if operation == "construction.evidence":
            job = self.platform.get_job(project, p["job_id"])
            if not job:
                raise Invalid("Unknown construction job")
            return dict(job_id=p["job_id"], tasks=self.platform.packet_evidence(project, p["job_id"]),
                        source_digest=job["request"]["source_digest"], complete_semantics=False,
                        approval_granted=False, semantic_certified=False)
        if operation == "construction.cancel":
            return self._job_view(self.platform.cancel_job(project, p["job_id"]))
        raise Invalid("Unknown operation")

    def run_construction_once(self, project, worker, provider, *, lease_seconds=3600):
        """Run one queued job. Provider is a trusted callable installed by deployment code."""
        if not callable(provider):
            raise Invalid("Trusted provider adapter required")
        job = self.platform.claim_job(project, worker, lease_seconds=lease_seconds)
        if not job:
            return None
        try:
            if job["kind"] != "construction":
                raise Invalid("Unsupported durable job kind")
            request = job["request"]
            owner = request["owner"]
            state = self._store(project, owner, "collector")
            draft = state.draft(owner)
            if draft["revision"] == request["base_revision"] + 1:
                saved_model = self.platform.get_candidate(project, job["id"])
                if saved_model and self._was_submitted(state, owner, request["base_revision"] + 1, saved_model["sha256"]):
                    return self.platform.finish_job(project, job["id"], worker, dict(status="draft_candidate_submitted", model_sha256=saved_model["sha256"], revision=request["base_revision"] + 1, approval_granted=False, semantic_certified=False))
            if draft["revision"] != request["base_revision"] or not draft["compiled"] or draft["compiled"]["sha256"] != request["source_digest"]:
                return self.platform.fail_job(project, job["id"], worker, "source_revision_changed", retryable=False)
            compiled = draft["compiled"]
            current_plan = plan(compiled, request["record_ids"], request["batch_size"])
            plan_sha = digest(current_plan)
            if plan_sha != request["plan_sha256"]:
                return self.platform.fail_job(project, job["id"], worker, "construction_plan_changed", retryable=False)
            candidate = self.platform.get_candidate(project, job["id"])
            if candidate:
                model = verify_model(compiled, candidate)
            else:
                tasks = [("batch", ids) for ids in current_plan["batches"]] + [("bridge", ids) for ids in current_plan["cross_batch_edges"]]
                existing = draft["model"]
                items = {a["id"]: raw(a) for a in verify_model(compiled, existing)["elements"]} if existing else {}
                initial = set(items)
                for kind, ids in tasks:
                    for item in seed(compiled, ids):
                        if kind == "batch" or item["kind"] == "relation":
                            value = dict(item, support=sorted(item["support"]))
                            if value["id"] in items and canonical(items[value["id"]]) != canonical(value):
                                raise Invalid("Conflicting deterministic seed")
                            items[value["id"]] = value
                            if len(items) > 5000:
                                raise Invalid("Model element budget exceeded; use modules")
                model = model_contract(compiled, list(items.values())) if items else None
                if model and diagnose(compiled, model)["errors"]:
                    raise Invalid("Contradictory physical mapping before construction")
                for index, (kind, ids) in enumerate(tasks):
                    saved = self.platform.get_packet_result(project, job["id"], index, plan_sha)
                    responses = []
                    if saved:
                        call_provider = lambda request, response=saved["response_text"]: response
                    else:
                        def call_provider(packet):
                            response = provider(packet)
                            if isinstance(response, str):
                                responses.append(response)
                            return response
                    result = construct(compiled, ids, call_provider, existing=model, max_attempts=request["provider_attempts"])
                    if saved and result["packet_sha256"] != saved["packet_sha256"]:
                        return self.platform.fail_job(project, job["id"], worker, "saved_packet_digest_changed", retryable=False)
                    if result["status"] == "abstain":
                        return self.platform.fail_job(project, job["id"], worker, "provider_packet_abstained", retryable=True)
                    if result["model"] is not None:
                        model = result["model"]
                    if not saved:
                        if not responses:
                            return self.platform.fail_job(project, job["id"], worker, "provider_response_missing", retryable=True)
                        self.platform.save_packet_result(project, job["id"], index, plan_sha, result["packet_sha256"], responses[-1],
                                                         dict(kind=kind, record_ids=ids, status=result["status"], attempts=result["attempts"], errors=result["errors"], added_ids=result["added_ids"]))
                    self.platform.checkpoint_job(project, job["id"], worker,
                                                 dict(next_task=index + 1, plan_sha256=plan_sha, last_packet_sha256=result["packet_sha256"]),
                                                 lease_seconds=lease_seconds)
                if model is None:
                    return self.platform.finish_job(project, job["id"], worker, dict(status="no_candidate", source_digest=compiled["sha256"], task_count=len(tasks), approval_granted=False, semantic_certified=False))
                self.platform.save_candidate(project, job["id"], model)
                self.platform.checkpoint_job(project, job["id"], worker,
                                             dict(next_task=len(tasks), plan_sha256=plan_sha, stage="submission_pending", model_sha256=model["sha256"]),
                                             lease_seconds=lease_seconds)
            latest = state.draft(owner)
            if latest["revision"] == request["base_revision"]:
                submitted = state.submit_model(owner, request["base_revision"], [raw(a) for a in model["elements"]])
                revision = submitted["revision"]
            elif self._was_submitted(state, owner, request["base_revision"] + 1, model["sha256"]):
                revision = request["base_revision"] + 1
            else:
                return self.platform.fail_job(project, job["id"], worker, "concurrent_draft_edit", retryable=False)
            return self.platform.finish_job(project, job["id"], worker,
                                            dict(status="draft_candidate_submitted", source_digest=compiled["sha256"],
                                                 model_sha256=model["sha256"], revision=revision,
                                                 task_count=request["task_count"], packet_evidence=len(self.platform.packet_evidence(project, job["id"])),
                                                 approval_granted=False, semantic_certified=False, execution_authorized=False))
        except (Conflict, Invalid, Denied):
            current = self.platform.get_job(project, job["id"])
            if current and current["state"] == "running":
                return self.platform.fail_job(project, job["id"], worker, "construction_state_rejected", retryable=False)
            raise
        except Exception:
            current = self.platform.get_job(project, job["id"])
            if current and current["state"] == "running":
                return self.platform.fail_job(project, job["id"], worker, "construction_worker_failed", retryable=True)
            raise

    @staticmethod
    def _job_view(job):
        return dict(id=job["id"], kind=job["kind"], state=job["state"], cursor=job["cursor"],
                    result=job["result"], error=job["error"], attempt=job["attempt"],
                    max_attempts=job["max_attempts"], created_at=job.get("created_at"),
                    updated_at=job.get("updated_at"), source_digest=job["request"].get("source_digest"),
                    task_count=job["request"].get("task_count"), complete_semantics=False,
                    semantic_certified=False)

    def _current_source_digest(self, project):
        state = self.research.stores.get(project)
        if state is None:
            return None
        with state.read_tx() as db:
            revision, epoch = db.execute("SELECT revision,epoch FROM state_version WHERE id=1").fetchone()
            with self._source_digest_cache_lock:
                cached = self._source_digest_cache.get(project)
                if cached and cached[:2] == (revision, epoch):
                    return cached[2]
                _, body = state._read(db)
                # An empty sentinel makes registry reads fail closed when no
                # current authorized source snapshot exists.
                source_digest = body["draft"].get("sha256") if body.get("draft") else ""
                self._source_digest_cache[project] = (revision, epoch, source_digest)
                return source_digest

    @staticmethod
    def _was_submitted(state, actor, revision, model_sha256):
        with state.tx() as db:
            row = db.execute("SELECT actor,operation,detail FROM audit WHERE revision=?", (revision,)).fetchone()
            return bool(row and row[0] == actor and row[1] == "model" and row[2] == canonical(dict(digest=model_sha256)))

    def run_construction_workers(self, project, provider, *, workers=2, max_jobs=100):
        if type(workers) is not int or not 1 <= workers <= 8 or type(max_jobs) is not int or not 1 <= max_jobs <= 1000:
            raise Invalid("Invalid worker concurrency or job bound")
        def drain(index):
            out = []
            for _ in range(max_jobs):
                result = self.run_construction_once(project, f"worker-{index}", provider)
                if result is None:
                    break
                out.append(dict(id=result["id"], state=result["state"], result=result["result"], error=result["error"]))
            return out
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="oe-worker") as pool:
            groups = list(pool.map(drain, range(workers)))
        return [x for group in groups for x in group]
