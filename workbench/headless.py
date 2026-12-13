"""V4 synthetic service boundary. No browser, external calls, arbitrary queries, or production auth.
Principal is supplied ONLY by a trusted transport. Per-project registry, static synthetic membership.
The old loopback demo is NOT this service's security boundary.
"""
import pathlib, re
from .core import Registry, Invalid, canonical, digest, discover, compare
from .studio import Studio, Denied, ID, ROLES
from .questions import answer, QUESTIONS
from .design_bridge import proposal, ntriples
from .active_release import read_active
from .semantic_ir import project_ir, query, validate_query

# Exact allowed keys and minimum role; no generic method dispatch or caller-supplied adapters.
OPERATIONS={
 'release.read':('viewer',(),()),
 'semantic.ir':('viewer',(),()),
 'semantic.query':('viewer',('patterns',),('limit',)),
 'claims.search':('viewer',(),('subject','predicate','offset','limit')),
 'questions.answer':('viewer',('question','subject'),()),
 'source.inventory':('author',(),()),
 'draft.claims':('author',(),('offset','limit')),
 'draft.evidence':('author',('claim_id',),()),
 'draft.history':('reviewer',(),('offset','limit')),
 'draft.review':('reviewer',('expected','claim_id','status','reason'),()),
 'draft.restore':('admin',('expected','target'),()),
 'release.publish':('admin',('expected',),()),
 'model.read':('author',(),()),
 'model.generate':('author',('expected',),()),
 'model.upsert':('author',('expected','element'),()),
 'model.delete':('author',('expected','element'),()),
 'model.review':('reviewer',('expected','reason'),()),
 'model.export':('author',(),()),
 'capabilities.compare':('author',('left','right'),()),
 'work.transitions':('author',(),()),
}

def release_view(state):
    """Conservative serving: any draft mutation requires re-publication. Never serve stale facts.
    Does not treat SHA256 as a signature or authenticate a malicious storage administrator.
    """
    def fail(reason):return {'status':'unavailable','reason':reason,'revision':state['revision'],'release':None}
    if state['validation']['errors'] or state['validation']['conflicts']:return fail('source_or_conflict_validation_failed')
    if not state['releases']:return fail('no_published_release')
    rel=state['releases'][0]
    if rel['revision']!=state['revision']:return fail('draft_changed_republication_required')
    body={k:v for k,v in rel.items() if k not in ('sha256','revision')}
    if digest(body)!=rel['sha256']:return fail('invalid_release_digest')
    batch=state['batch'];approved=[c for c in batch['claims'] if c['status']=='approved']; ids={e for c in approved for e in c['evidence_ids']}
    expected=dict(pack=batch['pack'],claims=approved,evidence=[e for e in batch['evidence'] if e['id'] in ids],source_versions={s['id']:s['version'] for s in batch['sources']})
    if canonical(body)!=canonical(expected):return fail('release_not_current_grounded_snapshot')
    publication=next((h for h in state['history'] if h['revision']==rel['revision'] and h['action']=='publish'),{})
    actor=publication.get('actor')
    if not actor or any(not c.get('review_actor') or c['review_actor']==actor for c in batch['claims'] if c['status'] in ('approved','rejected')):return fail('independent_publication_not_verified')
    return {'status':'available','reason':None,'revision':state['revision'],'release':rel}

def page(items,p):
    start=p.get('offset',0);limit=p.get('limit',50)
    if type(start)!=int or type(limit)!=int or not 0<=start<=1000000 or not 1<=limit<=100:raise Invalid('Invalid pagination')
    return {'items':items[start:start+limit],'total':len(items),'next_offset':start+limit if start+limit<len(items) else None}

