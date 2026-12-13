"""Synthetic-only reference registry. No corporate connector or production execution."""
import ast, collections, hashlib, json, pathlib, sqlite3, re
from contextlib import contextmanager, closing
from .matching import screen, signals
ROOT=pathlib.Path(__file__).resolve().parents[1]

def canonical(x): return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def digest(x): return hashlib.sha256(canonical(x).encode()).hexdigest()
def ident(prefix,*args): return prefix+':'+digest(args)[:24]
class Invalid(ValueError): pass
class Conflict(Invalid): pass

def discover(pack):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,40}',pack): raise Invalid('Invalid pack name')
    base=ROOT/'packs'/pack
    if base.is_symlink() or not (base/'manifest.json').is_file(): raise Invalid('Unknown bundled pack')
    manifest=json.loads((base/'manifest.json').read_text())
    if manifest.get('pack')!=pack: raise Invalid('Pack identifier mismatch')
    if manifest.get('synthetic') is not True: raise Invalid('Not a synthetic pack')
    out=dict(schema_version='1.0',pack=pack,evidence=[],claims=[],work_definitions=[],capabilities=[],events=[],sources=[],functional_predicates=manifest['functional_predicates'])
    seen=set()
    for src in manifest['sources']:
        path=base/src['path']
        if path.is_symlink() or path.resolve().parent!=base.resolve() or src['id'] in seen or src['access_classification']!='synthetic' or src['authorization_ref']!='bundled-synthetic-only': raise Invalid('Source outside authorized scope')
        seen.add(src['id'])
        if path.stat().st_size>min(src['byte_budget'],65536): raise Invalid('Source budget exceeded')
        with path.open('rb') as f: raw=f.read(min(src['byte_budget'],65536)+1)
        version=hashlib.sha256(raw).hexdigest()
        if len(raw)>min(src['byte_budget'],65536) or version!=src['sha256']: raise Invalid('Source fingerprint changed or budget exceeded: '+src['id'])
        out['sources'].append(dict(id=src['id'],kind=src['kind'],version=version,bytes=len(raw),authorization_ref=src['authorization_ref']))
        text=raw.decode(); kind=src['kind']
        def evidence(locator,value,method):
            e=dict(id=ident('e',src['id'],version,locator),source_id=src['id'],version=version,locator=locator,method=method,access_classification='synthetic',value=value)
            out['evidence'].append(e); return e['id']
        def claim(value,locator,basis):
            if set(value)!={'subject','predicate','object'}: raise Invalid('Invalid source claim')
            eid=evidence(locator,value,kind)
            cid=ident('c',value['subject'],value['predicate'],value['object'],eid)
            out['claims'].append(dict(value,id=cid,evidence_ids=[eid],basis=basis,status='proposed'))
        if kind in ('structured','event'):
            obj=json.loads(text)
            for i,c in enumerate(obj.get('claims',[])): claim(c,f'/claims/{i}','observed')
            for i,pair in enumerate(obj.get('schema_pairs',[])):
                if screen(pair['left'],pair['right']):
                    value=dict(subject=pair['left_id'],predicate='candidate_key_mapping',object=pair['right_id'])
                    eid=evidence(f'/schema_pairs/{i}',dict(pair,signals=signals(pair['left'],pair['right'])),'structured-match')
                    out['claims'].append(dict(value,id=ident('c',value,eid),evidence_ids=[eid],basis='inferred',status='proposed'))
            if 'work' in obj: out['work_definitions'].append(dict(obj['work'],evidence_ids=[evidence('/work',obj['work'],kind)]))
            for group in ('capabilities','events'):
                for i,v in enumerate(obj.get(group,[])): out[group].append(dict(v,evidence_ids=[evidence(f'/{group}/{i}',v,kind)]))
        elif kind=='catalog':
            from .catalog_adapter import claims_from_catalog
            obj=json.loads(text)
            for c,locator in claims_from_catalog(obj): claim(c,locator,'observed')
        elif kind=='document':
            for i,line in enumerate(text.splitlines(),1):
                subject,predicate,value=line.split('\t'); claim(dict(subject=subject,predicate=predicate,object=json.loads(value)),f'line:{i}','observed')
        elif kind=='code':
            tree=ast.parse(text)
            for stmt in tree.body:
                if isinstance(stmt,ast.Assign) and len(stmt.targets)==1 and isinstance(stmt.targets[0],ast.Name) and stmt.targets[0].id=='CLAIMS':
                    for i,c in enumerate(ast.literal_eval(stmt.value)): claim(c,f'line:{stmt.lineno}/item:{i}','inferred')
        else: raise Invalid('Unsupported adapter')
    return out

