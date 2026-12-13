"""Incremental construction and bounded provider orchestration. All output is draft-only.
Provider is a trusted, organization-configured callable, not an end-user supplied URL or command.
No network, credentials, tools, evaluation of source instructions, or automatic approval here.
"""
from collections import defaultdict,deque
import json
from .core import Invalid,canonical,digest
from .model_contract import model_contract,verify_model
from .model_analysis import dependencies
from .model_seed import model_packet,seed
from .tri_source import arr,shape
from .model_quality import diagnose


def raw(a):
    return {k:v for k,v in a.items() if k not in ('evidence_ids','basis','certified')}


def rebase(old,model,new):
    """Retain only identical support facts and dependency-closed interpretations; never carry approval."""
    if old['project']!=new['project']:raise Invalid('Cross-project rebase prohibited')
    m=verify_model(old,model);newfacts={f['id']:f for f in new['facts']};oldfacts={f['id']:f for f in old['facts']}
    elements={a['id']:a for a in m['elements']};reasons={}
    reverse=defaultdict(set)
    for i,a in elements.items():
        for dep in dependencies(a):reverse[dep].add(i)
        if any(f not in newfacts or canonical(newfacts[f])!=canonical(oldfacts[f]) for f in a['support']):reasons[i]='support_changed_or_missing'
    q=deque(sorted(reasons))
    while q:
        for dependent in sorted(reverse[q.popleft()]):
            if dependent not in reasons:reasons[dependent]='dependency_changed_or_missing';q.append(dependent)
    retained=[raw(a) for i,a in sorted(elements.items()) if i not in reasons]
    candidate=model_contract(new,retained) if retained else None
    return dict(status='draft_rebase_only',prior_model_sha256=m['sha256'],source_digest=new['sha256'],model=candidate,retained_ids=[a['id'] for a in retained],needs_reconstruction=[dict(id=i,reason=r) for i,r in sorted(reasons.items())],approval_carried=False)


def plan(compiled,selected=None,batch_size=32):
    """Group explicitly connected sources together when possible; cut edges are reported, never guessed."""
    if type(batch_size)!=int or not 1<=batch_size<=100:raise Invalid('Invalid batch size')
    ids={r['id'] for r in compiled['records']}
    if selected is not None:
        selected=arr(selected,20000)
        if any(not isinstance(x,str) for x in selected) or len(set(selected))!=len(selected) or not set(selected)<=ids:raise Invalid('Invalid construction selection')
        ids=set(selected)
    adj=defaultdict(set);edges=set()
    for f in compiled['facts']:
        if f['predicate'] not in ('recorded_reference','declared_foreign_key','document_parent'):continue
        a,b=f['subject']['value'],f['object']['value']
        if isinstance(a,str) and isinstance(b,str) and a in ids and b in ids and a!=b:
            adj[a].add(b);adj[b].add(a);edges.add(tuple(sorted((a,b))))
    assigned={};batches=[];unseen=set(ids);batch=[]
    def flush():
        nonlocal batch
        if batch:
            for y in batch:assigned[y]=len(batches)
            batches.append(batch);batch=[]
    for start in sorted(ids):
        if start not in unseen:continue
        q=deque([start]);unseen.remove(start);component=[]
        while q:
            x=q.popleft();component.append(x)
            for y in sorted(adj[x]):
                if y in unseen:unseen.remove(y);q.append(y)
        # Keep a small connected component together rather than needlessly cutting links.
        if len(component)<=batch_size and len(batch)+len(component)>batch_size:flush()
        for x in component:
            batch.append(x)
            if len(batch)==batch_size:flush()
    flush()
    cuts=[list(e) for e in sorted(edges) if assigned[e[0]]!=assigned[e[1]]]
    return dict(status='draft_construction_plan',source_digest=compiled['sha256'],batches=batches,record_count=len(ids),cross_batch_edges=cuts,unresolved_source_links=len(compiled['unresolved']),complete_semantics=False)


def construct(compiled,record_ids,provider,*,existing=None,max_attempts=3):
    """Invoke an injected provider; strictly validate packet-local support, repair bounded failures.
    The trusted adapter is responsible for timeouts, model identity, no external egress and cost limits.
    No model or approval is persisted by this function. Failed attempts expose only safe error codes.
    """
    if type(max_attempts)!=int or not 1<=max_attempts<=3:raise Invalid('Invalid attempt budget')
    packet=model_packet(compiled,record_ids);base=[] if existing is None else [raw(a) for a in verify_model(compiled,existing)['elements']]
    # Existing context is restricted to the packet's facts, with explicit reference closure.
    allowed={f['id'] for f in packet['facts']};context={a['id']:a for a in base if set(a['support'])<=allowed}
    while True:
        bad={i for i,a in context.items() if not dependencies(a)<=context.keys()}
        if not bad:break
        for i in bad:context.pop(i)
    # Only add physical seeds when no pre-existing business model is present; avoid duplicate semantics.
    physical=seed(compiled,record_ids) if not base else []
    packet.update(existing_items=[context[i] for i in sorted(context)],physical_seeds=physical,output_contract='Return JSON object {packet_sha256, items}; items are additions only, no changes or approvals. If no grounded additions, return empty list.')
    if len(canonical(packet).encode())>2*1024*1024:raise Invalid('Construction packet budget exceeded')
    key=digest(packet);errors=[];base=base+physical;reserved={a['id'] for a in base};visible=reserved if not existing else set(context)
    for attempt in range(1,max_attempts+1):
        request=json.loads(canonical(dict(packet=packet,packet_sha256=key,attempt=attempt,prior_error=errors[-1] if errors else None)))
        try:response=provider(request)
        except Exception:
            errors.append('provider_failed');continue
        try:
            if not isinstance(response,str) or len(response.encode())>2*1024*1024:raise Invalid('response budget')
            def pairs(p):
                d={}
                for k,v in p:
                    if k in d:raise Invalid('duplicate key')
                    d[k]=v
                return d
            response=json.loads(response,object_pairs_hook=pairs,parse_constant=lambda _: (_ for _ in ()).throw(Invalid('nonfinite JSON')))
            shape(response,('packet_sha256','items'))
            if response['packet_sha256']!=key:raise Invalid('wrong packet')
            additions=arr(response['items'],500)
            for a in additions:
                shape(a,('id','kind','label','description','support','spec'))
                if a['id'] in reserved or not set(a['support'])<=allowed:raise Invalid('outside packet or replacement')
            addids={a['id'] for a in additions}
            if any(not dependencies(a)<=visible|addids for a in additions):raise Invalid('unseen model reference')
            combined=base+additions
            model=model_contract(compiled,combined) if combined else None
            quality=diagnose(compiled,model) if model else None
            if quality and quality['errors']:
                errors.append('contradictory_physical_mapping');continue
            return dict(diagnostics=quality,status='draft_candidate' if model else 'no_candidate',packet_sha256=key,attempts=attempt,errors=errors,model=model,added_ids=sorted(addids),physical_seed_count=len(physical),approval_granted=False,execution_authorized=False)
        except (Invalid,ValueError,TypeError,KeyError,AttributeError,RecursionError,OverflowError):
            errors.append('invalid_or_out_of_scope_candidate')
    return dict(status='abstain',packet_sha256=key,attempts=max_attempts,errors=errors,model=None,added_ids=[],approval_granted=False,execution_authorized=False)
