"""Deterministic diagnostics, not business truth or a general OWL reasoner."""
from collections import defaultdict
from .model_contract import verify_model
from .mapped_snapshot import TYPES
from .core import Invalid


def diagnose(compiled,model):
    m=verify_model(compiled,model);elements={a['id']:a for a in m['elements']};meta=defaultdict(dict)
    for f in compiled['facts']:
        if f['predicate'] in ('declared_type','declared_unit','declared_nullable'):
            meta[f['subject']['value']][f['predicate']]=f
    mappings=defaultdict(list);diagnostics=[]
    def add(code,level,ids,support=()):
        diagnostics.append(dict(code=code,severity=level,element_ids=sorted(ids),support_fact_ids=sorted(set(support))))
    for a in elements.values():
        s=a['spec'];k=a['kind']
        if k=='mapping':
            p=elements[s['property']];mappings[p['id']].append(a['id']);ps=p['spec'];f=meta[s['physical_column']];t=f.get('declared_type');u=f.get('declared_unit');n=f.get('declared_nullable');ids=[p['id'],a['id']];supported=set(p['support']+a['support']);proof=[x['id'] for x in (t,u,n) if x]
            if not t or ps['value_type'] not in TYPES or t['object']['value'].upper() not in set().union(*TYPES.values()):add('TYPE_UNVERIFIED','review',ids,proof)
            elif t['object']['value'].upper() not in TYPES[ps['value_type']]:add('PHYSICAL_TYPE_MISMATCH','error',ids,proof)
            if u and ps['unit']!=u['object']['value']:add('DECLARED_UNIT_MISMATCH','error',ids,proof)
            elif not u and ps['unit'] is not None:add('UNIT_UNVERIFIED','review',ids,proof)
            if n and n['object']['value'] is True and ps['required']:add('REQUIRED_VS_NULLABLE','review',ids,proof)
            if not set(proof)<=supported:add('MAPPING_METADATA_NOT_CITED','review',ids,proof)
        if k=='concept' and 'unknown' in s['grain'].casefold():add('GRAIN_UNRESOLVED','review',[a['id']],a['support'])
        if k=='relation' and s['cardinality']=='unknown':add('CARDINALITY_UNRESOLVED','review',[a['id']],a['support'])
        if k=='decision':add('DECISION_AUTHORITY_REQUIRES_HUMAN','review',[a['id']],a['support'])
    for i,ids in mappings.items():
        if len(ids)>1:add('AMBIGUOUS_PROPERTY_MAPPING','review',[i]+ids)
    diagnostics.sort(key=lambda d:(d['severity'],d['code'],d['element_ids']))
    return dict(status='diagnostic_only',source_digest=compiled['sha256'],model_sha256=m['sha256'],diagnostics=diagnostics,errors=sum(d['severity']=='error' for d in diagnostics),review_count=sum(d['severity']=='review' for d in diagnostics),semantic_truth_certified=False)
