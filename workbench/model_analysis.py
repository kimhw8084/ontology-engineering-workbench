"""Conservative contract compatibility and evidence-dependent model change impact."""
from .core import Invalid,canonical
from .tri_source import diff

def dependencies(a):
    fields={'property':['domain'],'relation':['domain','range'],'mapping':['property'],'work':['inputs','outputs'],'decision':['work'],'capability':['work','inputs','outputs']}.get(a['kind'],[])
    return {i for field in fields for i in (a['spec'][field] if isinstance(a['spec'][field],list) else [a['spec'][field]])}

def impact(active,draft):
    if not active or not active.get('model') or not draft:return dict(status='unavailable',elements=[],source_delta=None)
    old=active['compiled'];delta=diff(old,draft);affected=set(delta['changed']+delta['missing_complete']+delta['missing_uncertain']);ev={e['id']:e['source_id'] for e in old['evidence']};elements=active['model']['elements'];direct={x['id'] for x in elements if any(ev[e] in affected for e in x['evidence_ids'])};all_ids=set(direct)
    while True:
        new={x['id'] for x in elements if dependencies(x)&all_ids}-all_ids
        if not new:break
        all_ids|=new
    return dict(status='dependency_impact_candidates',source_delta=delta,elements=[dict(id=x['id'],reason='direct_source_change' if x['id'] in direct else 'transitive_model_dependency') for x in elements if x['id'] in all_ids],added_sources_review_required=bool(delta['added']),absence_is_not_deletion=True)

def compare_capabilities(approved,left,right):
    unassessed=('grain','identity_domain','units','mapping_transforms','permission_scope','freshness','failure_behavior','side_effects','review_owner')
    if approved['status']!='reviewed_interpretation':
        return dict(status='unavailable',outcome='abstain',compatible_candidate=False,mismatches=[],
                    execution_authorized=False,replay_required=True,
                    reuse_assessment=dict(outcome='abstain',reason='no_current_reviewed_release',
                                          assessed_dimensions={},unassessed_dimensions=list(unassessed),
                                          review_required=True,sandbox_replay_available=False,
                                          execution_authorized=False),evidence=[])
    elements={x['id']:x for x in approved['model']['elements']}
    if left==right or any(i not in elements or elements[i]['kind']!='capability' for i in (left,right)):raise Invalid('Distinct reviewed capabilities required')
    a,b=elements[left],elements[right];fields=('work','inputs','outputs','permission','preconditions','exceptions')
    assessed={f:canonical(a['spec'][f])==canonical(b['spec'][f]) for f in fields}
    mismatch=[f for f,matched in assessed.items() if not matched]
    outcome='incompatible' if mismatch else 'requires_review'
    # Different semantic identifiers are not interchangeable even if labels match.
    ids=set(a['evidence_ids']+b['evidence_ids'])
    return dict(status='exact_contract_screen_only',outcome=outcome,compatible_candidate=not mismatch,mismatches=mismatch,
                execution_authorized=False,replay_required=True,release_sha256=approved['release_sha256'],
                reuse_assessment=dict(outcome=outcome,assessed_dimensions=assessed,
                                      unassessed_dimensions=list(unassessed),review_required=True,
                                      sandbox_replay_available=False,execution_authorized=False),
                evidence=[e for e in approved['evidence'] if e['id'] in ids])
