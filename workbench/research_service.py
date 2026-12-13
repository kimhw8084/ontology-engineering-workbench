"""CP08 headless service for normalized three-source data. No external source execution.
Trusted local config partitions by identical authorization scope. Static demo identity,
not production SSO. Bulk source imports can use offline file CLI with trusted caller.
"""
from pathlib import Path
import re
from .core import Invalid,Conflict,canonical
from .studio import Denied
from .tri_source import shape,extraction_packet,read_json
from .tri_store import ResearchStore
from .model_contract import mid
from .research_pages import assemble
from .headless import page
from .tri_evidence import issue_tracker_timelines
from .model_seed import model_packet,seed
from .model_rdf import ntriples
from .model_analysis import compare_capabilities
from .construction import plan
from .model_quality import diagnose
from .federation import compare
from .semantic_export import export as schema_export

OPS={
 'research.ingest':('collector',('expected','export'),()),
 'research.pages':('collector',('expected','pages'),()),
 'research.modelpacket':('collector',('record_ids',),()),
 'model.seed':('collector',('record_ids',),()),
 'research.plan':('collector',(),('record_ids','batch_size')),
 'model.diagnostics':('staff',('revision',),()),
 'model.schema':('staff',('release_sha256',),()),
 'model.validate_instances':('staff',('release_sha256',),()),
 'federation.compare':('member',('other_project','left','right','release_sha256','other_release_sha256'),()),
 'model.rdf':('staff',(),('release_sha256',)),
 'research.extract':('collector',('record_ids',),()),
 'research.propose':('collector',('expected','proposals'),()),
 'model.submit':('collector',('expected','items'),()),
 'draft.summary':('staff',(),()),
 'draft.page':('staff',('revision','group'),('offset','limit')),
 'draft.restore':('collector',('expected','target'),()),
 'draft.impact':('staff',(),()),
 'capabilities.compare':('member',('left','right'),('release_sha256',)),
 'draft.timelines':('staff',(),()),
 'draft.review':('reviewer',('expected','fact_ids','reason'),('model_sha256',)),
 'release.publish':('publisher',('expected',),()),
 'release.revoke':('publisher',('expected','reason'),()),
 'semantic.query':('member',('patterns',),('limit',)),
 'model.context':('member',('element_ids',),('release_sha256',)),
 'model.page':('member',(),('offset','limit','release_sha256')),
}

def _owlrl_state(status):
    return dict(status=status,input_triples=None,expanded_triples=None,inferred_triples=None,
                conforms=None,report_triples=0,schema_and_data_input_triples=None,
                profile='OWL-2-RL',limits=dict(input_triples=5000,working_triples=25000))

def context_from_model(result,ids):
    if result['status']!='reviewed_interpretation':return dict(status='unavailable',elements=[],evidence=[])
    if not isinstance(ids,list) or not 1<=len(ids)<=20 or any(not isinstance(x,str) for x in ids) or len(set(ids))!=len(ids):raise Invalid('Invalid context IDs')
    model=result['model'];elements={x['id']:x for x in model['elements']};seen=set();todo=list(ids)
    if not set(ids)<=elements.keys():raise Invalid('Unknown element')
    # Only explicit references, not arbitrary text or inferred edges.
    while todo:
        i=todo.pop()
        if i in seen:continue
        seen.add(i)
        if len(seen)>100:raise Invalid('Context budget exceeded')
        s=elements[i]['spec'];k=elements[i]['kind']
        fields={'property':['domain'],'relation':['domain','range'],'mapping':['property'],'work':['inputs','outputs'],'decision':['work'],'capability':['work','inputs','outputs']}.get(k,[])
        for f in fields:todo.extend(s[f] if isinstance(s[f],list) else [s[f]])
    chosen=[elements[i] for i in sorted(seen)];ev={e for x in chosen for e in x['evidence_ids']}
    out=dict(status=result['status'],release_sha256=result['release_sha256'],elements=chosen,evidence=[e for e in result['evidence'] if e['id'] in ev],execution_authorized=False)
    if len(canonical(out).encode())>2*1024*1024:raise Invalid('Context byte budget exceeded')
    return out

