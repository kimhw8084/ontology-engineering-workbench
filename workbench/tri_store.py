"""Isolated research-import lifecycle. Trusted local caller only, NOT a corporate auth service.
Scope partitions must be security-homogeneous; no end-user authorization inferred from collector access.
"""
from contextlib import closing,contextmanager
import hashlib,sqlite3,json,threading,zlib
from .core import canonical,digest,Invalid,Conflict
from .tri_source import compile_export,diff,design_candidates,check_proposals,validate_grant
from .semantic_ir import build_query_index,query_indexed,validate_query
from .model_contract import model_contract,verify_model
from .model_analysis import impact
from .construction import rebase
from .model_quality import diagnose

class ResearchStore:
    STATE_BLOB_PREFIX=b'OEZ1'
    MAX_STATE_BYTES=4*1024*1024*1024

    @classmethod
    def _encode_state(cls,state):
        return cls.STATE_BLOB_PREFIX+zlib.compress(canonical(state).encode('utf-8'),level=1)

    @classmethod
    def _decode_state(cls,stored):
        if isinstance(stored,str):return stored
        raw=bytes(stored)
        if not raw.startswith(cls.STATE_BLOB_PREFIX):return raw.decode('utf-8')
        decoder=zlib.decompressobj()
        decoded=decoder.decompress(raw[len(cls.STATE_BLOB_PREFIX):],cls.MAX_STATE_BYTES+1)
        if len(decoded)>cls.MAX_STATE_BYTES or decoder.unconsumed_tail or decoder.unused_data or not decoder.eof:
            raise Invalid('Stored state exceeds integrity budget')
        return decoded.decode('utf-8')

    def __init__(self,path,grant,members):
        validate_grant(grant)
        self.path=path;self.grant=json.loads(canonical(grant));self.members=dict(members)
        self._active_snapshot_cache=None;self._active_snapshot_cache_lock=threading.Lock()
        self._active_ir_snapshot_cache=None;self._active_ir_snapshot_cache_lock=threading.Lock()
        self._semantic_query_index_cache=None;self._semantic_query_index_cache_lock=threading.Lock()
        self._read_connection_local=threading.local();self._read_connection_pool=set();self._read_connection_pool_lock=threading.Lock()
        if not members or any(r not in ('collector','reviewer','publisher','viewer') for r in members.values()):raise Invalid('Invalid roles')
        with self.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS state_version (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, epoch INTEGER NOT NULL DEFAULT 0)')
            if 'epoch' not in {row[1] for row in db.execute('PRAGMA table_info(state_version)')}:
                db.execute('ALTER TABLE state_version ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0')
            db.execute('CREATE TABLE IF NOT EXISTS audit (revision INTEGER PRIMARY KEY, actor TEXT NOT NULL, operation TEXT NOT NULL, detail TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS authoring_snapshots (sha256 TEXT PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS authoring_revisions (revision INTEGER PRIMARY KEY, snapshot_sha256 TEXT NOT NULL)')
            db.execute("CREATE TRIGGER IF NOT EXISTS authoring_snapshots_no_update BEFORE UPDATE ON authoring_snapshots BEGIN SELECT RAISE(ABORT,'immutable authoring snapshot'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS authoring_snapshots_no_delete BEFORE DELETE ON authoring_snapshots BEGIN SELECT RAISE(ABORT,'immutable authoring snapshot'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS authoring_revisions_no_update BEFORE UPDATE ON authoring_revisions BEGIN SELECT RAISE(ABORT,'immutable authoring revision'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS authoring_revisions_no_delete BEFORE DELETE ON authoring_revisions BEGIN SELECT RAISE(ABORT,'immutable authoring revision'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS state_epoch_after_update AFTER UPDATE ON state BEGIN UPDATE state_version SET epoch=epoch+1 WHERE id=1; END")
            db.execute("CREATE TRIGGER IF NOT EXISTS audit_epoch_after_insert AFTER INSERT ON audit BEGIN UPDATE state_version SET epoch=epoch+1 WHERE id=1; END")
            db.execute("CREATE TRIGGER IF NOT EXISTS audit_epoch_after_update AFTER UPDATE ON audit BEGIN UPDATE state_version SET epoch=epoch+1 WHERE id=1; END")
            db.execute("CREATE TRIGGER IF NOT EXISTS audit_epoch_after_delete AFTER DELETE ON audit BEGIN UPDATE state_version SET epoch=epoch+1 WHERE id=1; END")
            cfg=self.config_digest=digest(dict(grant=grant,members=members));s=dict(config=cfg,draft=None,design=[],proposals=[],review=None,active=None,invalidated=False)
            db.execute('INSERT OR IGNORE INTO state VALUES(1,0,?)',(self._encode_state(s),))
            db.execute('INSERT OR IGNORE INTO state_version(id,revision) SELECT id,revision FROM state WHERE id=1')
            revision,state=self._read(db)
            if state['config']!=cfg:raise Invalid('Trusted configuration changed; isolate and re-authorize')
            history=db.execute('SELECT revision FROM authoring_revisions ORDER BY revision DESC LIMIT 1').fetchone()
            if history is None:
                # Existing databases gain a current snapshot only; older versions
                # cannot be reconstructed from the audit log.
                self._save_authoring_revision(db,revision,state)
            elif history[0]!=revision:
                raise Invalid('Authoring revision history is inconsistent')
    @contextmanager
    def tx(self):
        with closing(sqlite3.connect(self.path,timeout=10)) as db:
            db.execute('BEGIN IMMEDIATE')
            try:yield db;db.commit()
            except BaseException:db.rollback();raise
    @contextmanager
    def read_tx(self):
        """Use a shared SQLite read snapshot without serializing concurrent readers."""
        db=getattr(self._read_connection_local,'db',None)
        if db is None:
            db=sqlite3.connect(self.path,timeout=10,check_same_thread=False)
            db.execute('PRAGMA query_only=ON')
            self._read_connection_local.db=db
            with self._read_connection_pool_lock:self._read_connection_pool.add(db)
        db.execute('BEGIN')
        try:yield db;db.commit()
        except BaseException:db.rollback();raise
    def close(self):
        """Close pooled read and verification connections after the runtime is quiesced."""
        with self._read_connection_pool_lock:
            connections=list(self._read_connection_pool);self._read_connection_pool.clear()
        for db in connections:db.close()
    def __del__(self):
        try:self.close()
        except Exception:pass
    def _read(self,db):
        r,b=db.execute('SELECT revision,body FROM state WHERE id=1').fetchone();return r,json.loads(self._decode_state(b))
    @staticmethod
    def _authoring_snapshot(state):
        draft=state.get('draft')
        return dict(schema_version='1.0',source_digest=draft.get('sha256') if draft else None,
                    model=state.get('model'),proposals=state.get('proposals',[]))
    @staticmethod
    def _review_audit_detail(review):
        return dict(review_sha256=digest(review),source_digest=review['source_digest'],
                    fact_count=len(review['fact_ids']))
    @classmethod
    def _review_audit_matches(cls,detail,review):
        try:stored=json.loads(detail)
        except (TypeError,ValueError):return False
        return stored==review or stored==cls._review_audit_detail(review)
    def _save_authoring_revision(self,db,revision,state):
        snapshot=self._authoring_snapshot(state);body=canonical(snapshot);sha=digest(snapshot)
        existing=db.execute('SELECT body FROM authoring_snapshots WHERE sha256=?',(sha,)).fetchone()
        if existing and existing[0]!=body:raise Invalid('Authoring snapshot digest collision')
        if not existing:db.execute('INSERT INTO authoring_snapshots VALUES(?,?)',(sha,body))
        db.execute('INSERT INTO authoring_revisions VALUES(?,?)',(revision,sha))
    def _allow(self,actor,role):
        if self.members.get(actor)!=role:raise Invalid('Access denied')
    def _write(self,db,rev,expected,s,actor,op,detail,*,return_state_blob=False):
        if type(expected)!=int or expected!=rev:raise Conflict('Revision changed')
        next_revision=rev+1
        body=self._encode_state(s)
        db.execute('UPDATE state SET revision=?,body=? WHERE id=1',(next_revision,body))
        db.execute('UPDATE state_version SET revision=? WHERE id=1',(next_revision,))
        db.execute('INSERT INTO audit VALUES(?,?,?,?)',(next_revision,actor,op,canonical(detail)))
        self._save_authoring_revision(db,next_revision,s)
        return (next_revision,body) if return_state_blob else next_revision
    def ingest(self,actor,expected,bundle):
        self._allow(actor,'collector');compiled=compile_export(bundle,self.grant);design=design_candidates(compiled)
        with self.tx() as db:
            rev,s=self._read(db);delta=diff(s['draft'],compiled) if s['draft'] else None
            if s['draft'] and not any(delta[k] for k in ('added','changed','missing_complete','missing_uncertain')) and canonical(s['draft']['coverage'])==canonical(compiled['coverage']):
                if type(expected)!=int or expected!=rev:raise Conflict('Revision changed')
                current=s['draft']
                return dict(revision=rev,unchanged=True,delta=delta,source_digest=current['sha256'],records=len(current['records']),facts=len(current['facts']),design=len(s['design']),coverage=current['coverage'],rebase=s.get('rebase'))
            if s['active']:
                impact=diff(s['active']['compiled'],compiled)
                if impact['changed'] or impact['missing_complete'] or impact['missing_uncertain']:s['invalidated']=True
            carry=rebase(s['draft'],s['model'],compiled) if s.get('model') and s['draft'] else None
            s.update(draft=compiled,design=design,proposals=[],review=None,model=carry['model'] if carry else None,
                     rebase={k:v for k,v in carry.items() if k!='model'} if carry else None)
            return dict(revision=self._write(db,rev,expected,s,actor,'ingest',dict(digest=compiled['sha256'],delta=delta)),unchanged=False,delta=delta,source_digest=compiled['sha256'],records=len(compiled['records']),facts=len(compiled['facts']),design=len(design),coverage=compiled['coverage'],rebase=s['rebase'])
    def proposals(self,actor,expected,proposals):
        self._allow(actor,'collector')
        with self.tx() as db:
            rev,s=self._read(db)
            if s['draft'] is None:raise Invalid('No draft')
            s['proposals']=check_proposals(s['draft'],proposals);s['review']=None
            return self._write(db,rev,expected,s,actor,'proposals',dict(count=len(s['proposals'])))
    def submit_model(self,actor,expected,items):
        self._allow(actor,'collector')
        with self.tx() as db:
            rev,s=self._read(db)
            if not s['draft']:raise Invalid('No draft')
            s['model']=model_contract(s['draft'],items);s['review']=None
            return dict(revision=self._write(db,rev,expected,s,actor,'model',dict(digest=s['model']['sha256'])),model=s['model'])
    def restore_draft(self,actor,expected,target):
        self._allow(actor,'collector')
        if type(target)!=int or target<0:raise Invalid('Invalid draft history revision')
        with self.tx() as db:
            rev,s=self._read(db)
            if type(expected)!=int or expected!=rev:raise Conflict('Revision changed')
            if target>=rev:raise Invalid('Restore target must be an earlier revision')
            if not s.get('draft'):raise Invalid('No current draft')
            row=db.execute('''SELECT h.snapshot_sha256,b.body FROM authoring_revisions h
                              JOIN authoring_snapshots b ON b.sha256=h.snapshot_sha256
                              WHERE h.revision=?''',(target,)).fetchone()
            if not row:raise Invalid('Unknown draft history revision')
            sha,body=row
            try:snapshot=json.loads(body)
            except (ValueError,TypeError,RecursionError):raise Invalid('Draft history integrity failure') from None
            if (not isinstance(snapshot,dict) or set(snapshot)!= {'schema_version','source_digest','model','proposals'} or
                    snapshot['schema_version']!='1.0' or canonical(snapshot)!=body or digest(snapshot)!=sha):
                raise Invalid('Draft history integrity failure')
            if snapshot['source_digest']!=s['draft']['sha256']:
                raise Invalid('Draft history belongs to a different source snapshot')
            model=snapshot['model']
            if model is not None:model=verify_model(s['draft'],model)
            proposals=snapshot['proposals']
            if not isinstance(proposals,list):raise Invalid('Draft history integrity failure')
            raw=[]
            for item in proposals:
                if not isinstance(item,dict) or not {'kind','label','description','supports'}<=item.keys():
                    raise Invalid('Draft history integrity failure')
                raw.append({k:item[k] for k in ('kind','label','description','supports')})
            checked=check_proposals(s['draft'],raw) if raw else []
            if canonical(checked)!=canonical(proposals):raise Invalid('Draft history integrity failure')
            s['model']=model;s['proposals']=checked;s['review']=None
            new_revision=self._write(db,rev,expected,s,actor,'restore_draft',
                                     dict(target=target,source_digest=s['draft']['sha256'],
                                          model_sha256=model['sha256'] if model else None))
            return dict(revision=new_revision,restored_from=target,source_digest=s['draft']['sha256'],
                        model_sha256=model['sha256'] if model else None,review_required=True)
    def review(self,actor,expected,fact_ids,reason,model_sha256=None):
        self._allow(actor,'reviewer')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>2000 or not isinstance(fact_ids,list) or not fact_ids or any(not isinstance(x,str) for x in fact_ids) or len(set(fact_ids))!=len(fact_ids):raise Invalid('Invalid review')
        with self.tx() as db:
            rev,s=self._read(db)
            if not s['draft'] or not set(fact_ids)<={f['id'] for f in s['draft']['facts']}:raise Invalid('Unknown fact')
            s['review']=dict(actor=actor,source_digest=s['draft']['sha256'],fact_ids=sorted(fact_ids),reason=reason)
            if model_sha256 is not None:
                m=verify_model(s['draft'],s.get('model'))
                if diagnose(s['draft'],m)['errors']:raise Invalid('Contradictory physical mapping; correct before review')
                if m['sha256']!=model_sha256 or not {f for a in m['elements'] for f in a['support']}<=set(fact_ids):raise Invalid('Model approval must include every supporting observation')
                s['review']['model_sha256']=model_sha256
            return self._write(db,rev,expected,s,actor,'review',self._review_audit_detail(s['review']))
    def publish(self,actor,expected):
        self._allow(actor,'publisher')
        with self.tx() as db:
            rev,s=self._read(db);r=s['review'];d=s['draft']
            if not r or not d or r['actor']==actor or self.members.get(r['actor'])!='reviewer' or r['source_digest']!=d['sha256']:raise Invalid('Independent review required')
            audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(rev,)).fetchone()
            if not audit or audit[:2]!=(r['actor'],'review') or not self._review_audit_matches(audit[2],r):raise Invalid('Review audit missing or changed')
            selected=set(r['fact_ids']);f=[dict(x,status='approved',review_actor=r['actor']) for x in d['facts'] if x['id'] in selected];eids={e for x in f for e in x['evidence_ids']}
            # Only observations, not business meaning or inferred proposals, are eligible here.
            ir=dict(schema_version='1.0',project=d['project'],release_revision=rev+1,facts=f,evidence=[e for e in d['evidence'] if e['id'] in eids]);ir['release_sha256']=digest(ir)
            m=None
            if 'model_sha256' in r:
                m=verify_model(d,s.get('model'))
                if m['sha256']!=r['model_sha256'] or not {f for a in m['elements'] for f in a['support']}<=selected:raise Invalid('Model approval not current')
                ir.pop('release_sha256');ir['model_sha256']=m['sha256'];ir['release_sha256']=digest(ir)
            s['active']=dict(ir=ir,compiled=d,review=r,publisher=actor,model=m);s['invalidated']=False
            next_revision,state_blob=self._write(db,rev,expected,s,actor,'publish',dict(digest=ir['release_sha256']),return_state_blob=True)
        expected_release_audit=(actor,'publish',canonical(dict(digest=ir['release_sha256'])))
        snapshot=dict(status='approved_snapshot',ir=ir)
        with self.read_tx() as db:
            revision,epoch=db.execute('SELECT revision,epoch FROM state_version WHERE id=1').fetchone()
            stored_blob=db.execute('SELECT body FROM state WHERE id=1').fetchone()[0]
            release_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(next_revision,)).fetchone()
            review_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(next_revision-1,)).fetchone()
            if (revision==next_revision and stored_blob==state_blob and release_audit==expected_release_audit
                    and review_audit==audit):
                with self._active_ir_snapshot_cache_lock:
                    self._active_ir_snapshot_cache=(revision,epoch,next_revision,release_audit,review_audit,snapshot)
            else:
                with self._active_ir_snapshot_cache_lock:self._active_ir_snapshot_cache=None
        return next_revision
    def revoke(self,actor,expected,reason):
        self._allow(actor,'publisher')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:raise Invalid('Invalid reason')
        with self.tx() as db:
            rev,s=self._read(db);s['invalidated']=True
            return self._write(db,rev,expected,s,actor,'revoke',dict(reason=reason))
    def draft(self,actor):
        if self.members.get(actor) not in ('collector','reviewer','publisher'):raise Invalid('Access denied')
        with self.read_tx() as db:
            rev,s=self._read(db);return dict(revision=rev,compiled=s['draft'],design=s['design'],proposals=s['proposals'],review=s['review'],model=s.get('model'),rebase=s.get('rebase'))
    def model_impact(self,actor):
        if self.members.get(actor) not in ('collector','reviewer','publisher'):raise Invalid('Access denied')
        with self.read_tx() as db:
            rev,s=self._read(db)
            return dict(revision=rev,**impact(s['active'],s['draft']))
    def _active(self,db,s):
        if s['invalidated'] or not s['active']:return None
        a=s['active'];ir=a['ir'];d=a['compiled'];r=a['review']
        if digest({k:v for k,v in d.items() if k!='sha256'})!=d['sha256']:raise Invalid('Source snapshot integrity failure')
        if r['source_digest']!=d['sha256'] or self.members.get(r['actor'])!='reviewer' or self.members.get(a['publisher'])!='publisher' or r['actor']==a['publisher']:raise Invalid('Independent approval invalid')
        selected=set(r['fact_ids']);f=[dict(x,status='approved',review_actor=r['actor']) for x in d['facts'] if x['id'] in selected];eids={e for x in f for e in x['evidence_ids']}
        if {x['id'] for x in f}!=selected:raise Invalid('Unknown reviewed fact')
        expected=dict(schema_version='1.0',project=d['project'],release_revision=ir['release_revision'],facts=f,evidence=[e for e in d['evidence'] if e['id'] in eids])
        if 'model_sha256' in r:
            m=verify_model(d,a.get('model'))
            if m['sha256']!=r['model_sha256'] or not {f for x in m['elements'] for f in x['support']}<=selected:raise Invalid('Model integrity failure')
            expected['model_sha256']=m['sha256']
        elif a.get('model') is not None:raise Invalid('Unreviewed model')
        expected['release_sha256']=digest(expected)
        if canonical(expected)!=canonical(ir):raise Invalid('Release integrity failure')
        row=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(ir['release_revision'],)).fetchone()
        review=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(ir['release_revision']-1,)).fetchone()
        if not row or row[:2]!=(a['publisher'],'publish') or json.loads(row[2])!=dict(digest=ir['release_sha256']) or not review or review[:2]!=(r['actor'],'review') or not self._review_audit_matches(review[2],r):raise Invalid('Release audit binding failure')
        return a
    def published_model(self,actor):
        if actor not in self.members:raise Invalid('Access denied')
        with self.read_tx() as db:
            _,s=self._read(db);a=self._active(db,s)
            if not a or not a.get('model'):return dict(status='unavailable',model=None,evidence=[])
            model=a['model'];ids={e for x in model['elements'] for e in x['evidence_ids']}
            return dict(status='reviewed_interpretation',model=model,release_sha256=a['ir']['release_sha256'],review=a['review'],published_fact_ids=sorted(a['review']['fact_ids']),evidence=[e for e in a['ir']['evidence'] if e['id'] in ids],execution_authorized=False)
    def published_snapshot(self,actor):
        """Trusted in-process query context; compiled source is never returned over the API."""
        if actor not in self.members:raise Invalid('Access denied')
        with self.read_tx() as db:
            revision,body=db.execute('SELECT revision,body FROM state WHERE id=1').fetchone()
            body=self._decode_state(body)
            body_sha256=hashlib.sha256(body.encode('utf-8')).hexdigest()
            with self._active_snapshot_cache_lock:cached=self._active_snapshot_cache
            if cached and cached[0]==revision and cached[1]==body_sha256:
                release_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(cached[2],)).fetchone()
                review_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(cached[2]-1,)).fetchone()
                if (release_audit,review_audit)==(cached[3],cached[4]):return cached[5]
            s=json.loads(body)
            if s.get('config')!=self.config_digest:raise Invalid('Trusted configuration changed; isolate and re-authorize')
            a=self._active(db,s)
            if not a or not a.get('model'):return dict(status='unavailable')
            snapshot=dict(status='reviewed_interpretation',compiled=a['compiled'],model=a['model'],
                          release_sha256=a['ir']['release_sha256'],review=a['review'],
                          published_fact_ids=sorted(a['review']['fact_ids']))
            release_revision=a['ir']['release_revision']
            release_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(release_revision,)).fetchone()
            review_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(release_revision-1,)).fetchone()
            if release_audit is None or review_audit is None:raise Invalid('Release audit binding failure')
            with self._active_snapshot_cache_lock:
                self._active_snapshot_cache=(revision,body_sha256,release_revision,release_audit,review_audit,snapshot)
            return snapshot
    def ask(self,actor,patterns,limit=50):
        if actor not in self.members:raise Invalid('Access denied')
        validate_query(patterns,limit)
        with self.read_tx() as db:
            revision,epoch=db.execute('SELECT revision,epoch FROM state_version WHERE id=1').fetchone()
            with self._active_ir_snapshot_cache_lock:cached=self._active_ir_snapshot_cache
            snapshot=None
            if cached and cached[0]==revision and cached[1]==epoch:
                release_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(cached[2],)).fetchone()
                review_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(cached[2]-1,)).fetchone()
                if (release_audit,review_audit)==(cached[3],cached[4]):snapshot=cached[5]
            if snapshot is None:
                body=self._decode_state(db.execute('SELECT body FROM state WHERE id=1').fetchone()[0])
                s=json.loads(body)
                if s.get('config')!=self.config_digest:raise Invalid('Trusted configuration changed; isolate and re-authorize')
                a=self._active(db,s)
                if a:
                    snapshot=dict(status='approved_snapshot',ir=a['ir'])
                    release_revision=a['ir']['release_revision']
                    release_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(release_revision,)).fetchone()
                    review_audit=db.execute('SELECT actor,operation,detail FROM audit WHERE revision=?',(release_revision-1,)).fetchone()
                    if release_audit is None or review_audit is None:raise Invalid('Release audit binding failure')
                    with self._active_ir_snapshot_cache_lock:
                        self._active_ir_snapshot_cache=(revision,epoch,release_revision,release_audit,review_audit,snapshot)
                else:
                    with self._active_ir_snapshot_cache_lock:self._active_ir_snapshot_cache=None
        if not snapshot:return dict(status='unavailable',reason='no_current_approved_snapshot',rows=[],evidence=[])
        ir=snapshot['ir'];key=ir['release_sha256']
        with self._semantic_query_index_cache_lock:
            cached=self._semantic_query_index_cache
            if cached and cached[0]==key:index=cached[1]
            else:
                index=build_query_index(ir)
                self._semantic_query_index_cache=(key,index)
        return query_indexed(ir,index,patterns,limit)
