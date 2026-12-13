"""Conservative cross-project concept comparison; never merges or grants access.
Both release snapshots must be independently authorized by the caller's service boundary.
"""
from .core import Invalid,digest
from .model_contract import mid


def compare(left,right,left_id,right_id):
    if any(a.get('status')!='reviewed_interpretation' for a in (left,right)):return dict(status='unavailable',merge_authorized=False)
    if left['model']['project']==right['model']['project']:raise Invalid('Distinct projects required')
    def concept(a,i):
        mid(i);x=next((x for x in a['model']['elements'] if x['id']==i and x['kind']=='concept'),None)
        if not x:raise Invalid('Unknown concept')
        return x
    a,b=concept(left,left_id),concept(right,right_id)
    def fields(result,i):
        return {x['label'].casefold().strip():(x['spec']['value_type'],x['spec']['unit'],x['spec']['required']) for x in result['model']['elements'] if x['kind']=='property' and x['spec']['domain']==i}
    f,g=fields(left,left_id),fields(right,right_id);shared=sorted(f.keys()&g.keys());mismatches=[k for k in shared if f[k]!=g[k]]
    signals=dict(same_label=a['label'].strip().casefold()==b['label'].strip().casefold(),same_declared_identity_domain=a['spec']['identity_domain']==b['spec']['identity_domain'],same_declared_grain=a['spec']['grain']==b['spec']['grain'],shared_property_names=shared,property_conflicts=mismatches,left_only=sorted(f.keys()-g.keys()),right_only=sorted(g.keys()-f.keys()))
    status='candidate_requires_independent_mapping_review' if all(signals[k] for k in ('same_declared_identity_domain','same_declared_grain')) and shared and not mismatches else 'insufficient_or_conflicting_contract'
    return dict(status=status,left=dict(project=left['model']['project'],release_sha256=left['release_sha256'],concept=left_id,evidence_ids=a['evidence_ids']),right=dict(project=right['model']['project'],release_sha256=right['release_sha256'],concept=right_id,evidence_ids=b['evidence_ids']),signals=signals,merge_authorized=False,identity_certified=False,execution_authorized=False)
