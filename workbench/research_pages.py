"""Assemble approved source pages offline; no live tool calls or deletion inference.
Completeness is a collector attestation, never proven by a page count alone.
"""
from .core import Invalid,canonical,digest
from .tri_source import validate_grant,shape,arr,text,scope_key,compile_export

def assemble(grant,pages):
    grants=validate_grant(grant);groups={};seen={};total=0;size=0
    for p in arr(pages,20000):
        shape(p,('project','kind','instance','scope','run_id','index','previous_sha256','terminal','coverage','records','sha256'))
        key=scope_key(p)
        if p['project']!=grant['project'] or key not in grants:raise Invalid('Page scope denied')
        text(p['run_id']);i=p['index'];prev=p['previous_sha256']
        if type(i)!=int or i<0 or type(p['terminal'])!=bool or p['coverage'] not in ('complete','partial','unknown'):raise Invalid('Invalid page envelope')
        if (not p['terminal'] and p['coverage']!='unknown') or (i==0 and prev is not None):raise Invalid('Premature completeness')
        body={k:v for k,v in p.items() if k!='sha256'}
        if digest(body)!=p['sha256']:raise Invalid('Page integrity mismatch')
        size+=len(canonical(p).encode());total+=len(arr(p['records'],grant['max_records']))
        if size>grant['max_bytes'] or total>grant['max_records']:raise Invalid('Aggregate page budget exceeded')
        if (key,i) in seen:raise Invalid('Duplicate page')
        seen[key,i]=p['sha256'];groups.setdefault(key,[]).append(p)
    scopes=[];report=[]
    for key,seq in sorted(groups.items()):
        seq.sort(key=lambda x:x['index']);last=None;records=[];run=seq[0]['run_id']
        for i,p in enumerate(seq):
            if p['index']!=i or p['previous_sha256']!=last or p['run_id']!=run or (p['terminal'] and i!=len(seq)-1):raise Invalid('Broken or mixed page chain')
            last=p['sha256'];records.extend(p['records'])
        lastpage=seq[-1];coverage=lastpage['coverage'] if lastpage['terminal'] else 'partial'
        scopes.append(dict(zip(('kind','instance','scope'),key),coverage=coverage,records=records));report.append(dict(scope=list(key),run_id=run,pages=len(seq),last_sha256=last,coverage=coverage,completeness_independently_verified=False))
    export=dict(schema_version='1.0',project=grant['project'],scopes=scopes)
    compiled=compile_export(export,grant)
    return dict(export=export,compiled=compiled,report=report)
