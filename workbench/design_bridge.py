"""Generate a conservative physical-schema design proposal; never assert business ontology equivalence."""
from .core import Invalid,digest

def proposal(batch):
    claims=[c for c in batch['claims'] if c['basis']=='observed' and c['predicate'] in ('physical_table','has_physical_column','declared_type','declared_foreign_key_component') and c['status']!='rejected']
    tables={c['subject']:c for c in claims if c['predicate']=='physical_table'}
    columns={c['subject']:c for c in claims if c['predicate']=='declared_type'}
    def key(kind,value):return kind+'_'+digest(value)[:24]
    def item(id,kind,label,refs,**kw):return dict(id=id,kind=kind,label=label,description='Physical-schema candidate; verify business meaning before certification.',source_claim_ids=sorted({c['id'] for c in refs}),evidence_ids=sorted({e for c in refs for e in c['evidence_ids']}),**kw)
    result=[];unknown=[]
    for table,c in sorted(tables.items()):result.append(item(key('class',table),'class',c['object'],[c]))
    for c in claims:
        if c['predicate']!='has_physical_column' or c['subject'] not in tables or c['object'] not in columns:continue
        col=columns[c['object']];typ=col['object'].upper().strip();range_={'TEXT':'string','INTEGER':'integer','REAL':'decimal','BOOLEAN':'boolean','DATETIME':'dateTime'}.get(typ)
        # SQLite types are declarations, not a validation guarantee. Unknown types require review.
        if not range_:unknown.append(dict(claim_id=col['id'],declared_type=typ));continue
        from urllib.parse import unquote
        label=unquote(c['object'].rsplit(':',1)[-1]);result.append(item(key('property',c['object']),'property',label,[c,col],domain=key('class',c['subject']),range=range_))
    groups={}; declared_groups={}
    for c in batch['claims']:
        if c['predicate']=='declared_foreign_key_component' and c['basis']=='observed':
            v=c['object'];declared_groups.setdefault((c['subject'],v['target_table_id'],v['group']),set()).add(c['id'])
    for c in claims:
        if c['predicate']=='declared_foreign_key_component':
            v=c['object'];target=v['target_table_id']
            if c['subject'] in tables and target in tables:groups.setdefault((c['subject'],target,v['group']),[]).append(c)
    for (source,target,group),refs in sorted(groups.items()):
        # A subset of a composite foreign key is not a relationship contract.
        if {c['id'] for c in refs}!=declared_groups[(source,target,group)]:continue
        if sorted(c['object']['position'] for c in refs)!=list(range(len(refs))):continue
        if any(c['object']['target_column'] is None for c in refs):continue
        result.append(item(key('relation',[source,target,group]),'relation',tables[source]['object']+' → '+tables[target]['object']+' (declared FK '+str(group)+')',refs,domain=key('class',source),range=key('class',target)))
    return dict(elements=result,unmapped_types=unknown,source_versions={s['id']:s['version'] for s in batch['sources']})

def ntriples(project,model):
    """OWL-shaped design export. No fact/evidence certification; no external context loading."""
    import json
    from urllib.parse import quote
    base='urn:oe:design:'+quote(project,safe='')+':'
    rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#';rdfs='http://www.w3.org/2000/01/rdf-schema#';owl='http://www.w3.org/2002/07/owl#';xsd='http://www.w3.org/2001/XMLSchema#'
    def iri(s):return '<'+s+'>'
    def lit(s):return json.dumps(s,ensure_ascii=False)
    lines=[]
    def add(s,p,o):lines.append(f'{iri(s)} {iri(p)} {o} .')
    add(base+'__model__',rdf+'type',iri(owl+'Ontology'));add(base+'__model__',rdfs+'comment',lit('DESIGN ONLY: not a certified ontology or source fact release.'))
    for e in model['elements']:
        s=base+quote(e['id'],safe='');k=e['kind'];add(s,rdf+'type',iri(owl+{'class':'Class','property':'DatatypeProperty','relation':'ObjectProperty'}[k]));add(s,rdfs+'label',lit(e['label']))
        if e.get('description'):add(s,rdfs+'comment',lit(e['description']))
        if k!='class':
            add(s,rdfs+'domain',iri(base+quote(e['domain'],safe='')));add(s,rdfs+'range',iri((xsd if k=='property' else base)+quote(e['range'],safe='')))
    return '\n'.join(sorted(lines))+'\n'
