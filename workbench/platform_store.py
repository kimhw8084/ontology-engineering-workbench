"""Transactional module releases and durable construction jobs.

The store records artifact integrity and release membership. It does not certify
source meaning, grant source access, or authorize execution.
"""
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path

from .core import Invalid, Conflict, canonical, digest


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha_body(value):
    return digest({k: v for k, v in value.items() if k != "sha256"})


class PlatformStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise Invalid("Unsafe platform store")
        with self._db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS module_artifacts(
                    project TEXT NOT NULL, module_id TEXT NOT NULL, sha256 TEXT NOT NULL,
                    source_digest TEXT NOT NULL, artifact_json TEXT NOT NULL,
                    registered_by TEXT NOT NULL, reviewed_by TEXT, reviewed_at REAL,
                    PRIMARY KEY(project,module_id,sha256));
                CREATE TABLE IF NOT EXISTS module_elements(
                    project TEXT NOT NULL, module_id TEXT NOT NULL, module_sha256 TEXT NOT NULL,
                    element_id TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
                    element_json TEXT NOT NULL,
                    PRIMARY KEY(project,module_id,module_sha256,element_id));
                CREATE INDEX IF NOT EXISTS module_elements_kind ON module_elements(project,kind,label,module_id);
                CREATE INDEX IF NOT EXISTS module_elements_label_nocase ON module_elements(project,kind,label COLLATE NOCASE,module_id,module_sha256,element_id);
                CREATE TABLE IF NOT EXISTS module_dependencies(
                    project TEXT NOT NULL, module_id TEXT NOT NULL, module_sha256 TEXT NOT NULL,
                    dependency_id TEXT NOT NULL,
                    PRIMARY KEY(project,module_id,module_sha256,dependency_id));
                CREATE TABLE IF NOT EXISTS module_pack_members(
                    project TEXT NOT NULL, pack_sha256 TEXT NOT NULL, source_digest TEXT NOT NULL,
                    module_id TEXT NOT NULL, module_sha256 TEXT NOT NULL,
                    PRIMARY KEY(project,pack_sha256,module_id,module_sha256));
                CREATE TABLE IF NOT EXISTS module_packs(
                    project TEXT NOT NULL, pack_sha256 TEXT NOT NULL, source_digest TEXT NOT NULL,
                    pack_json TEXT NOT NULL, registered_by TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(project,pack_sha256));
                CREATE TABLE IF NOT EXISTS module_pack_bridges(
                    project TEXT NOT NULL, pack_sha256 TEXT NOT NULL, bridge_index INTEGER NOT NULL,
                    left_module TEXT NOT NULL, left_module_sha256 TEXT NOT NULL,
                    right_module TEXT NOT NULL, right_module_sha256 TEXT NOT NULL,
                    bridge_json TEXT NOT NULL,
                    PRIMARY KEY(project,pack_sha256,bridge_index));
                CREATE TABLE IF NOT EXISTS module_heads(
                    project TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                    release_sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS module_releases(
                    project TEXT NOT NULL, revision INTEGER NOT NULL, release_sha256 TEXT NOT NULL,
                    body_json TEXT NOT NULL, created_at REAL NOT NULL, actor TEXT NOT NULL,
                    action TEXT NOT NULL, PRIMARY KEY(project,revision));
                CREATE TABLE IF NOT EXISTS module_release_members(
                    project TEXT NOT NULL, revision INTEGER NOT NULL, release_sha256 TEXT NOT NULL,
                    module_id TEXT NOT NULL, module_sha256 TEXT NOT NULL,
                    PRIMARY KEY(project,revision,module_id,module_sha256));
                CREATE INDEX IF NOT EXISTS module_release_members_pin
                    ON module_release_members(project,revision,module_id,module_sha256,release_sha256);
                CREATE TABLE IF NOT EXISTS federation_mappings(
                    project TEXT NOT NULL, mapping_id TEXT NOT NULL, left_project TEXT NOT NULL,
                    right_project TEXT NOT NULL, left_release_sha256 TEXT NOT NULL,
                    right_release_sha256 TEXT NOT NULL, body_json TEXT NOT NULL,
                    proposed_by TEXT NOT NULL, reviewed_by TEXT, status TEXT NOT NULL,
                    PRIMARY KEY(project,mapping_id));
                CREATE TABLE IF NOT EXISTS jobs(
                    project TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
                    request_id TEXT NOT NULL, request_json TEXT NOT NULL,
                    state TEXT NOT NULL, cursor_json TEXT NOT NULL, result_json TEXT,
                    error TEXT, attempt INTEGER NOT NULL, max_attempts INTEGER NOT NULL,
                    lease_owner TEXT, lease_until REAL, created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(project,id), UNIQUE(project,request_id));
                CREATE TABLE IF NOT EXISTS construction_packet_results(
                    project TEXT NOT NULL, job_id TEXT NOT NULL, task_index INTEGER NOT NULL,
                    plan_sha256 TEXT NOT NULL, packet_sha256 TEXT NOT NULL, response_text TEXT NOT NULL,
                    result_json TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(project,job_id,task_index));
                CREATE TABLE IF NOT EXISTS construction_candidates(
                    project TEXT NOT NULL, job_id TEXT NOT NULL, model_sha256 TEXT NOT NULL,
                    model_json TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(project,job_id));
                CREATE TABLE IF NOT EXISTS source_checkpoints(
                    project TEXT NOT NULL, kind TEXT NOT NULL, instance TEXT NOT NULL, scope TEXT NOT NULL,
                    scan_id TEXT NOT NULL, cursor_json TEXT, coverage TEXT NOT NULL, complete INTEGER NOT NULL,
                    revoked INTEGER NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(project,kind,instance,scope));
                CREATE TABLE IF NOT EXISTS source_records(
                    project TEXT NOT NULL, kind TEXT NOT NULL, instance TEXT NOT NULL, scope TEXT NOT NULL,
                    native_id TEXT NOT NULL, version TEXT NOT NULL, record_sha256 TEXT NOT NULL,
                    record_json TEXT NOT NULL, active INTEGER NOT NULL, last_seen_scan TEXT NOT NULL,
                    PRIMARY KEY(project,kind,instance,scope,native_id));
                CREATE TABLE IF NOT EXISTS object_event_snapshots(
                    project TEXT NOT NULL, snapshot_id TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL, captured_at REAL NOT NULL,
                    PRIMARY KEY(project,snapshot_id));
                CREATE INDEX IF NOT EXISTS object_event_snapshots_pin
                    ON object_event_snapshots(project,snapshot_sha256,snapshot_id);
                CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(project,state,lease_until,created_at);
            """)
            # Rebuild this derived query membership table when opening legacy
            # stores. Normal release reads verify the rows against the body.
            for row in db.execute("SELECT project,revision,release_sha256,body_json FROM module_releases"):
                try:
                    body = json.loads(row["body_json"])
                    modules = body["modules"]
                    if (body.get("project") != row["project"] or body.get("revision") != row["revision"] or
                            body.get("sha256") != row["release_sha256"] or body.get("sha256") != _sha_body(body) or
                            not isinstance(modules, list) or any(not isinstance(pin, dict) or set(pin) != {"id", "sha256", "source_digest"} for pin in modules)):
                        continue
                    db.executemany("INSERT OR IGNORE INTO module_release_members VALUES(?,?,?,?,?)",
                                   [(row["project"], row["revision"], row["release_sha256"], pin["id"], pin["sha256"]) for pin in modules])
                except (KeyError, TypeError, ValueError):
                    continue
        # Hold one observer connection so PRAGMA data_version is comparable
        # across calls. Any committed platform-store write invalidates verified
        # active-release views used by the read-only query fast path.
        self._query_cache_lock = threading.RLock()
        self._query_cache_db = sqlite3.connect(self.path, timeout=10, isolation_level=None, check_same_thread=False)
        self._query_cache_version = self._query_cache_db.execute("PRAGMA data_version").fetchone()[0]
        self._query_release_cache = {}
        self._query_result_cache = OrderedDict()
        self._query_inflight = {}

    def __del__(self):
        try:
            self._query_cache_db.close()
        except (AttributeError, sqlite3.Error):
            pass

    def _connection(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @contextmanager
    def _db(self):
        db = self._connection()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def register_pack(self, project, actor, pack):
        if not isinstance(project, str) or not project or not isinstance(actor, str) or not actor:
            raise Invalid("Project and actor required")
        if not isinstance(pack, dict) or pack.get("schema_version") != "1.0" or pack.get("sha256") != _sha_body(pack):
            raise Invalid("Invalid module pack digest")
        modules = pack.get("modules")
        if not isinstance(modules, list) or not modules:
            raise Invalid("Non-empty module pack required")
        module_ids = {m.get("id") for m in modules if isinstance(m, dict)}
        if len(module_ids) != len(modules) or None in module_ids:
            raise Invalid("Duplicate or invalid module identifiers")
        for module in modules:
            if not isinstance(module, dict) or module.get("sha256") != _sha_body(module):
                raise Invalid("Invalid module artifact digest")
            if module.get("status") != "draft_only":
                raise Invalid("Untrusted module status")
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO module_packs VALUES(?,?,?,?,?,?)",
                       (project, pack["sha256"], pack["source_digest"], _json(pack), actor, now))
            stored_pack = db.execute("SELECT source_digest,pack_json FROM module_packs WHERE project=? AND pack_sha256=?",
                                     (project, pack["sha256"])).fetchone()
            if not stored_pack or stored_pack["source_digest"] != pack["source_digest"] or canonical(json.loads(stored_pack["pack_json"])) != canonical(pack):
                raise Conflict("Module pack pin collision")
            for module in modules:
                db.execute("""INSERT OR IGNORE INTO module_artifacts
                    (project,module_id,sha256,source_digest,artifact_json,registered_by)
                    VALUES(?,?,?,?,?,?)""", (project, module["id"], module["sha256"], pack["source_digest"], _json(module), actor))
                row = db.execute("SELECT artifact_json,source_digest FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, module["id"], module["sha256"])).fetchone()
                if not row or row["source_digest"] != pack["source_digest"] or canonical(json.loads(row["artifact_json"])) != canonical(module):
                    raise Conflict("Module pin collision")
                model = module.get("model")
                for element in model.get("elements", []) if isinstance(model, dict) else []:
                    db.execute("INSERT OR IGNORE INTO module_elements VALUES(?,?,?,?,?,?,?)", (project, module["id"], module["sha256"], element["id"], element["kind"], element["label"], _json(element)))
            dependencies = set()
            for edge in pack.get("bridges", []):
                left, right = edge.get("left_module"), edge.get("right_module")
                if not left or not right or left not in module_ids or right not in module_ids:
                    raise Invalid("Bridge references an absent module")
                if left != right:
                    dependencies.update(((left, right), (right, left)))
            for item in pack.get("cross_module_support", []):
                refs = item.get("module_ids", [])
                if not isinstance(refs, list) or not set(refs) <= module_ids:
                    raise Invalid("Cross-module support references an absent module")
                for module_id in refs:
                    dependencies.update((module_id, other) for other in refs if other != module_id)
            for module in modules:
                for edge in module.get("bridges", []):
                    other = edge.get("right_module")
                    if other and other != module["id"]:
                        dependencies.add((module["id"], other))
            pin_sha = {m["id"]: m["sha256"] for m in modules}
            for module in modules:
                db.execute("INSERT OR IGNORE INTO module_pack_members VALUES(?,?,?,?,?)",
                           (project, pack["sha256"], pack["source_digest"], module["id"], module["sha256"]))
            for index, bridge in enumerate(pack.get("bridges", [])):
                left, right = bridge.get("left_module"), bridge.get("right_module")
                if not left or not right or left not in pin_sha or right not in pin_sha or left == right:
                    raise Invalid("Invalid cross-module bridge")
                db.execute("INSERT OR IGNORE INTO module_pack_bridges VALUES(?,?,?,?,?,?,?,?)",
                           (project, pack["sha256"], index, left, pin_sha[left], right, pin_sha[right], _json(bridge)))
            for module_id, dependency_id in dependencies:
                if dependency_id not in module_ids:
                    raise Invalid("Module dependency references an absent module")
                db.execute("INSERT OR IGNORE INTO module_dependencies VALUES(?,?,?,?)", (project, module_id, pin_sha[module_id], dependency_id))
            return dict(pack_sha256=pack["sha256"], source_digest=pack["source_digest"], modules=len(modules), registered=True)

    def store_object_event_snapshot(self, project, snapshot):
        """Persist an already-authorized, validated immutable normalized snapshot.

        This stores evidence for restart and backup. It does not expose a cache
        fallback after a source adapter denies or loses the caller's grant.
        """
        if (not isinstance(project, str) or not project or not isinstance(snapshot, dict) or
                snapshot.get("project") != project or not isinstance(snapshot.get("snapshot_id"), str) or
                not snapshot["snapshot_id"] or snapshot.get("sha256") != _sha_body(snapshot)):
            raise Invalid("Invalid object event snapshot")
        encoded = _json(snapshot)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT snapshot_sha256,snapshot_json FROM object_event_snapshots "
                             "WHERE project=? AND snapshot_id=?", (project, snapshot["snapshot_id"])).fetchone()
            if row:
                if row["snapshot_sha256"] != snapshot["sha256"] or row["snapshot_json"] != encoded:
                    raise Conflict("Object event snapshot ID is immutable")
                return dict(saved=False, reused=True, snapshot_id=snapshot["snapshot_id"],
                            snapshot_sha256=snapshot["sha256"])
            db.execute("INSERT INTO object_event_snapshots VALUES(?,?,?,?,?)",
                       (project, snapshot["snapshot_id"], snapshot["sha256"], encoded, time.time()))
        return dict(saved=True, reused=False, snapshot_id=snapshot["snapshot_id"],
                    snapshot_sha256=snapshot["sha256"])

    def read_object_event_snapshot(self, project, snapshot_id):
        """Read an immutable normalized snapshot for trusted recovery/audit code."""
        with self._db() as db:
            row = db.execute("SELECT snapshot_sha256,snapshot_json FROM object_event_snapshots "
                             "WHERE project=? AND snapshot_id=?", (project, snapshot_id)).fetchone()
        if row is None:
            return None
        try:
            snapshot = json.loads(row["snapshot_json"])
        except (TypeError, ValueError) as exc:
            raise Invalid("Stored object event snapshot is corrupt") from exc
        if (not isinstance(snapshot, dict) or snapshot.get("project") != project or
                snapshot.get("snapshot_id") != snapshot_id or snapshot.get("sha256") != row["snapshot_sha256"] or
                snapshot.get("sha256") != _sha_body(snapshot)):
            raise Invalid("Stored object event snapshot integrity failed")
        return snapshot

    def review_module(self, project, actor, module_id, module_sha256):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT registered_by FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, module_id, module_sha256)).fetchone()
            if not row:
                raise Invalid("Unknown exact module pin")
            if row["registered_by"] == actor:
                raise Invalid("Independent module review required")
            db.execute("UPDATE module_artifacts SET reviewed_by=?, reviewed_at=? WHERE project=? AND module_id=? AND sha256=?", (actor, time.time(), project, module_id, module_sha256))
            return dict(module_id=module_id, module_sha256=module_sha256, reviewed_by=actor, integrity_reviewed=True, semantic_certified=False)

    def review_pack(self, project, actor, pins):
        if not isinstance(pins, list) or not pins or len(pins) > 10000:
            raise Invalid("Bounded exact module pins required")
        keys = [(x.get("id"), x.get("sha256")) for x in pins if isinstance(x, dict) and set(x) == {"id", "sha256"}]
        if len(keys) != len(pins) or len(set(keys)) != len(keys):
            raise Invalid("Invalid module review pins")
        reviewed = []
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for module_id, sha in sorted(keys):
                row = db.execute("SELECT registered_by FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, module_id, sha)).fetchone()
                if not row or row["registered_by"] == actor:
                    raise Invalid("Independent review of every exact module pin required")
                reviewed.append((actor, time.time(), project, module_id, sha))
            db.executemany("UPDATE module_artifacts SET reviewed_by=?,reviewed_at=? WHERE project=? AND module_id=? AND sha256=?", reviewed)
        return dict(reviewed=len(reviewed), module_pins=[dict(id=i, sha256=s) for i, s in sorted(keys)],
                    integrity_reviewed=True, semantic_certified=False)

    def propose_mapping(self, project, actor, mapping_id, left_project, right_project, left_release_sha256, right_release_sha256, body):
        if not all(isinstance(x, str) and x for x in (project, actor, mapping_id, left_project, right_project, left_release_sha256, right_release_sha256)) or left_project == right_project:
            raise Invalid("Invalid federation mapping scope")
        if not isinstance(body, dict) or not body or len(_json(body).encode()) > 65536:
            raise Invalid("Invalid federation mapping")
        mapping = dict(id=mapping_id, left_project=left_project, right_project=right_project,
                       left_release_sha256=left_release_sha256, right_release_sha256=right_release_sha256,
                       body=body, proposed_by=actor, status="draft", semantic_equivalence_certified=False)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for target, sha in ((left_project, left_release_sha256), (right_project, right_release_sha256)):
                found = db.execute("SELECT 1 FROM module_releases WHERE project=? AND release_sha256=?", (target, sha)).fetchone()
                head = db.execute("SELECT release_sha256 FROM module_heads WHERE project=?", (target,)).fetchone()
                if not found or not head or head["release_sha256"] != sha:
                    raise Invalid("Federation mapping must pin current releases")
            db.execute("""INSERT INTO federation_mappings
                (project,mapping_id,left_project,right_project,left_release_sha256,right_release_sha256,body_json,proposed_by,status)
                VALUES(?,?,?,?,?,?,?,?, 'draft')""", (project, mapping_id, left_project, right_project, left_release_sha256, right_release_sha256, _json(body), actor))
        return mapping

    def review_mapping(self, project, actor, mapping_id, approve):
        if type(approve) is not bool:
            raise Invalid("Explicit mapping decision required")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT proposed_by,status FROM federation_mappings WHERE project=? AND mapping_id=?", (project, mapping_id)).fetchone()
            if not row or row["status"] != "draft":
                raise Invalid("Unknown or already decided mapping")
            if row["proposed_by"] == actor:
                raise Invalid("Independent federation review required")
            pins = db.execute("SELECT left_project,right_project,left_release_sha256,right_release_sha256 FROM federation_mappings WHERE project=? AND mapping_id=?", (project, mapping_id)).fetchone()
            for target, sha in ((pins["left_project"], pins["left_release_sha256"]), (pins["right_project"], pins["right_release_sha256"])):
                head = db.execute("SELECT release_sha256 FROM module_heads WHERE project=?", (target,)).fetchone()
                if not head or head["release_sha256"] != sha:
                    raise Invalid("Federation mapping release pin is stale")
            status = "approved" if approve else "rejected"
            db.execute("UPDATE federation_mappings SET reviewed_by=?,status=? WHERE project=? AND mapping_id=?", (actor, status, project, mapping_id))
            return dict(mapping_id=mapping_id, status=status, reviewed_by=actor, semantic_equivalence_certified=False)

    def _pinned_artifacts(self, db, project, pins, *, allow_empty=False, current_source_digest=None):
        if not isinstance(pins, list) or (not pins and not allow_empty) or len(pins) > 10000:
            raise Invalid("Module release must pin a bounded set")
        keys = [(x.get("id"), x.get("sha256")) for x in pins if isinstance(x, dict) and set(x) == {"id", "sha256"}]
        if len(keys) != len(pins) or len(set(keys)) != len(keys) or any(not all(isinstance(v, str) and v for v in x) for x in keys):
            raise Invalid("Invalid exact module pins")
        chosen = set(keys)
        artifacts = []
        for module_id, sha in sorted(keys):
            row = db.execute("SELECT * FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, module_id, sha)).fetchone()
            if not row or not row["reviewed_by"] or row["reviewed_by"] == row["registered_by"]:
                raise Invalid("Reviewed exact module pin required")
            if current_source_digest is not None and row["source_digest"] != current_source_digest:
                raise Invalid("Module source snapshot is stale")
            body = json.loads(row["artifact_json"])
            if body.get("sha256") != _sha_body(body):
                raise Invalid("Stored module artifact digest failed")
            artifacts.append((row, body))
        selected_ids = {module_id for module_id, _ in keys}
        for row, _ in artifacts:
            deps = {d[0] for d in db.execute("SELECT dependency_id FROM module_dependencies WHERE project=? AND module_id=? AND module_sha256=?", (project, row["module_id"], row["sha256"]))}
            if not deps <= selected_ids:
                raise Invalid("Release dependency closure is incomplete")
        return artifacts

    @staticmethod
    def _bridges_for_pins(db, project, pins):
        selected = {(x["id"], x["sha256"]) for x in pins}
        if not selected:
            return None, []
        candidates = db.execute("""SELECT pack_sha256,COUNT(DISTINCT module_id) AS n
            FROM module_pack_members WHERE project=? AND (module_id,module_sha256) IN (%s)
            GROUP BY pack_sha256 HAVING n=? ORDER BY pack_sha256""" % ",".join("(?,?)" for _ in selected),
            [project, *[v for item in sorted(selected) for v in item], len(selected)]).fetchall()
        # A release records bridges only when all pins share a registered pack.
        # Multiple matching packs are allowed only if their bridge payload is identical.
        pack_values = []
        pin_map = {module_id: sha for module_id, sha in selected}
        for candidate in candidates:
            rows = db.execute("SELECT left_module,left_module_sha256,right_module,right_module_sha256,bridge_json FROM module_pack_bridges WHERE project=? AND pack_sha256=? ORDER BY bridge_index", (project, candidate["pack_sha256"])).fetchall()
            bridges = []
            for row in rows:
                if ((row["left_module"], row["left_module_sha256"]) in selected and
                    (row["right_module"], row["right_module_sha256"]) in selected):
                    bridge = json.loads(row["bridge_json"])
                    bridge["left_module_sha256"] = row["left_module_sha256"]
                    bridge["right_module_sha256"] = row["right_module_sha256"]
                    bridges.append(bridge)
            pack_values.append((candidate["pack_sha256"], bridges))
        if not pack_values:
            return None, []
        first = pack_values[0][1]
        if any(_json(x[1]) != _json(first) for x in pack_values[1:]):
            raise Invalid("Ambiguous cross-module bridge pack")
        return pack_values[0][0], first

    def publish(self, project, actor, expected, pins, mapping_ids=(), *, crash_at=None, _action="publish", current_source_digest=None):
        if type(expected) is not int or expected < 0 or crash_at not in (None, "before_commit", "after_commit"):
            raise Invalid("Invalid module release request")
        if _action not in ("publish", "withdraw"):
            raise Invalid("Invalid module release action")
        now = time.time()
        db = self._connection()
        committed = False
        try:
            db.execute("BEGIN IMMEDIATE")
            head = db.execute("SELECT revision FROM module_heads WHERE project=?", (project,)).fetchone()
            current = head["revision"] if head else 0
            if current != expected:
                raise Conflict("Module release revision changed")
            artifacts = self._pinned_artifacts(db, project, pins, allow_empty=_action == "withdraw", current_source_digest=current_source_digest)
            pack_sha256, bridges = self._bridges_for_pins(db, project, [dict(id=r["module_id"], sha256=r["sha256"]) for r, _ in artifacts])
            mappings = []
            if not isinstance(mapping_ids, (list, tuple)) or len(set(mapping_ids)) != len(mapping_ids):
                raise Invalid("Invalid federation mapping pins")
            for mapping_id in sorted(mapping_ids):
                row = db.execute("""SELECT status,reviewed_by,body_json,left_project,right_project,
                    left_release_sha256,right_release_sha256 FROM federation_mappings
                    WHERE project=? AND mapping_id=?""", (project, mapping_id)).fetchone()
                if not row or row["status"] != "approved" or not row["reviewed_by"] or row["reviewed_by"] == actor:
                    raise Invalid("Reviewed federation mapping required")
                if project not in (row["left_project"], row["right_project"]):
                    raise Invalid("Federation mapping is outside this release scope")
                for target, sha in ((row["left_project"], row["left_release_sha256"]), (row["right_project"], row["right_release_sha256"])):
                    head = db.execute("SELECT release_sha256 FROM module_heads WHERE project=?", (target,)).fetchone()
                    if not head or head["release_sha256"] != sha:
                        raise Invalid("Federation mapping release pin is stale")
                mappings.append(dict(id=mapping_id, body=json.loads(row["body_json"])))
            body = dict(project=project, revision=current + 1, action=_action,
                        modules=[dict(id=r["module_id"], sha256=r["sha256"], source_digest=r["source_digest"]) for r, _ in artifacts],
                        pack_sha256=pack_sha256, bridges=bridges,
                        mappings=mappings, semantic_certified=False, created_by=actor)
            body["sha256"] = _sha_body(body)
            db.execute("INSERT INTO module_releases VALUES(?,?,?,?,?,?,?)", (project, current + 1, body["sha256"], _json(body), now, actor, _action))
            db.executemany("INSERT INTO module_release_members VALUES(?,?,?,?,?)",
                           [(project, current + 1, body["sha256"], pin["id"], pin["sha256"]) for pin in body["modules"]])
            db.execute("""INSERT INTO module_heads(project,revision,release_sha256) VALUES(?,?,?)
                ON CONFLICT(project) DO UPDATE SET revision=excluded.revision,release_sha256=excluded.release_sha256""", (project, current + 1, body["sha256"]))
            if crash_at == "before_commit":
                raise RuntimeError("Injected crash before module release commit")
            db.execute("COMMIT")
            committed = True
            if crash_at == "after_commit":
                raise RuntimeError("Injected crash after module release commit")
            return body
        except Exception:
            if not committed:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            db.close()

    def read_release(self, project, *, current_source_digest=None):
        with self._db() as db:
            head = db.execute("SELECT revision,release_sha256 FROM module_heads WHERE project=?", (project,)).fetchone()
            if not head:
                return dict(status="unavailable", project=project, revision=0, release=None)
            row = db.execute("SELECT body_json FROM module_releases WHERE project=? AND revision=? AND release_sha256=?", (project, head["revision"], head["release_sha256"])).fetchone()
            if not row:
                return dict(status="unavailable", project=project, revision=head["revision"], reason="release_head_missing", release=None)
            body = json.loads(row["body_json"])
            if body.get("sha256") != _sha_body(body):
                return dict(status="unavailable", project=project, revision=head["revision"], reason="release_digest_invalid", release=None)
            modules = body.get("modules")
            if (not isinstance(modules, list) or any(not isinstance(pin, dict) or
                    set(pin) != {"id", "sha256", "source_digest"} or
                    any(not isinstance(pin[key], str) or not pin[key] for key in ("id", "sha256", "source_digest"))
                    for pin in modules)):
                return dict(status="unavailable", project=project, revision=head["revision"], reason="release_module_pins_invalid", release=None)
            members = db.execute("SELECT module_id,module_sha256 FROM module_release_members WHERE project=? AND revision=? AND release_sha256=? ORDER BY module_id,module_sha256",
                                 (project, head["revision"], head["release_sha256"])).fetchall()
            expected_members = sorted((pin["id"], pin["sha256"]) for pin in modules)
            if [(member["module_id"], member["module_sha256"]) for member in members] != expected_members:
                return dict(status="unavailable", project=project, revision=head["revision"], reason="release_membership_invalid", release=None)
            for pin in body["modules"]:
                artifact = db.execute("SELECT artifact_json FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, pin["id"], pin["sha256"])).fetchone()
                if not artifact:
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="module_pin_missing", release=None)
                module = json.loads(artifact["artifact_json"])
                if module.get("sha256") != pin["sha256"] or module.get("sha256") != _sha_body(module):
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="module_pin_invalid", release=None)
                if current_source_digest is not None and pin.get("source_digest") != current_source_digest:
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="stale_module_source", release=None)
            selected = {(pin["id"], pin["sha256"]) for pin in body["modules"]}
            bridge_ids = set()
            for bridge in body.get("bridges", []):
                left = (bridge.get("left_module"), bridge.get("left_module_sha256"))
                right = (bridge.get("right_module"), bridge.get("right_module_sha256"))
                fact_id = bridge.get("fact_id")
                if left not in selected or right not in selected or not isinstance(fact_id, str) or fact_id in bridge_ids:
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="invalid_cross_module_bridge", release=None)
                bridge_ids.add(fact_id)
            for mapping in body.get("mappings", []):
                row = db.execute("SELECT status,reviewed_by,left_project,right_project,left_release_sha256,right_release_sha256 FROM federation_mappings WHERE project=? AND mapping_id=?", (project, mapping.get("id"))).fetchone()
                if not row or row["status"] != "approved" or not row["reviewed_by"]:
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="federation_mapping_unavailable", release=None)
                if project not in (row["left_project"], row["right_project"]):
                    return dict(status="unavailable", project=project, revision=head["revision"], reason="federation_mapping_out_of_scope", release=None)
                for target, sha in ((row["left_project"], row["left_release_sha256"]), (row["right_project"], row["right_release_sha256"])):
                    other_head = db.execute("SELECT release_sha256 FROM module_heads WHERE project=?", (target,)).fetchone()
                    if not other_head or other_head["release_sha256"] != sha:
                        return dict(status="unavailable", project=project, revision=head["revision"], reason="stale_federation_mapping", release=None)
            try:
                self._pinned_artifacts(db, project, [{"id": m["id"], "sha256": m["sha256"]} for m in body["modules"]], allow_empty=not body["modules"], current_source_digest=current_source_digest)
            except (Invalid, Conflict):
                return dict(status="unavailable", project=project, revision=head["revision"], reason="module_dependency_invalid", release=None)
            return dict(status="available", project=project, revision=head["revision"], release=body)

    def _write_release(self, project, actor, expected, target, action, *, current_source_digest=None):
        db = self._connection()
        try:
            db.execute("BEGIN IMMEDIATE")
            head = db.execute("SELECT revision FROM module_heads WHERE project=?", (project,)).fetchone()
            current = head["revision"] if head else 0
            if current != expected:
                raise Conflict("Module release revision changed")
            row = db.execute("SELECT body_json FROM module_releases WHERE project=? AND revision=?", (project, target)).fetchone()
            if not row:
                raise Invalid("Unknown module release revision")
            prior = json.loads(row["body_json"])
            self._pinned_artifacts(db, project, [{"id": m["id"], "sha256": m["sha256"]} for m in prior["modules"]], current_source_digest=current_source_digest)
            for mapping in prior.get("mappings", []):
                current_mapping = db.execute("SELECT status,reviewed_by,left_project,right_project,left_release_sha256,right_release_sha256 FROM federation_mappings WHERE project=? AND mapping_id=?", (project, mapping.get("id"))).fetchone()
                if not current_mapping or current_mapping["status"] != "approved" or not current_mapping["reviewed_by"]:
                    raise Invalid("Federation mapping is no longer reviewed")
                for project_id, sha in ((current_mapping["left_project"], current_mapping["left_release_sha256"]), (current_mapping["right_project"], current_mapping["right_release_sha256"])):
                    current_head = db.execute("SELECT release_sha256 FROM module_heads WHERE project=?", (project_id,)).fetchone()
                    if not current_head or current_head["release_sha256"] != sha:
                        raise Invalid("Federation mapping is stale")
            body = dict(project=project, revision=current + 1, modules=prior["modules"], pack_sha256=prior.get("pack_sha256"), bridges=prior.get("bridges", []), mappings=prior["mappings"],
                        semantic_certified=False, created_by=actor, action=action, restored_from=target)
            body["sha256"] = _sha_body(body)
            db.execute("INSERT INTO module_releases VALUES(?,?,?,?,?,?,?)", (project, current + 1, body["sha256"], _json(body), time.time(), actor, action))
            db.executemany("INSERT INTO module_release_members VALUES(?,?,?,?,?)",
                           [(project, current + 1, body["sha256"], pin["id"], pin["sha256"]) for pin in body["modules"]])
            db.execute("""INSERT INTO module_heads(project,revision,release_sha256) VALUES(?,?,?)
                ON CONFLICT(project) DO UPDATE SET revision=excluded.revision,release_sha256=excluded.release_sha256""", (project, current + 1, body["sha256"]))
            db.execute("COMMIT")
            return body
        except Exception:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            db.close()

    def restore(self, project, actor, expected, target, *, current_source_digest=None):
        return self._write_release(project, actor, expected, target, "restore", current_source_digest=current_source_digest)

    def withdraw(self, project, actor, expected, module_id, *, current_source_digest=None):
        current = self.read_release(project, current_source_digest=current_source_digest)
        if current["status"] != "available" or current["revision"] != expected:
            raise Conflict("Module release revision changed")
        remaining = [m for m in current["release"]["modules"] if m["id"] != module_id]
        if len(remaining) == len(current["release"]["modules"]):
            raise Invalid("Module is not in the active release")
        modules = [dict(id=m["id"], sha256=m["sha256"]) for m in remaining]
        mappings = [m["id"] for m in current["release"].get("mappings", [])]
        return self.publish(project, actor, expected, modules, mappings, _action="withdraw", current_source_digest=current_source_digest)

    def export_pack(self, project, module_id, module_sha256):
        with self._db() as db:
            row = db.execute("SELECT artifact_json FROM module_artifacts WHERE project=? AND module_id=? AND sha256=?", (project, module_id, module_sha256)).fetchone()
            if not row:
                raise Invalid("Unknown exact module pin")
            artifact = json.loads(row["artifact_json"])
            if artifact.get("sha256") != _sha_body(artifact):
                raise Invalid("Module export digest failed")
            return artifact

    def export_pack_bundle(self, project, pack_sha256):
        """Return one exact registered module-pack bundle for migration/export tooling."""
        with self._db() as db:
            row = db.execute("SELECT source_digest,pack_json FROM module_packs WHERE project=? AND pack_sha256=?",
                             (project, pack_sha256)).fetchone()
        if not row:
            raise Invalid("Unknown exact module-pack pin")
        pack = json.loads(row["pack_json"])
        if pack.get("sha256") != pack_sha256 or pack.get("source_digest") != row["source_digest"] or pack["sha256"] != _sha_body(pack):
            raise Invalid("Stored module-pack export digest failed")
        return pack

    def query_release(self, project, *, kind=None, label_prefix=None, offset=0, limit=50, current_source_digest=None):
        if kind is not None and (not isinstance(kind, str) or kind not in {"concept", "property", "relation", "mapping", "work", "decision", "capability"}):
            raise Invalid("Invalid module element kind")
        if label_prefix is not None and (not isinstance(label_prefix, str) or len(label_prefix) > 200):
            raise Invalid("Invalid module label prefix")
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            raise Invalid("Invalid module query budget")
        cache_key = (project, current_source_digest)
        with self._query_cache_lock:
            data_version = self._query_cache_db.execute("PRAGMA data_version").fetchone()[0]
            if data_version != self._query_cache_version:
                self._query_release_cache.clear()
                self._query_result_cache.clear()
                self._query_cache_version = data_version
            view = self._query_release_cache.get(cache_key)
            if view is None:
                view = self.read_release(project, current_source_digest=current_source_digest)
                if view["status"] == "available":
                    self._query_release_cache[cache_key] = view
        if view["status"] != "available":
            return dict(status="unavailable", reason=view.get("reason", "no_module_release"), items=[], total=0, next_offset=None)
        result_key = (project, view["release"]["sha256"], kind, label_prefix, offset, limit)
        while True:
            with self._query_cache_lock:
                cached = self._query_result_cache.get(result_key)
                if cached is not None:
                    self._query_result_cache.move_to_end(result_key)
                    return deepcopy(cached)
                event = self._query_inflight.get(result_key)
                if event is None:
                    event = threading.Event()
                    self._query_inflight[result_key] = event
                    break
            event.wait()

        result = None
        try:
            with self._db() as db:
                where = ["e.project=?", "p.revision=?", "p.release_sha256=?"]
                params = [project, view["revision"], view["release"]["sha256"]]
                if kind is not None:
                    where.append("e.kind=?"); params.append(kind)
                if label_prefix is not None:
                    escaped_prefix = label_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    where.append("e.label LIKE ? ESCAPE '\\'"); params.append(escaped_prefix + "%")
                clause = " AND ".join(where)
                join = ("FROM module_elements e JOIN module_release_members p "
                        "ON p.project=e.project AND p.module_id=e.module_id AND p.module_sha256=e.module_sha256")
                total = db.execute(f"SELECT COUNT(*) {join} WHERE {clause}", params).fetchone()[0]
                rows = db.execute(f"SELECT e.module_id,e.module_sha256,e.element_id,e.kind,e.label {join} WHERE {clause} ORDER BY e.label COLLATE NOCASE,e.module_id,e.module_sha256,e.element_id LIMIT ? OFFSET ?", [*params, limit, offset]).fetchall()
            items = [dict(module_id=r["module_id"], module_sha256=r["module_sha256"], id=r["element_id"], kind=r["kind"], label=r["label"]) for r in rows]
            result = dict(status="available", release_revision=view["revision"], release_sha256=view["release"]["sha256"],
                          items=items, total=total, offset=offset, limit=limit,
                          next_offset=offset + limit if offset + limit < total else None,
                          semantic_certified=False, execution_authorized=False)
            return deepcopy(result)
        finally:
            with self._query_cache_lock:
                version = self._query_cache_db.execute("PRAGMA data_version").fetchone()[0]
                if version != self._query_cache_version:
                    self._query_release_cache.clear()
                    self._query_result_cache.clear()
                    self._query_cache_version = version
                elif result is not None:
                    self._query_result_cache[result_key] = result
                    self._query_result_cache.move_to_end(result_key)
                    while len(self._query_result_cache) > 512:
                        self._query_result_cache.popitem(last=False)
                event = self._query_inflight.pop(result_key, None)
                if event is not None:
                    event.set()

    def get_release_element(self, project, module_id, module_sha256, element_id, *, current_source_digest=None):
        view = self.read_release(project, current_source_digest=current_source_digest)
        if view["status"] != "available":
            raise Invalid("No current module release")
        if not any(x["id"] == module_id and x["sha256"] == module_sha256 for x in view["release"]["modules"]):
            raise Invalid("Module pin is not in the active release")
        with self._db() as db:
            row = db.execute("SELECT element_json FROM module_elements WHERE project=? AND module_id=? AND module_sha256=? AND element_id=?", (project, module_id, module_sha256, element_id)).fetchone()
        if not row:
            raise Invalid("Unknown module element")
        return dict(status="available", release_sha256=view["release"]["sha256"], element=json.loads(row["element_json"]),
                    semantic_certified=False, execution_authorized=False)

    def source_checkpoint(self, project, kind, instance, scope):
        with self._db() as db:
            row = db.execute("SELECT * FROM source_checkpoints WHERE project=? AND kind=? AND instance=? AND scope=?", (project, kind, instance, scope)).fetchone()
        if not row:
            return None
        return dict(scan_id=row["scan_id"], cursor=json.loads(row["cursor_json"]) if row["cursor_json"] else None,
                    coverage=row["coverage"], complete=bool(row["complete"]), revoked=bool(row["revoked"]), updated_at=row["updated_at"])

    def begin_source_scan(self, project, kind, instance, scope, scan_id):
        if not all(isinstance(x, str) and x for x in (project, kind, instance, scope, scan_id)):
            raise Invalid("Invalid source scan key")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT scan_id,complete,revoked FROM source_checkpoints WHERE project=? AND kind=? AND instance=? AND scope=?", (project, kind, instance, scope)).fetchone()
            if row and not row["complete"] and not row["revoked"]:
                return dict(scan_id=row["scan_id"], resumed=True)
            db.execute("""INSERT INTO source_checkpoints VALUES(?,?,?,?,?,NULL,'unknown',0,0,?)
                ON CONFLICT(project,kind,instance,scope) DO UPDATE SET scan_id=excluded.scan_id,cursor_json=NULL,coverage='unknown',complete=0,revoked=0,updated_at=excluded.updated_at""", (project, kind, instance, scope, scan_id, time.time()))
        return dict(scan_id=scan_id, resumed=False)

    def commit_source_page(self, project, kind, instance, scope, scan_id, records, next_cursor, page_coverage):
        if page_coverage not in ("complete", "partial", "unknown") or (next_cursor is not None and (not isinstance(next_cursor, str) or len(next_cursor) > 2000)):
            raise Invalid("Invalid source page checkpoint")
        if not isinstance(records, list) or len(records) > 1000:
            raise Invalid("Source page record budget exceeded")
        ids = [r.get("id") for r in records if isinstance(r, dict)]
        if len(ids) != len(records) or len(set(ids)) != len(ids):
            raise Invalid("Duplicate or invalid source page record")
        changed = reused = 0
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cp = db.execute("SELECT scan_id FROM source_checkpoints WHERE project=? AND kind=? AND instance=? AND scope=?", (project, kind, instance, scope)).fetchone()
            if not cp or cp["scan_id"] != scan_id:
                raise Conflict("Source scan checkpoint changed")
            for record in records:
                if set(record) - {"id", "version", "locator", "title", "payload", "references", "capture"} or not {"id", "version", "locator", "title", "payload"} <= set(record):
                    raise Invalid("Invalid normalized source record")
                sha = digest({k: v for k, v in record.items() if k != "capture"} | ({"capture": {k: v for k, v in record["capture"].items() if k != "retrieved_at"}} if "capture" in record else {}))
                row = db.execute("SELECT record_sha256,last_seen_scan FROM source_records WHERE project=? AND kind=? AND instance=? AND scope=? AND native_id=?", (project, kind, instance, scope, record["id"])).fetchone()
                if row and row["last_seen_scan"] == scan_id:
                    raise Invalid("Duplicate source record across pages")
                if row and row["record_sha256"] == sha:
                    reused += 1
                    # Preserve the original capture timestamp and provenance for an
                    # unchanged native version while advancing the scan checkpoint.
                    db.execute("UPDATE source_records SET active=1,last_seen_scan=? WHERE project=? AND kind=? AND instance=? AND scope=? AND native_id=?",
                               (scan_id, project, kind, instance, scope, record["id"]))
                    continue
                else:
                    changed += 1
                db.execute("""INSERT INTO source_records VALUES(?,?,?,?,?,?,?,?,1,?)
                    ON CONFLICT(project,kind,instance,scope,native_id) DO UPDATE SET version=excluded.version,record_sha256=excluded.record_sha256,record_json=excluded.record_json,active=1,last_seen_scan=excluded.last_seen_scan""", (project, kind, instance, scope, record["id"], record["version"], sha, _json(record), scan_id))
            db.execute("UPDATE source_checkpoints SET cursor_json=?,coverage=?,updated_at=? WHERE project=? AND kind=? AND instance=? AND scope=? AND scan_id=?", (_json(next_cursor) if next_cursor is not None else None, page_coverage, now, project, kind, instance, scope, scan_id))
        return dict(changed=changed, reused=reused, checkpointed=True)

    def complete_source_scan(self, project, kind, instance, scope, scan_id, *, coverage="complete"):
        if coverage not in ("complete", "partial", "unknown"):
            raise Invalid("Invalid source scan coverage")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cp = db.execute("SELECT scan_id FROM source_checkpoints WHERE project=? AND kind=? AND instance=? AND scope=?", (project, kind, instance, scope)).fetchone()
            if not cp or cp["scan_id"] != scan_id:
                raise Conflict("Source scan checkpoint changed")
            if coverage == "complete":
                db.execute("UPDATE source_records SET active=0 WHERE project=? AND kind=? AND instance=? AND scope=? AND last_seen_scan<>?", (project, kind, instance, scope, scan_id))
            db.execute("UPDATE source_checkpoints SET cursor_json=NULL,coverage=?,complete=1,updated_at=? WHERE project=? AND kind=? AND instance=? AND scope=? AND scan_id=?", (coverage, time.time(), project, kind, instance, scope, scan_id))
        return dict(complete=True, coverage=coverage)

    def revoke_source_scan(self, project, kind, instance, scope, scan_id):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE source_checkpoints SET cursor_json=NULL,coverage='unknown',complete=1,revoked=1,updated_at=? WHERE project=? AND kind=? AND instance=? AND scope=? AND scan_id=?", (time.time(), project, kind, instance, scope, scan_id))
            db.execute("UPDATE source_records SET active=0 WHERE project=? AND kind=? AND instance=? AND scope=?", (project, kind, instance, scope))
        return dict(revoked=True, coverage="unknown")

    def list_source_records(self, project, kind, instance, scope):
        with self._db() as db:
            rows = db.execute("SELECT record_json FROM source_records WHERE project=? AND kind=? AND instance=? AND scope=? AND active=1 ORDER BY native_id", (project, kind, instance, scope)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def source_coverage(self, project, scopes):
        """Read checkpoint state and active record counts from one consistent SQLite snapshot."""
        keys = [(s["kind"], s["instance"], s["scope"]) for s in scopes]
        with self._db() as db:
            db.execute("BEGIN")
            checkpoints = {
                (r["kind"], r["instance"], r["scope"]): r
                for r in db.execute(
                    "SELECT kind,instance,scope,scan_id,cursor_json,coverage,complete,revoked,updated_at "
                    "FROM source_checkpoints WHERE project=?", (project,))
            }
            counts = {
                (r["kind"], r["instance"], r["scope"]): r["n"]
                for r in db.execute(
                    "SELECT kind,instance,scope,COUNT(*) AS n FROM source_records "
                    "WHERE project=? AND active=1 GROUP BY kind,instance,scope", (project,))
            }
            result = []
            for key in keys:
                row = checkpoints.get(key)
                checkpoint = None if row is None else dict(
                    scan_id=row["scan_id"],
                    cursor=json.loads(row["cursor_json"]) if row["cursor_json"] else None,
                    coverage=row["coverage"], complete=bool(row["complete"]),
                    revoked=bool(row["revoked"]), updated_at=row["updated_at"])
                result.append(dict(kind=key[0], instance=key[1], scope=key[2],
                                   checkpoint=checkpoint, active_records=counts.get(key, 0)))
            return result

    def enqueue(self, project, job_id, kind, request_id, request, *, max_attempts=3, now=None):
        if not all(isinstance(x, str) and x for x in (project, job_id, kind, request_id)) or len(_json(request).encode()) > 65536:
            raise Invalid("Invalid bounded job request")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
            raise Invalid("Invalid retry bound")
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM jobs WHERE project=? AND request_id=?", (project, request_id)).fetchone()
            if row:
                existing = db.execute("SELECT kind,request_json FROM jobs WHERE project=? AND id=?", (project, row["id"])).fetchone()
                if existing["kind"] != kind or existing["request_json"] != _json(request):
                    raise Conflict("Idempotency key reused with different job input")
                return self._job(db.execute("SELECT * FROM jobs WHERE project=? AND id=?", (project, row["id"])).fetchone())
            db.execute("""INSERT INTO jobs(project,id,kind,request_id,request_json,state,cursor_json,attempt,max_attempts,created_at,updated_at)
                VALUES(?,?,?,?,?,'queued','{}',0,?,?,?)""", (project, job_id, kind, request_id, _json(request), max_attempts, now, now))
        return self.get_job(project, job_id)

    @staticmethod
    def _job(row):
        if not row:
            return None
        return dict(project=row["project"], id=row["id"], kind=row["kind"], request_id=row["request_id"],
                    request=json.loads(row["request_json"]), state=row["state"], cursor=json.loads(row["cursor_json"]),
                    result=json.loads(row["result_json"]) if row["result_json"] else None, error=row["error"],
                    attempt=row["attempt"], max_attempts=row["max_attempts"], lease_owner=row["lease_owner"], lease_until=row["lease_until"],
                    created_at=row["created_at"], updated_at=row["updated_at"])

    def get_job(self, project, job_id):
        with self._db() as db:
            return self._job(db.execute("SELECT * FROM jobs WHERE project=? AND id=?", (project, job_id)).fetchone())

    def list_jobs(self, project, offset=0, limit=50):
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            raise Invalid("Invalid job pagination")
        with self._db() as db:
            rows = db.execute("SELECT * FROM jobs WHERE project=? ORDER BY created_at,id LIMIT ? OFFSET ?", (project, limit, offset)).fetchall()
            total = db.execute("SELECT COUNT(*) FROM jobs WHERE project=?", (project,)).fetchone()[0]
        return dict(items=[self._job(r) for r in rows], total=total, next_offset=offset + limit if offset + limit < total else None)

    def claim_job(self, project, worker, *, lease_seconds=60, now=None):
        if not isinstance(worker, str) or not worker or type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise Invalid("Invalid worker lease")
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE jobs SET state='failed',error='lease_expired_retry_limit',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE project=? AND state='running' AND lease_until<=? AND attempt>=max_attempts", (now, project, now))
            row = db.execute("""SELECT * FROM jobs WHERE project=? AND (
                state='queued' OR (state='running' AND lease_until<=? AND attempt<max_attempts) OR
                (state='retry' AND attempt<max_attempts)) ORDER BY created_at,id LIMIT 1""", (project, now)).fetchone()
            if not row:
                return None
            attempt = row["attempt"] + 1
            db.execute("UPDATE jobs SET state='running',attempt=?,lease_owner=?,lease_until=?,updated_at=? WHERE project=? AND id=?", (attempt, worker, now + lease_seconds, now, project, row["id"]))
            return self._job(db.execute("SELECT * FROM jobs WHERE project=? AND id=?", (project, row["id"])).fetchone())

    def checkpoint_job(self, project, job_id, worker, cursor, *, lease_seconds=60, now=None):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600 or len(_json(cursor).encode()) > 65536:
            raise Invalid("Job checkpoint too large")
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("UPDATE jobs SET cursor_json=?,lease_until=?,updated_at=? WHERE project=? AND id=? AND state='running' AND lease_owner=? AND lease_until>?", (_json(cursor), now + lease_seconds, now, project, job_id, worker, now))
            if cur.rowcount != 1:
                raise Conflict("Job lease lost")
        return self.get_job(project, job_id)

    def finish_job(self, project, job_id, worker, result, *, now=None):
        if len(_json(result).encode()) > 65536:
            raise Invalid("Job result too large")
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("UPDATE jobs SET state='complete',result_json=?,error=NULL,lease_owner=NULL,lease_until=NULL,updated_at=? WHERE project=? AND id=? AND state='running' AND lease_owner=? AND lease_until>?", (_json(result), now, project, job_id, worker, now))
            if cur.rowcount != 1:
                raise Conflict("Job lease lost")
        return self.get_job(project, job_id)

    def fail_job(self, project, job_id, worker, error, *, retryable=True, now=None):
        if not isinstance(error, str) or not error or len(error) > 500:
            raise Invalid("Invalid bounded job error")
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT attempt,max_attempts,state,lease_owner,lease_until FROM jobs WHERE project=? AND id=?", (project, job_id)).fetchone()
            if not row or row["state"] != "running" or row["lease_owner"] != worker or row["lease_until"] <= now:
                raise Conflict("Job lease lost")
            if type(retryable) is not bool:
                raise Invalid("Invalid retry decision")
            state = "retry" if retryable and row["attempt"] < row["max_attempts"] else "failed"
            db.execute("UPDATE jobs SET state=?,error=?,lease_owner=NULL,lease_until=NULL,updated_at=? WHERE project=? AND id=?", (state, error, now, project, job_id))
        return self.get_job(project, job_id)

    def cancel_job(self, project, job_id):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("UPDATE jobs SET state='cancelled',lease_owner=NULL,lease_until=NULL,updated_at=? WHERE project=? AND id=? AND state IN ('queued','retry','running')", (time.time(), project, job_id))
            if cur.rowcount != 1:
                raise Invalid("Job cannot be cancelled")
        return self.get_job(project, job_id)

    def save_packet_result(self, project, job_id, task_index, plan_sha256, packet_sha256, response_text, result):
        if type(task_index) is not int or task_index < 0 or not all(isinstance(x, str) and x for x in (plan_sha256, packet_sha256, response_text)):
            raise Invalid("Invalid construction packet result")
        if len(response_text.encode()) > 262144 or len(_json(result).encode()) > 65536:
            raise Invalid("Construction packet result exceeds budget")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT plan_sha256,packet_sha256,response_text,result_json FROM construction_packet_results WHERE project=? AND job_id=? AND task_index=?", (project, job_id, task_index)).fetchone()
            value = (plan_sha256, packet_sha256, response_text, _json(result))
            if old:
                if (old["plan_sha256"], old["packet_sha256"], old["response_text"], old["result_json"]) != value:
                    raise Conflict("Construction packet result is immutable")
                return dict(saved=True, reused=True, task_index=task_index)
            db.execute("INSERT INTO construction_packet_results VALUES(?,?,?,?,?,?,?,?)", (project, job_id, task_index, *value, time.time()))
            return dict(saved=True, reused=False, task_index=task_index)

    def get_packet_result(self, project, job_id, task_index, plan_sha256):
        with self._db() as db:
            row = db.execute("SELECT plan_sha256,packet_sha256,response_text,result_json FROM construction_packet_results WHERE project=? AND job_id=? AND task_index=?", (project, job_id, task_index)).fetchone()
            if not row:
                return None
            if row["plan_sha256"] != plan_sha256:
                raise Conflict("Construction plan changed; saved packet cannot be reused")
            return dict(plan_sha256=row["plan_sha256"], packet_sha256=row["packet_sha256"], response_text=row["response_text"], result=json.loads(row["result_json"]))

    def list_modules(self, project, offset=0, limit=50):
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            raise Invalid("Invalid module pagination")
        with self._db() as db:
            rows = db.execute("""SELECT module_id,sha256,source_digest,registered_by,reviewed_by,reviewed_at
                FROM module_artifacts WHERE project=? ORDER BY module_id,sha256 LIMIT ? OFFSET ?""", (project, limit, offset)).fetchall()
            total = db.execute("SELECT COUNT(*) FROM module_artifacts WHERE project=?", (project,)).fetchone()[0]
        items = [dict(id=r["module_id"], sha256=r["sha256"], source_digest=r["source_digest"],
                      registered_by=r["registered_by"], reviewed_by=r["reviewed_by"],
                      integrity_reviewed=bool(r["reviewed_by"]), semantic_certified=False) for r in rows]
        return dict(items=items, total=total, next_offset=offset + limit if offset + limit < total else None)

    def packet_evidence(self, project, job_id):
        with self._db() as db:
            rows = db.execute("""SELECT task_index,plan_sha256,packet_sha256,result_json,created_at
                FROM construction_packet_results WHERE project=? AND job_id=? ORDER BY task_index""", (project, job_id)).fetchall()
        return [dict(task_index=r["task_index"], plan_sha256=r["plan_sha256"], packet_sha256=r["packet_sha256"],
                     result=json.loads(r["result_json"]), created_at=r["created_at"]) for r in rows]

    def save_candidate(self, project, job_id, model):
        model_json = _json(model)
        if len(model_json.encode()) > 16 * 1024 * 1024:
            raise Invalid("Construction candidate exceeds storage budget")
        sha = model.get("sha256") if isinstance(model, dict) else None
        if not isinstance(sha, str) or sha != _sha_body(model):
            raise Invalid("Construction candidate digest failed")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT model_sha256,model_json FROM construction_candidates WHERE project=? AND job_id=?", (project, job_id)).fetchone()
            if old:
                if (old["model_sha256"], old["model_json"]) != (sha, model_json):
                    raise Conflict("Construction candidate is immutable")
                return dict(model_sha256=sha, reused=True)
            db.execute("INSERT INTO construction_candidates VALUES(?,?,?,?,?)", (project, job_id, sha, model_json, time.time()))
        return dict(model_sha256=sha, reused=False)

    def get_candidate(self, project, job_id):
        with self._db() as db:
            row = db.execute("SELECT model_sha256,model_json FROM construction_candidates WHERE project=? AND job_id=?", (project, job_id)).fetchone()
        if not row:
            return None
        model = json.loads(row["model_json"])
        if model.get("sha256") != row["model_sha256"] or model["sha256"] != _sha_body(model):
            raise Invalid("Stored construction candidate digest failed")
        return model