def validate(batch,truth):
    errors=[]; conflicts=[]; ev={e['id']:e for e in truth['evidence']}; original={c['id']:c for c in truth['claims']}
    ids=[]; groups=collections.defaultdict(list)
    for group in ('evidence','claims','work_definitions','capabilities','events'):
        ids.extend(x['id'] for x in batch[group])
    if len(ids)!=len(set(ids)): errors.append('Duplicate IDs')
    for group in ('evidence','work_definitions','capabilities','events','sources','functional_predicates'):
        if canonical(batch[group])!=canonical(truth[group]): errors.append('Source-backed content changed: '+group)
    if {c['id'] for c in batch['claims']}!=set(original): errors.append('Claim inventory changed')
    for c in batch['claims']:
        ref=original.get(c['id']); immutable={k:v for k,v in c.items() if k not in ('status','review','review_actor')}
        if not ref or immutable!={k:v for k,v in ref.items() if k!='status'}: errors.append('Claim content not grounded: '+c['id'])
        if not c['evidence_ids'] or any(e not in ev for e in c['evidence_ids']): errors.append('Missing evidence: '+c['id'])
        if c['status'] not in ('proposed','approved','rejected'): errors.append('Invalid review state')
        if c['status']!='proposed' and not str(c.get('review','')).strip(): errors.append('Missing review reason')
        if c['status']=='approved' and c['basis']!='observed': errors.append('Inference cannot be certified: '+c['id'])
        if c['status']!='rejected' and c['predicate'] in truth['functional_predicates']: groups[(c['subject'],c['predicate'])].append(c)
    for (s,p),cs in groups.items():
        if len({canonical(c['object']) for c in cs})>1: conflicts.append(dict(subject=s,predicate=p,claim_ids=[c['id'] for c in cs]))
    return dict(errors=errors,conflicts=conflicts,publishable=not errors and not conflicts and any(c['status']=='approved' for c in batch['claims']))

def compare(a,b):
    fields=('source','grain','unit','entity','transform','output','scope','permission','freshness','keys','schema_version','filters','failure','idempotent')
    mismatch=[k for k in fields if k not in a or k not in b or a[k] is None or b[k] is None or a[k]!=b[k]]
    if a.get('permission')!='read' or b.get('permission')!='read': mismatch.append('read-only policy')
    return dict(mismatches=mismatch,classification='Incompatible' if mismatch else 'Contract match; replay and authorization pending',reuse_authorized=False)

def workflow(events):
    by=collections.defaultdict(list)
    for e in events:
        for o in set(e['objects']): by[o].append(e)
    edges=collections.defaultdict(lambda:dict(count=0,objects=set()))
    for o,seq in by.items():
        buckets=collections.defaultdict(list)
        for e in seq: buckets[e['time']].append(e)
        groups=[buckets[k] for k in sorted(buckets)]
        for prev,nxt in zip(groups,groups[1:]):
            for a in prev:
                for b in nxt:
                    v=edges[(a['activity'],b['activity'])];v['count']+=1;v['objects'].add(o)
    return [dict(source=a,target=b,object_transitions=v['count'],objects=sorted(v['objects'])) for (a,b),v in sorted(edges.items())]