class Service:
    def __init__(self,root,projects):
        self.root=pathlib.Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.projects={};self.studio=Studio(self.root/'models.sqlite')
        for project,spec in projects.items():
            if not isinstance(project,str) or not ID.fullmatch(project) or set(spec)!={'pack','members'}:raise Invalid('Invalid trusted project config')
            members=spec['members'];pack=spec['pack'];discover(pack)
            if not members or 'admin' not in members.values() or any(not ID.fullmatch(p) or r not in ROLES for p,r in members.items()):raise Invalid('Invalid trusted members')
            # Existing membership must exactly match trusted config; no silent privilege changes.
            with self.studio.db() as db:existing=dict(db.execute('SELECT principal,role FROM members WHERE project=?',(project,)))
            if existing and existing!=members:raise Invalid('Membership mismatch; explicit migration required')
            if not existing:self.studio.provision(project,members)
            self.projects[project]=(Registry(self.root/(project+'.registry.sqlite'),pack),dict(members))
    def call(self,principal,project,operation,payload):
        if not isinstance(principal,str) or project not in self.projects or principal not in self.projects[project][1]:raise Denied('Project access denied')
        reg,members=self.projects[project]
        if operation not in OPERATIONS:raise Invalid('Unknown operation')
        role,required,optional=OPERATIONS[operation]
        if ROLES[members[principal]]<ROLES[role]:raise Denied('Operation access denied')
        if not isinstance(payload,dict) or not set(required)<=set(payload) or set(payload)-set(required)-set(optional):raise Invalid('Invalid operation payload')
        p=payload
        if 'offset' in p or 'limit' in p:page([],p)
        if 'expected' in p and (type(p['expected'])!=int or p['expected']<0):raise Invalid('Invalid revision')
        for k in ('claim_id','subject','predicate','question','left','right','status','reason'):
            if k in p and (not isinstance(p[k],str) or not p[k].strip() or len(p[k])>(1000 if k=='reason' else 200)):raise Invalid('Invalid '+k)
        if operation in ('release.read','claims.search','questions.answer','semantic.ir','semantic.query'):
            v=read_active(reg,release_view)
            if operation=='semantic.ir':return project_ir(project,v)
            if operation=='semantic.query':
                validate_query(p['patterns'],p.get('limit',50))
                ir=project_ir(project,v)
                if ir['status']!='available':return dict(status='unavailable',reason=ir['reason'],rows=[],evidence=[])
                return query(ir['ir'],p['patterns'],p.get('limit',50))
            if operation=='release.read':return v
            if operation=='questions.answer':
                if p['question'] not in QUESTIONS:raise Invalid('Unsupported question')
                if v['status']!='available':return dict(status='abstain',reason=v['reason'],answers=[],evidence=[],revision=v['revision'])
                rel=v['release']; published=dict(claims=rel['claims'],evidence=rel['evidence'],sources=[dict(id=k,version=x) for k,x in rel['source_versions'].items()])
                return answer(dict(revision=v['revision'],validation={'errors':[]},batch=published,releases=[rel]),p['question'],p['subject'])
            if v['status']!='available':return dict(status='unavailable',reason=v['reason'],items=[],total=0,next_offset=None)
            cs=[c for c in v['release']['claims'] if all(c[k]==p[k] for k in ('subject','predicate') if k in p)]
            result=page(cs,p);ids={i for c in result['items'] for i in c['evidence_ids']}
            return dict(status='available',release_revision=v['release']['revision'],evidence=[e for e in v['release']['evidence'] if e['id'] in ids],**result)
        if operation=='source.inventory':
            s=reg.state();return dict(sources=s['batch']['sources'],validation=s['validation'],revision=s['revision'])
        if operation=='draft.claims':
            s=reg.state();return dict(revision=s['revision'],validation=s['validation'],**page(s['batch']['claims'],p))
        if operation=='draft.evidence':
            s=reg.state()
            if s['validation']['errors']:raise Invalid('Source validation failed')
            claim=next((c for c in s['batch']['claims'] if c['id']==p['claim_id']),None)
            if claim is None:raise Invalid('Unknown claim')
            return dict(revision=s['revision'],claim=claim,evidence=[e for e in s['batch']['evidence'] if e['id'] in claim['evidence_ids']])
        if operation=='draft.history':
            s=reg.state();return dict(revision=s['revision'],**page(s['history'],p))
        if operation=='draft.review':
            s=reg.change(p['expected'],'review',actor=principal,claim_id=p['claim_id'],status=p['status'],reason=p['reason']);return dict(revision=s['revision'],validation=s['validation'])
        if operation=='draft.restore':
            if type(p['target'])!=int or p['target']<0:raise Invalid('Invalid restore revision')
            s=reg.change(p['expected'],'undo',actor=principal,target=p['target']);return dict(revision=s['revision'],validation=s['validation'])
        if operation=='release.publish':
            s=reg.change(p['expected'],'publish',actor=principal,independent_publish=True);return release_view(s)
        if operation=='model.read':return self.studio.read(project,principal)
        if operation=='model.export':
            s=self.studio.read(project,principal);return dict(revision=s['revision'],status='design_only_not_certified',format='application/n-triples',content=ntriples(project,s['model']))
        if operation.startswith('model.'):
            action={'model.generate':'generate','model.upsert':'upsert','model.delete':'delete','model.review':'review_design'}[operation]
            if action=='generate':
                s=reg.state()
                if s['validation']['errors']:raise Invalid('Source validation failed')
                return self.studio.change(project,principal,p['expected'],action,generated=proposal(s['batch']))
            return self.studio.change(project,principal,p['expected'],action,**{k:v for k,v in p.items() if k!='expected'})
        s=reg.state()
        if s['validation']['errors']:raise Invalid('Source validation failed')
        if operation=='work.transitions':return dict(status='observed_transitions_not_causal',transitions=s['workflow'])
        if operation=='capabilities.compare':
            caps={c['id']:c for c in s['batch']['capabilities']}
            if p['left'] not in caps or p['right'] not in caps or p['left']==p['right']:raise Invalid('Unknown or identical capabilities')
            return dict(left=p['left'],right=p['right'],evidence_ids=sorted(set(caps[p['left']]['evidence_ids']+caps[p['right']]['evidence_ids'])),**compare(caps[p['left']]['contract'],caps[p['right']]['contract']))
        raise Invalid('Unknown operation')
