"""Lossless approved-claim projection and bounded read-only semantic query.
No inferred identity, free SQL, arbitrary graph traversal, or model certification.
"""
from .core import canonical,digest,Invalid
import re

# Only a predicate with an explicit, known reference contract is traversable.
REFERENCE_PREDICATES=frozenset({'has_physical_column'})
MAX_FACTS=1500000
MAX_STEPS=4
MAX_ROWS=1000
MAX_WORK=100000
VAR=re.compile(r'\?[A-Za-z][A-Za-z0-9_]{0,31}\Z')

def typed(value,reference=False):
    if reference:
        if not isinstance(value,str) or not value:raise Invalid('Invalid reference')
        return {'kind':'reference','value':value}
    kind={str:'string',bool:'boolean',int:'integer',float:'number',dict:'object',list:'array',type(None):'null'}.get(type(value))
    if kind is None:raise Invalid('Unsupported JSON value')
    canonical(value)
    return {'kind':kind,'value':value}

def project_ir(project,view):
    if view['status']!='available':return dict(status='unavailable',reason=view['reason'],ir=None)
    rel=view['release']
    if len(rel['claims'])>MAX_FACTS:raise Invalid('IR fact budget exceeded')
    facts=[]
    for c in rel['claims']:
        facts.append(dict(id=c['id'],subject=typed(c['subject'],True),predicate=c['predicate'],object=typed(c['object'],c['predicate'] in REFERENCE_PREDICATES),evidence_ids=sorted(c['evidence_ids']),basis=c['basis'],review_actor=c['review_actor']))
    ir=dict(schema_version='1.0',project=project,pack=rel['pack'],release_revision=rel['revision'],release_sha256=rel['sha256'],facts=sorted(facts,key=lambda f:f['id']),source_versions=rel['source_versions'],evidence=rel['evidence'])
    ir['sha256']=digest(ir)
    return dict(status='available',reason=None,ir=ir)

def _term(t,subject=False):
    if isinstance(t,str) and VAR.fullmatch(t):return t
    if not isinstance(t,dict) or set(t)!={'kind','value'}:raise Invalid('Expected variable or typed term')
    if subject and t['kind']!='reference':raise Invalid('Subject must be reference')
    if t['kind'] not in ('reference','string','boolean','integer','number','object','array','null'):raise Invalid('Unknown term kind')
    if typed(t['value'],t['kind']=='reference')!=t or len(canonical(t))>2048:raise Invalid('Invalid typed term')
    return t

def validate_query(patterns,limit=50):
    if type(limit)!=int or not 1<=limit<=100:raise Invalid('Invalid result limit')
    if not isinstance(patterns,list) or not 1<=len(patterns)<=MAX_STEPS:raise Invalid('Invalid pattern count')
    checked=[]; prior=set()
    for p in patterns:
        if not isinstance(p,dict) or set(p)!={'subject','predicate','object'}:raise Invalid('Invalid pattern shape')
        s,o=_term(p['subject'],True),_term(p['object']);pred=p['predicate']
        if not isinstance(pred,str) or not 1<=len(pred)<=200 or pred.startswith('?'):raise Invalid('Exact predicate required')
        vs={x for x in (s,o) if isinstance(x,str)}
        if checked and not prior&vs:raise Invalid('Disconnected patterns not permitted')
        prior|=vs;checked.append((s,pred,o))
    return checked

def build_query_index(ir):
    # Exact typed indexes eliminate scans of unrelated physical assets. Building the
    # index is bounded by the normalized compiler fact cap, not per-match work.
    if len(ir['facts'])>1500000:raise Invalid('Query index budget exceeded')
    by={};subjects={};objects={};evidence_by_id={};evidence_ordered=True;previous_evidence_id=None
    for f in ir['facts']:
        p=f['predicate'];by.setdefault(p,[]).append(f)
        subjects.setdefault((p,canonical(f['subject'])),[]).append(f)
        objects.setdefault((p,canonical(f['object'])),[]).append(f)
    for evidence in ir['evidence']:
        evidence_id=evidence['id'];evidence_by_id[evidence_id]=evidence
        if previous_evidence_id is not None and evidence_id<previous_evidence_id:evidence_ordered=False
        previous_evidence_id=evidence_id
    return dict(by_predicate=by,by_subject=subjects,by_object=objects,
                evidence_by_id=evidence_by_id,evidence_ordered_by_id=evidence_ordered)

def _query_indexed(ir,index,checked,limit):
    rows=[({},set(),set())];work=0
    for s,p,o in checked:
        new=[]
        for bindings,claims,evidence in rows:
            sv=bindings.get(s) if isinstance(s,str) else s;ov=bindings.get(o) if isinstance(o,str) else o
            candidates=[index['by_predicate'].get(p,[])]
            if sv is not None:candidates.append(index['by_subject'].get((p,canonical(sv)),[]))
            if ov is not None:candidates.append(index['by_object'].get((p,canonical(ov)),[]))
            for f in min(candidates,key=len):
                work+=1
                if work>MAX_WORK:raise Invalid('Query work budget exceeded')
                b=dict(bindings);valid=True
                for term,value in ((s,f['subject']),(o,f['object'])):
                    if isinstance(term,str):
                        if term in b and canonical(b[term])!=canonical(value):valid=False;break
                        b[term]=value
                    elif canonical(term)!=canonical(value):valid=False;break
                if valid:
                    new.append((b,claims|{f['id']},evidence|set(f['evidence_ids'])))
                    if len(new)>MAX_ROWS:raise Invalid('Intermediate result budget exceeded; narrow query')
        rows=new
    # Deduplicate bindings while preserving every supporting proof.
    merged={}
    for b,c,e in rows:
        k=canonical(b)
        if k not in merged:merged[k]=(b,set(),set())
        merged[k][1].update(c);merged[k][2].update(e)
    results=[dict(bindings=b,claim_ids=sorted(c),evidence_ids=sorted(e)) for b,c,e in (merged[k] for k in sorted(merged))]
    selected=results[:limit];ids={i for r in selected for i in r['evidence_ids']}
    if index.get('evidence_ordered_by_id'):
        evidence=[index['evidence_by_id'][i] for i in sorted(ids) if i in index['evidence_by_id']]
    else:evidence=[e for e in ir['evidence'] if e['id'] in ids]
    return dict(status='answered' if selected else 'no_match_in_published_model',reason=None,release_revision=ir['release_revision'],release_sha256=ir['release_sha256'],rows=selected,total=len(results),truncated=len(results)>limit,evidence=evidence,semantics='positive_matches_only_not_closed_world')

def query_indexed(ir,index,patterns,limit=50):
    return _query_indexed(ir,index,validate_query(patterns,limit),limit)

def query(ir,patterns,limit=50):
    checked=validate_query(patterns,limit)
    return _query_indexed(ir,build_query_index(ir),checked,limit)
