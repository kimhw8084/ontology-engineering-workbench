"""Bounded multi-packet draft construction; no implicit merge, approval or execution.
Trusted in-process caller only. Large projects still require a published module registry.
"""
from .construction import plan,construct,raw
from .model_seed import seed
from .model_contract import model_contract,verify_model
from .model_quality import diagnose
from .core import Invalid,canonical,digest


def assemble(compiled,provider,*,selected=None,existing=None,batch_size=32,max_tasks=1000,max_attempts=3):
    if type(max_tasks)!=int or not 1<=max_tasks<=1000:raise Invalid('Invalid task budget')
    if type(max_attempts)!=int or not 1<=max_attempts<=3:raise Invalid('Invalid attempt budget')
    p=plan(compiled,selected,batch_size)
    tasks=[('batch',x) for x in p['batches']]+[('bridge',x) for x in p['cross_batch_edges']]
    if not tasks:raise Invalid('Empty construction plan')
    if len(tasks)>max_tasks:raise Invalid('Construction task budget exceeded; partition authorized scope')
    items={a['id']:raw(a) for a in verify_model(compiled,existing)['elements']} if existing else {}
    initial=set(items);results=[]
    def merge(a):
        a=dict(a,support=sorted(a["support"]))
        i=a['id']
        if i in items and canonical(items[i])!=canonical(a):raise Invalid('Conflicting seed ID; explicit reconciliation required')
        items[i]=a
        if len(items)>5000:raise Invalid('Model element budget exceeded; partition authorized scope')
    # Preflight every physical seed before paying for provider calls. Existing edited seeds are
    # retained only if byte-equivalent; no silent overwrite or semantic deduplication.
    for kind,ids in tasks:
        for a in seed(compiled,ids):
            if kind=='batch' or a['kind']=='relation':merge(a)
    model=model_contract(compiled,list(items.values())) if items else None
    if model and diagnose(compiled,model)['errors']:raise Invalid('Conflicting physical mapping before construction')
    seeded=set(items)-initial
    for index,(kind,ids) in enumerate(tasks):
        out=construct(compiled,ids,provider,existing=model,max_attempts=max_attempts)
        results.append(dict(task=index,kind=kind,record_ids=ids,status=out['status'],attempts=out['attempts'],errors=out['errors'],packet_sha256=out['packet_sha256'],added_ids=out['added_ids']))
        if out['status']=='draft_candidate':model=out['model']
        # A valid empty response is not a failure, nor proof of semantic completeness.
    failed=[x['task'] for x in results if x['status']=='abstain']
    report=dict(status='incomplete_draft' if failed else ('draft_candidate' if model else 'no_candidate'),project=compiled['project'],source_digest=compiled['sha256'],plan_sha256=digest(p),plan=p,seeded_ids=sorted(seeded),tasks=results,failed_tasks=failed,model=model,approval_granted=False,execution_authorized=False,complete_semantics=False)
    return report
