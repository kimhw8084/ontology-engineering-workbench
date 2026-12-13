"""Typed, evidence-grounded business interpretation contracts; no executable rule or action.
An approved model is an explicitly reviewed interpretation, not certified observed fact.
"""
import re
from .core import Invalid,canonical,digest
from .tri_source import shape,text,arr

ID=re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,95}\Z')
KINDS={'concept','property','relation','mapping','work','decision','capability'}
TYPES={'string','integer','number','boolean','datetime','object','reference'}

def mid(v):
    if not isinstance(v,str) or not ID.fullmatch(v):raise Invalid('Invalid model ID')
    return v

def model_contract(compiled,items):
    facts={f['id']:f for f in compiled['facts']}; elements={}; evidence={e['id']:e for e in compiled['evidence']}
    columns={f['object']['value']:f for f in facts.values() if f['predicate']=='has_physical_column'}
    for a in arr(items,5000):
        shape(a,('id','kind','label','description','support','spec'))
        i=mid(a['id']);kind=a['kind'];text(a['label'],500);text(a['description'],4000)
        if kind not in KINDS or i in elements:raise Invalid('Duplicate or unknown model element')
        ids=arr(a['support'],64)
        if not ids or any(not isinstance(x,str) or x not in facts for x in ids) or len(set(ids))!=len(ids):raise Invalid('Invalid model support')
        ev=sorted({e for f in ids for e in facts[f]['evidence_ids']})
        if not set(ev)<=evidence.keys():raise Invalid('Missing model evidence')
        elements[i]=dict(a,support=sorted(ids),evidence_ids=ev,basis='interpreted',certified=False)
    def ref(x,kind):
        if mid(x) not in elements or elements[x]['kind'] not in kind:raise Invalid('Unresolved or mistyped model reference')
        return x
    def refs(v,kind):
        a=arr(v,64)
        for x in a:ref(x,kind)
        if len(set(a))!=len(a):raise Invalid('Duplicate model reference')
        return a
    if not elements:raise Invalid('Empty model')
    keys=set()
    for i,a in elements.items():
        k=a['kind'];s=a['spec'];name=a['label'].casefold().strip()
        if k=='concept':
            shape(s,('identity_domain','grain'));text(s['identity_domain']);text(s['grain']);key=(k,name,s['identity_domain'])
        elif k=='property':
            shape(s,('domain','value_type','unit','required'));ref(s['domain'],{'concept'})
            if s['value_type'] not in TYPES or s['value_type']=='reference' or type(s['required'])!=bool:raise Invalid('Invalid property type')
            if s['unit'] is not None:text(s['unit']);
            key=(k,s['domain'],name)
        elif k=='relation':
            shape(s,('domain','range','cardinality'));ref(s['domain'],{'concept'});ref(s['range'],{'concept'})
            if s['cardinality'] not in ('unknown','one_to_one','one_to_many','many_to_one','many_to_many'):raise Invalid('Invalid cardinality')
            key=(k,s['domain'],s['range'],name)
        elif k=='mapping':
            shape(s,('property','physical_column','transform'));ref(s['property'],{'property'})
            col=columns.get(s['physical_column']);
            if not col or col['id'] not in a['support']:raise Invalid('Physical column support missing')
            if s['transform']!='identity_candidate':raise Invalid('Executable transforms not supported')
            key=(k,s['property'],s['physical_column'])
        elif k=='work':
            shape(s,('trigger','inputs','outputs','completion','exceptions'));text(s['trigger'],1000);text(s['completion'],1000);refs(s['inputs'],{'concept','property'});refs(s['outputs'],{'concept','property'})
            for x in arr(s['exceptions'],32):text(x,1000)
            key=(k,name)
        elif k=='decision':
            shape(s,('work','condition','outcome','exceptions','authority'));ref(s['work'],{'work'});text(s['condition'],2000);text(s['outcome'],2000);text(s['authority'],1000)
            for x in arr(s['exceptions'],32):text(x,1000)
            # A ticket or a schema alone is not authoritative policy evidence.
            if not any(facts[x]['predicate']=='document_excerpt' for x in a['support']):raise Invalid('Decision requires document evidence')
            key=(k,s['work'],s['condition'].strip().casefold())
        else:
            shape(s,('work','inputs','outputs','permission','preconditions','exceptions'));ref(s['work'],{'work'});refs(s['inputs'],{'concept','property'});refs(s['outputs'],{'concept','property'});text(s['permission'],1000)
            for f in ('preconditions','exceptions'):
                for x in arr(s[f],32):text(x,1000)
            key=(k,s['work'],name)
        if key in keys:raise Invalid('Conflicting or duplicate semantic definition')
        keys.add(key)
    # Review binds entire graph, not individual labels. Cross-source interpretation remains explicit.
    model=dict(schema_version='1.0',project=compiled['project'],source_digest=compiled['sha256'],elements=[elements[x] for x in sorted(elements)],status='draft_interpretation',execution_authorized=False)
    model['sha256']=digest(model);return model

def verify_model(compiled,model):
    if not isinstance(model,dict):raise Invalid('Missing model')
    raw=[{k:v for k,v in a.items() if k not in ('evidence_ids','basis','certified')} for a in model['elements']]
    expected=model_contract(compiled,raw)
    if canonical(expected)!=canonical(model):raise Invalid('Model integrity failure')
    return expected
