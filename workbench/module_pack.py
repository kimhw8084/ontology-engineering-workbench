"""Deterministic physical draft modules, pinned to one source snapshot.
Not a federated publication or a business ontology; intermodule edges remain review obligations.
"""
from collections import defaultdict
from .construction import plan
from .core import Invalid,digest,canonical
from .model_seed import seed
from .model_contract import model_contract


def build(compiled,*,batch_size=64):
    p=plan(compiled,batch_size=batch_size);records={x['id']:x for x in compiled['records']};evidence={x['id']:x for x in compiled['evidence']};groups=defaultdict(list);evgroups=defaultdict(list)
    # Facts are routed by the source records of every supporting evidence item. Single-source
    # facts can be projected in O(n); multi-source facts require all owners in the same module.
    for e in evidence.values():evgroups[e['source_id']].append(e)
    multi=[]
    for f in compiled['facts']:
        owners={evidence[x]['source_id'] for x in f['evidence_ids']}
        if len(owners)==1:groups[next(iter(owners))].append(f)
        else:multi.append((owners,f))
    modules=[];owner={}
    def emit(ids):
        selected=set(ids);facts=[f for i in ids for f in groups[i]]+[f for owners,f in multi if owners<=selected]
        # This is an internal projection, not a separately authenticated source snapshot.
        sub=dict(project=compiled['project'],sha256=compiled['sha256'],records=[records[i] for i in ids],facts=facts,evidence=[e for i in ids for e in evgroups[i]])
        try:items=seed(sub,ids)
        except Invalid:
            if len(ids)==1:raise
            middle=len(ids)//2;emit(ids[:middle]);emit(ids[middle:]);return
        m=model_contract(sub,items) if items else None
        i='module_'+digest([compiled['project'],ids])[:24];module=dict(id=i,record_ids=ids,model=m,status='draft_only');module['sha256']=digest(module);modules.append(module)
        for rid in ids:owner[rid]=i
    for ids in p['batches']:emit(ids)
    bridges=[]
    for f in compiled['facts']:
        if f['predicate'] not in ('declared_foreign_key','recorded_reference','document_parent'):continue
        a,b=f['subject']['value'],f['object']['value']
        if isinstance(a,str) and isinstance(b,str) and a in owner and b in owner and owner[a]!=owner[b]:bridges.append(dict(fact_id=f['id'],predicate=f['predicate'],left_record=a,right_record=b,left_module=owner[a],right_module=owner[b],evidence_ids=f['evidence_ids'],status='requires_cross_module_review'))
    multi_obligations=[dict(fact_id=f['id'],record_ids=sorted(owners),module_ids=sorted({owner[i] for i in owners}),status='requires_cross_module_review') for owners,f in multi if len({owner[i] for i in owners})>1]
    pack=dict(cross_module_support=sorted(multi_obligations,key=lambda x:x['fact_id']),schema_version='1.0',project=compiled['project'],source_digest=compiled['sha256'],batch_size=batch_size,modules=modules,bridges=sorted(bridges,key=lambda x:x['fact_id']),unresolved_sources=compiled['unresolved'],record_count=len(owner),model_element_count=sum(len(x['model']['elements']) for x in modules if x['model']),status='physical_draft_modules_only',approval_granted=False,execution_authorized=False,complete_semantics=False)
    pack['sha256']=digest(pack);return pack


def verify(compiled,pack):
    if not isinstance(pack,dict) or pack.get('source_digest')!=compiled['sha256']:raise Invalid('Module source pin mismatch')
    expected=build(compiled,batch_size=pack.get('batch_size'))
    if canonical(expected)!=canonical(pack):raise Invalid('Module pack integrity failure')
    return expected
