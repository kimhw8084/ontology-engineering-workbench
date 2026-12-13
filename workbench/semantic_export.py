"""Reviewed schema -> OWL declarations and SHACL 1.0 subset, no instance assertions.
Only generated triples; no arbitrary RDF import, external fetching, entailment or execution.
"""
from .core import Invalid
from .model_rdf import resource


def schema_graphs(approved):
    if approved.get('status')!='reviewed_interpretation':raise Invalid('Reviewed model required')
    try:
        from rdflib import Graph,URIRef,Literal,Namespace,RDF,RDFS,OWL,XSD,BNode
    except ImportError as e:raise Invalid('Optional approved RDFLib required') from e
    SH=Namespace('http://www.w3.org/ns/shacl#');OE=Namespace('urn:oe:vocab:');m=approved['model'];project=m['project'];g=Graph();sh=Graph();notes=[]
    def node(i):return URIRef(resource(project,i))
    def shape_node(i):return URIRef(resource(project,i)+':shape')
    datatypes={'string':XSD.string,'integer':XSD.integer,'boolean':XSD.boolean,'datetime':XSD.dateTime}
    for a in m['elements']:
        n=node(a['id']);s=a['spec'];k=a['kind']
        if k not in ('concept','property','relation'):continue
        g.add((n,RDFS.label,Literal(a['label'])));g.add((n,OE.basis,Literal('reviewed_interpretation')));g.add((n,OE.releaseDigest,Literal(approved['release_sha256'])))
        for e in a['evidence_ids']:g.add((n,OE.evidence,URIRef('urn:oe:evidence:'+e)))
        if k=='concept':g.add((n,RDF.type,OWL.Class));continue
        g.add((n,RDF.type,OWL.DatatypeProperty if k=='property' else OWL.ObjectProperty));g.add((n,RDFS.domain,node(s['domain'])))
        sn=shape_node(a['id']);sh.add((sn,RDF.type,SH.PropertyShape));sh.add((sn,SH.targetClass,node(s['domain'])));sh.add((sn,SH.path,n))
        if k=='property':
            if s['value_type'] in datatypes:
                dt=datatypes[s['value_type']];g.add((n,RDFS.range,dt));sh.add((sn,SH.datatype,dt))
            else:notes.append(dict(element_id=a['id'],reason='No lossless single RDF datatype for '+s['value_type']))
            if s['required']:sh.add((sn,SH.minCount,Literal(1)))
            # No maxCount: property contract does not state multiplicity.
        else:
            g.add((n,RDFS.range,node(s['range'])));sh.add((sn,SH['class'],node(s['range'])))
            if s['cardinality'] in ('one_to_one','many_to_one'):sh.add((sn,SH.maxCount,Literal(1)))
            if s['cardinality'] in ('one_to_one','one_to_many'):
                # Inverse multiplicity: each range object has at most one source.
                inv=URIRef(str(sn)+':inverse');path=BNode('inverse_'+__import__('hashlib').sha256(str(sn).encode()).hexdigest()[:32]);sh.add((inv,RDF.type,SH.PropertyShape));sh.add((inv,SH.targetClass,node(s['range'])));sh.add((inv,SH.path,path));sh.add((path,SH.inversePath,n));sh.add((inv,SH.maxCount,Literal(1)))
    return g,sh,notes


def export(approved):
    g,s,n=schema_graphs(approved)
    def nt(graph):return '\n'.join(sorted(x for x in graph.serialize(format='nt').splitlines() if x.strip()))+'\n'
    return dict(status='reviewed_schema_projection',release_sha256=approved['release_sha256'],owl_ntriples=nt(g),shacl_ntriples=nt(s),limitations=n,instance_truth_certified=False,execution_authorized=False)


def validate_instances(approved,graph):
    """Validate asserted facts and report separately capped OWL-RL entailments."""
    g,s,notes=schema_graphs(approved)
    try:
        from pyshacl import validate
        from rdflib import Graph
    except ImportError as e:raise Invalid('Optional approved pySHACL required; validation not performed') from e
    if not isinstance(graph,Graph) or len(graph)>100000:raise Invalid('Trusted bounded instance graph required')
    conforms,report,_=validate(graph,shacl_graph=s,ont_graph=None,inference='none',do_owl_imports=False,advanced=False,js=False,meta_shacl=False)

    reasoning={'status':'unavailable','input_triples':len(graph),'expanded_triples':None,
               'inferred_triples':None,'conforms':None,'report_triples':0,
               'schema_and_data_input_triples':None,
               'profile':'OWL-2-RL','limits':{'input_triples':5000,'working_triples':25000}}
    if len(graph)>reasoning['limits']['input_triples']:
        reasoning['status']='abstained_input_limit'
    else:
        class _ReasoningLimit(Exception):
            pass

        class _CappedGraph(Graph):
            def __init__(self,limit):
                super().__init__();self.limit=limit
            def add(self,triple):
                if triple not in self and len(self)>=self.limit:raise _ReasoningLimit
                return super().add(triple)

        try:
            from owlrl import DeductiveClosure, OWLRL_Semantics
            working=_CappedGraph(reasoning['limits']['working_triples'])
            for triple in g:working.add(triple)
            for triple in graph:working.add(triple)
            input_count=len(working)
            try:
                DeductiveClosure(OWLRL_Semantics,axiomatic_triples=False,datatype_axioms=False).expand(working)
            except _ReasoningLimit:
                reasoning['status']='abstained_output_limit'
            else:
                entailed=Graph()
                for triple in working:
                    if triple not in g:entailed.add(triple)
                inferred_conforms,inferred_report,_=validate(
                    entailed,shacl_graph=s,ont_graph=None,inference='none',do_owl_imports=False,
                    advanced=False,js=False,meta_shacl=False)
                reasoning.update(status='evaluated',expanded_triples=len(working),
                                 inferred_triples=max(0,len(entailed)-len(graph)),
                                 conforms=bool(inferred_conforms),report_triples=len(inferred_report),
                                 schema_and_data_input_triples=input_count)
        except ImportError:
            reasoning['status']='unavailable_engine'
        except Exception:
            reasoning['status']='failed_closed'

    limitations=list(notes)+[
        'Asserted-data SHACL results and OWL-RL entailment results are reported separately.',
        'OWL-RL runs only over the authorized in-memory snapshot and generated reviewed schema, with 5000 input and 25000 working-triple limits.',
        'No remote imports, JavaScript constraints, SHACL Advanced Features, or source-supplied instructions are executed.',
        'Entailed results are review evidence only; they never certify semantic truth or authorize execution.',
    ]
    return dict(status='shacl_subset_validation',conforms=bool(conforms),report_triples=len(report),
                owlrl=reasoning,limitations=limitations,semantic_truth_certified=False)
