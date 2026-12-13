"""Independent bounded check of generated schema constraints on a local RDF graph.
Not OWL entailment or a general SHACL engine. No arbitrary shapes, URLs, or file loading.
"""
from .core import Invalid
from .model_rdf import resource


def validate(approved,graph):
    if approved.get('status')!='reviewed_interpretation':raise Invalid('Reviewed model required')
    try:
        from rdflib import Graph,URIRef,Literal,RDF,XSD
    except ImportError as e:raise Invalid('Optional approved RDFLib required') from e
    if not isinstance(graph,Graph) or len(graph)>100000:raise Invalid('Trusted bounded graph required')
    m=approved['model'];project=m['project'];issues=[];limitations=[];checks=0
    def node(i):return URIRef(resource(project,i))
    def issue(a,subject,code):
        if len(issues)>=10000:raise Invalid('Violation report budget exceeded')
        issues.append(dict(element_id=a['id'],focus_node=str(subject),code=code))
    def count():
        nonlocal checks
        checks+=1
        if checks>1000000:raise Invalid('Validation operation budget exceeded')
    types={'string':XSD.string,'integer':XSD.integer,'boolean':XSD.boolean,'datetime':XSD.dateTime}
    for a in m['elements']:
        k=a['kind'];s=a['spec'];pred=node(a['id'])
        if k not in ('property','relation'):continue
        for subj in graph.subjects(RDF.type,node(s['domain']),unique=True):
            count();values=list(graph.objects(subj,pred))
            if k=='property':
                if s['required'] and not values:issue(a,subj,'MIN_COUNT')
                dt=types.get(s['value_type'])
                if dt:
                    for v in values:
                        count()
                        if not isinstance(v,Literal) or (v.datatype or (XSD.string if v.language is None else None))!=dt or v.ill_typed is True:issue(a,subj,'DATATYPE')
            else:
                if s['cardinality'] in ('one_to_one','many_to_one') and len(values)>1:issue(a,subj,'MAX_COUNT')
                for v in values:
                    count()
                    if (v,RDF.type,node(s['range'])) not in graph:issue(a,subj,'RANGE_CLASS')
        if k=='relation' and s['cardinality'] in ('one_to_one','one_to_many'):
            for obj in graph.subjects(RDF.type,node(s['range']),unique=True):
                count()
                if len(set(graph.subjects(pred,obj)))>1:issue(a,obj,'INVERSE_MAX_COUNT')
        if k=='property' and s['value_type'] not in types:limitations.append(dict(element_id=a['id'],reason='datatype_not_projected'))
    return dict(status='explicit_type_constraint_subset',conforms=not issues,issues=sorted(issues,key=lambda x:(x['element_id'],x['focus_node'],x['code'])),limitations=limitations,checks=checks,release_sha256=approved['release_sha256'],semantic_truth_certified=False,full_shacl=False,execution_authorized=False)
