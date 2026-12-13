"""Local competency-question reference. Typed, bounded, published evidence only.
No LLM, arbitrary query execution, production source access, or business rule authorization.
"""
from .core import digest,canonical

QUESTIONS={
    'work_trigger': {'predicate':'starts_on','label':'What starts this work?','functional':True},
    'acceptance_limit': {'predicate':'acceptance_limit_nm','label':'What acceptance limit is documented (unit_a)?','functional':True},
}

def answer(state,question,subject):
    if question not in QUESTIONS or not isinstance(subject,str) or not 1<=len(subject)<=200:
        raise ValueError('Unsupported question or subject')
    out={'question':question,'subject':subject,'revision':state['revision'],'status':'abstain','reason':None,'answers':[],'release_revision':None,'evidence':[]}
    def stop(reason):
        out['reason']=reason;return out
    if state['validation']['errors']:return stop('source_validation_failed')
    pred=QUESTIONS[question]['predicate']
    claims=[c for c in state['batch']['claims'] if c['subject']==subject and c['predicate']==pred and c['status']!='rejected']
    if not claims:return stop('missing_evidence')
    if len({canonical(c['object']) for c in claims})!=1:return stop('conflicting_claims')
    if not state['releases']:return stop('no_published_release')
    release=state['releases'][0]
    body={k:v for k,v in release.items() if k not in ('sha256','revision')}
    if release['sha256']!=digest(body):return stop('invalid_release_digest')
    if release['source_versions']!={s['id']:s['version'] for s in state['batch']['sources']}:return stop('stale_release')
    current={c['id']:c for c in claims if c['status']=='approved' and c['basis']=='observed'}
    released=[c for c in release['claims'] if c['id'] in current and c==current[c['id']]]
    if not released:return stop('no_current_approved_published_claim')
    ev={e['id']:e for e in release['evidence']}; active={e['id']:e for e in state['batch']['evidence']}
    ids={e for c in released for e in c['evidence_ids']}
    if not ids or any(i not in ev or ev[i]!=active.get(i) for i in ids):return stop('invalid_evidence')
    out.update(status='answered',reason=None,answers=[released[0]['object']],release_revision=release['revision'],evidence=[ev[i] for i in sorted(ids)],claim_ids=sorted(c['id'] for c in released))
    return out
