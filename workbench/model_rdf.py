"""Lossless RDF exchange for reviewed model contracts. No asserted manufacturing instances.
Optional RDFLib parser used for verification, not required for runtime.
"""
import json
from urllib.parse import quote
from .core import canonical,Invalid
NS='urn:oe:vocab:'
def iri(v):return '<'+v+'>'
def literal(v):return json.dumps(v,ensure_ascii=False)
def resource(project,i):return 'urn:oe:model:'+quote(project,safe='')+':'+quote(i,safe='')
def ntriples(result):
    if result['status']!='reviewed_interpretation':raise Invalid('No approved model')
    m=result['model'];project=m['project'];lines=[]
    def add(s,p,o,ref=False):lines.append(iri(s)+' '+iri(NS+p)+' '+(iri(o) if ref else literal(o))+' .')
    for a in m['elements']:
        s=resource(project,a['id']);add(s,'kind',a['kind']);add(s,'label',a['label']);add(s,'description',a['description']);add(s,'contractJSON',canonical(a['spec']));add(s,'basis','reviewed_interpretation');add(s,'releaseDigest',result['release_sha256'])
        for f in a['support']:add(s,'supportFact','urn:oe:fact:'+quote(f,safe=''),True)
        for e in a['evidence_ids']:add(s,'evidence','urn:oe:evidence:'+quote(e,safe=''),True)
        for field in {'property':['domain'],'relation':['domain','range'],'mapping':['property'],'work':['inputs','outputs'],'decision':['work'],'capability':['work','inputs','outputs']}.get(a['kind'],[]):
            v=a['spec'][field]
            for x in v if isinstance(v,list) else [v]:add(s,field,resource(project,x),True)
    return '\n'.join(sorted(set(lines)))+'\n'