class Registry:
    def __init__(self,path,pack):
        self.path=str(path); self.pack=pack; truth=discover(pack)
        with self.connect() as db:
            db.executescript('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, body TEXT NOT NULL); CREATE TABLE IF NOT EXISTS history (revision INTEGER PRIMARY KEY, action TEXT NOT NULL, body TEXT NOT NULL); CREATE TABLE IF NOT EXISTS releases (revision INTEGER PRIMARY KEY, body TEXT NOT NULL); CREATE TABLE IF NOT EXISTS history_actor (revision INTEGER PRIMARY KEY, actor TEXT NOT NULL);')
            db.execute('INSERT OR IGNORE INTO state VALUES(1,0,?)',(canonical(truth),));db.execute('INSERT OR IGNORE INTO history VALUES(0,?,?)',('initialize',canonical(truth)))
            if json.loads(db.execute('SELECT body FROM state').fetchone()[0])['pack']!=pack: raise Invalid('Database belongs to another pack')
    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path,timeout=5)) as db:
            with db:
                yield db
    def _snapshot(self,db):
            rev,body=db.execute('SELECT revision,body FROM state').fetchone(); batch=json.loads(body)
            releases=[dict(revision=r,**json.loads(b)) for r,b in db.execute('SELECT revision,body FROM releases ORDER BY revision DESC')]
            history=[dict(revision=r,action=a,actor=actor) for r,a,actor in db.execute('SELECT h.revision,h.action,ha.actor FROM history h LEFT JOIN history_actor ha ON h.revision=ha.revision ORDER BY h.revision DESC')]
            return rev,batch,releases,history
    def state(self):
        with self.connect() as db:
            db.execute('BEGIN'); snapshot=self._snapshot(db)
        return self._materialize(snapshot)
    def _materialize(self,snapshot):
        rev,batch,releases,history=snapshot
        try: validation=validate(batch,discover(self.pack))
        except (Invalid,OSError,ValueError) as e: validation=dict(errors=[str(e)],conflicts=[],publishable=False)
        caps=batch['capabilities']; comparisons=[dict(left=a['id'],right=b['id'],**compare(a['contract'],b['contract'])) for i,a in enumerate(caps) for b in caps[i+1:]]
        return dict(revision=rev,batch=batch,validation=validation,releases=releases,history=history,workflow=workflow(batch['events']),comparisons=comparisons)
    def change(self,expected,action,*,actor=None,independent_publish=False,**args):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE'); rev,body=db.execute('SELECT revision,body FROM state').fetchone()
            if type(expected)!=int or expected!=rev: raise Conflict('Revision changed; refresh before editing')
            batch=json.loads(body); truth=discover(self.pack)
            if action=='review':
                status=args.get('status'); reason=args.get('reason',''); cid=args.get('claim_id')
                if status not in ('approved','rejected','proposed') or not isinstance(reason,str) or not reason.strip() or len(reason)>1000: raise Invalid('Review decision and reason required')
                claim=next((c for c in batch['claims'] if c['id']==cid),None)
                if claim is None: raise Invalid('Unknown claim')
                claim.update(status=status,review=reason.strip())
                if actor is not None: claim['review_actor']=actor
                else: claim.pop('review_actor',None)
            elif action=='undo':
                target=args.get('target'); row=db.execute('SELECT body FROM history WHERE revision=?',(target,)).fetchone()
                if not row: raise Invalid('Unknown revision')
                batch=json.loads(row[0])
            elif action!='publish': raise Invalid('Unsupported action')
            v=validate(batch,truth)
            if v['errors']: raise Invalid('; '.join(v['errors']))
            if action=='publish':
                if not v['publishable']: raise Invalid('Resolve conflicts and approve at least one grounded claim before publishing')
                approved=[c for c in batch['claims'] if c['status']=='approved']
                if independent_publish and (not actor or any(not c.get('review_actor') or c['review_actor']==actor for c in batch['claims'] if c['status'] in ('approved','rejected'))): raise Invalid('Independent publication requires another identified reviewer for every decision')
                ids={e for c in approved for e in c['evidence_ids']}
                release=dict(pack=self.pack,claims=approved,evidence=[e for e in batch['evidence'] if e['id'] in ids],source_versions={s['id']:s['version'] for s in batch['sources']});release['sha256']=digest(release)
                db.execute('INSERT INTO releases VALUES(?,?)',(rev+1,canonical(release)))
            body=canonical(batch);db.execute('UPDATE state SET revision=?,body=? WHERE id=1',(rev+1,body));db.execute('INSERT INTO history VALUES(?,?,?)',(rev+1,action,body))
            if actor is not None: db.execute('INSERT INTO history_actor VALUES(?,?)',(rev+1,actor))
            snapshot=self._snapshot(db)
        return self._materialize(snapshot)