class ResearchService:
    def __init__(self,root,projects,instance_graph_providers=None):
        root=Path(root);root.mkdir(mode=0o700,parents=True,exist_ok=True);self.stores={}
        self.instance_graph_providers=dict(instance_graph_providers or {})
        for project,cfg in projects.items():
            mid(project);shape(cfg,('grant','members'));g=cfg['grant'];m=cfg['members']
            if g['project']!=project or not isinstance(m,dict) or not {'collector','reviewer','publisher'}<=set(m.values()):raise Invalid('Independent project roles required')
            for a in m:mid(a)
            path=root/(project+'.research.sqlite')
            if path.is_symlink():raise Invalid('Unsafe state file')
            self.stores[project]=ResearchStore(path,g,m);path.chmod(0o600)
    def call(self,principal,project,operation,payload):
        if project not in self.stores or principal not in self.stores[project].members:raise Denied('Project access denied')
        s=self.stores[project];role=s.members[principal]
        if operation not in OPS:raise Invalid('Unknown operation')
        required,fields,optional=OPS[operation]
        if required!='member' and role!=required and not (required=='staff' and role!='viewer'):raise Denied('Operation access denied')
        shape(payload,fields,optional);p=payload
        if 'expected' in p and (type(p['expected'])!=int or p['expected']<0):raise Invalid('Invalid revision')
        if operation=='research.ingest':return s.ingest(principal,p['expected'],p['export'])
        if operation=='research.pages':
            a=assemble(s.grant,p['pages']);return dict(s.ingest(principal,p['expected'],a['export']),page_coverage=a['report'])
        if operation in ('research.plan','model.diagnostics'):
            d=s.draft(principal)
            if operation=='model.diagnostics':
                if type(p['revision'])!=int or p['revision']!=d['revision']:raise Conflict('Draft changed')
                return diagnose(d['compiled'],d['model']) if d['model'] else dict(status='unavailable')
            return dict(revision=d['revision'],**plan(d['compiled'],p.get('record_ids'),p.get('batch_size',32))) if d['compiled'] else dict(status='unavailable')
        if operation in ('research.modelpacket','model.seed'):
            d=s.draft(principal)
            if not d['compiled']:return dict(status='unavailable')
            if operation=='research.modelpacket':return model_packet(d['compiled'],p['record_ids'])
            return dict(status='draft_only',revision=d['revision'],items=seed(d['compiled'],p['record_ids']))
        if operation=='research.extract':
            d=s.draft(principal);return extraction_packet(d['compiled'],p['record_ids']) if d['compiled'] else dict(status='unavailable')
        if operation=='research.propose':return dict(revision=s.proposals(principal,p['expected'],p['proposals']))
        if operation=='model.submit':
            x=s.submit_model(principal,p['expected'],p['items']);return dict(revision=x['revision'],model_sha256=x['model']['sha256'],elements=len(x['model']['elements']))
        if operation=='draft.restore':return s.restore_draft(principal,p['expected'],p['target'])
        if operation=='draft.impact':return s.model_impact(principal)
        if operation.startswith('draft.') and operation!='draft.review':
            d=s.draft(principal);c=d['compiled']
            if operation=='draft.summary':return dict(revision=d['revision'],source_digest=c['sha256'] if c else None,coverage=c['coverage'] if c else [],counts={k:len(c[k]) for k in ('records','facts','evidence','unresolved')} if c else {},design_count=len(d['design']),model_sha256=d['model']['sha256'] if d['model'] else None,review=d['review'],rebase=d['rebase'])
            if operation=='draft.timelines':return dict(revision=d['revision'],timelines=issue_tracker_timelines(c) if c else [])
            if type(p['revision'])!=int or p['revision']!=d['revision']:raise Conflict('Draft changed')
            group=p['group'];groups={k:c[k] if c else [] for k in ('records','facts','evidence','unresolved')};groups.update(design=d['design'],proposals=d['proposals'],model=d['model']['elements'] if d['model'] else [])
            if group not in groups:raise Invalid('Unknown draft group')
            return dict(revision=d['revision'],**page(groups[group],p))
        if operation=='draft.review':return dict(revision=s.review(principal,p['expected'],p['fact_ids'],p['reason'],p.get('model_sha256')))
        if operation=='release.publish':return dict(revision=s.publish(principal,p['expected']))
        if operation=='release.revoke':return dict(revision=s.revoke(principal,p['expected'],p['reason']))
        if operation=='semantic.query':return s.ask(principal,p['patterns'],p.get('limit',50))
        if operation=='federation.compare':
            other=p['other_project']
            if not isinstance(other,str) or other not in self.stores or principal not in self.stores[other].members:raise Denied('Operation access denied')
        r=s.published_model(principal)
        if r['status']!='reviewed_interpretation':
            if operation=='model.validate_instances':
                return dict(status='unavailable',reason='no_current_reviewed_release',release_sha256=None,
                            instance_snapshot_sha256=None,source_pins=[],report_triples=0,conforms=None,
                            owlrl=_owlrl_state('unavailable_release'),limitations=[],
                            semantic_truth_certified=False,execution_authorized=False)
            return dict(status='unavailable',items=[],elements=[],evidence=[])
        if 'release_sha256' in p and p['release_sha256']!=r['release_sha256']:raise Conflict('Release changed')
        if operation=='federation.compare':
            other=p['other_project']
            if not isinstance(other,str) or other not in self.stores or principal not in self.stores[other].members:raise Denied('Operation access denied')
            target=self.stores[other].published_model(principal)
            if target['status']!='reviewed_interpretation':return dict(status='unavailable',merge_authorized=False)
            if target['release_sha256']!=p['other_release_sha256']:raise Conflict('Other release changed')
            return compare(r,target,p['left'],p['right'])
        if operation=='model.schema':
            result=schema_export(r)
            if len(canonical(result).encode())>4*1024*1024:raise Invalid('Schema byte budget exceeded')
            return result
        if operation=='model.validate_instances':
            if p['release_sha256']!=r['release_sha256']:raise Conflict('Release changed')
            provider=self.instance_graph_providers.get(project)
            unavailable=dict(status='unavailable',reason='authorized_instance_graph_provider_not_configured',
                             release_sha256=r['release_sha256'],instance_snapshot_sha256=None,
                             source_pins=[],report_triples=0,conforms=None,limitations=[],
                             owlrl=_owlrl_state('unavailable_provider'),
                             semantic_truth_certified=False,execution_authorized=False)
            if not callable(provider):return unavailable
            try:
                supplied=provider(principal,project,r['release_sha256'])
            except Denied:
                raise
            except Exception:
                return dict(unavailable,reason='authorized_instance_graph_unavailable')
            if not isinstance(supplied,dict) or set(supplied)!={'graph','instance_snapshot_sha256','source_pins','scope_grants','read_only'}:
                raise Invalid('Invalid trusted instance graph adapter response')
            if supplied['read_only'] is not True:
                raise Invalid('Instance graph adapter must be read-only')
            snapshot_sha=supplied['instance_snapshot_sha256']
            if not isinstance(snapshot_sha,str) or len(snapshot_sha)!=64 or any(c not in '0123456789abcdef' for c in snapshot_sha):
                raise Invalid('Invalid instance snapshot pin')
            pins=supplied['source_pins'];grants=supplied['scope_grants']
            if not isinstance(pins,list) or not 1<=len(pins)<=100 or not isinstance(grants,list) or not 1<=len(grants)<=100:
                raise Invalid('Instance graph scope budget exceeded')
            grant_set=set()
            for scope in grants:
                if not isinstance(scope,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}',scope):raise Invalid('Invalid instance graph scope grant')
                grant_set.add(scope)
            clean_pins=[]
            for pin in pins:
                if not isinstance(pin,dict) or set(pin)!={'source_id','scope_id','version','sha256'}:
                    raise Invalid('Invalid instance source pin')
                if any(not isinstance(pin[k],str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}',pin[k]) for k in ('source_id','scope_id','version')):
                    raise Invalid('Invalid instance source pin')
                if pin['scope_id'] not in grant_set or not isinstance(pin['sha256'],str) or len(pin['sha256'])!=64 or any(c not in '0123456789abcdef' for c in pin['sha256']):
                    raise Invalid('Unauthorized or invalid instance source pin')
                clean_pins.append(dict(pin))
            try:
                from rdflib import Graph
            except ImportError:
                return dict(unavailable,reason='qualified_rdf_engine_unavailable',source_pins=clean_pins,
                            instance_snapshot_sha256=snapshot_sha,owlrl=_owlrl_state('unavailable_rdf_engine'))
            graph=supplied['graph']
            if not isinstance(graph,Graph) or len(graph)>100000:
                raise Invalid('Trusted bounded instance graph required')
            try:
                from .semantic_export import validate_instances
                result=validate_instances(r,graph)
            except Invalid as error:
                if 'pySHACL' in str(error):
                    return dict(unavailable,reason='qualified_shacl_engine_unavailable',source_pins=clean_pins,
                                instance_snapshot_sha256=snapshot_sha,owlrl=_owlrl_state('unavailable_shacl_engine'))
                raise
            return dict(status='validated' if result['conforms'] else 'violations_found',
                        reason=None,release_sha256=r['release_sha256'],instance_snapshot_sha256=snapshot_sha,
                        source_pins=clean_pins,report_triples=result['report_triples'],
                        conforms=result['conforms'],owlrl=result['owlrl'],limitations=result['limitations'],
                        semantic_truth_certified=False,execution_authorized=False)
        if operation=='capabilities.compare':return compare_capabilities(r,p['left'],p['right'])
        if operation=='model.context':return context_from_model(r,p['element_ids'])
        if operation=='model.rdf':
            content=ntriples(r)
            if len(content.encode())>4*1024*1024:raise Invalid('RDF export byte budget exceeded')
            return dict(status=r['status'],release_sha256=r['release_sha256'],format='application/n-triples',content=content)
        result=page(r['model']['elements'],p);ids={e for x in result['items'] for e in x['evidence_ids']}
        out=dict(status=r['status'],release_sha256=r['release_sha256'],model_sha256=r['model']['sha256'],evidence=[e for e in r['evidence'] if e['id'] in ids],execution_authorized=False,**result)
        if len(canonical(out).encode())>2*1024*1024:raise Invalid('Model page byte budget exceeded')
        return out

def main():
    import argparse,os,json
    from .api import make_server
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--state',required=True);p.add_argument('--port',type=int,default=8766);a=p.parse_args()
    c=read_json(a.config,1024*1024);shape(c,('projects','token_env'))
    if any(g['authorization_ref']!='synthetic-only' for p in c['projects'].values() for g in p['grant']['grants']):raise Invalid('Reference HTTP transport is synthetic-only; corporate authentication adapter required')
    s=ResearchService(a.state,c['projects']);tokens={i:os.environ[v] for i,v in c['token_env'].items()};h=make_server(s,tokens,a.port)
    print(f'LOCAL TRUSTED TEST ONLY http://127.0.0.1:{h.server_port}',flush=True)
    try:h.serve_forever()
    except KeyboardInterrupt:pass
    finally:h.server_close()
if __name__=='__main__':main()
