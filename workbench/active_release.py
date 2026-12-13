"""Transactional, fail-closed active release projection for the synthetic backend.
No claim that SQLite audit history is tamper-proof. Source fingerprint changes block serving.
"""
from .core import canonical, discover, validate, digest, Invalid
import json

MAX_HISTORY=4096

def read_active(reg, validate_publication):
    with reg.connect() as db:
        db.execute('BEGIN')
        revision,body=db.execute('SELECT revision,body FROM state WHERE id=1').fetchone()
        current=json.loads(body)
        row=db.execute('SELECT revision,body FROM releases ORDER BY revision DESC LIMIT 1').fetchone()
        def fail(reason):return {'status':'unavailable','reason':reason,'revision':revision,'release':None}
        try:
            truth=discover(reg.pack); v=validate(current,truth)
        except (Invalid,OSError,ValueError,TypeError,KeyError):return fail('source_or_conflict_validation_failed')
        if v['errors']:return fail('source_or_conflict_validation_failed')
        if not row:return fail('source_or_conflict_validation_failed' if v['conflicts'] else 'no_published_release')
        r,raw=row; rel=dict(revision=r,**json.loads(raw))
        if r>revision or revision-r>MAX_HISTORY:return fail('release_history_budget_or_inconsistency')
        history=db.execute('SELECT h.revision,h.action,h.body,ha.actor FROM history h LEFT JOIN history_actor ha ON h.revision=ha.revision WHERE h.revision BETWEEN ? AND ? ORDER BY h.revision',(r,revision)).fetchall()
        if len(history)!=revision-r+1 or any(x[0]!=r+i for i,x in enumerate(history)) or canonical(json.loads(history[-1][2]))!=canonical(current):return fail('release_history_inconsistent')
        published=json.loads(history[0][2]); pv=validate(published,truth)
        candidate=validate_publication(dict(revision=r,batch=published,validation=pv,releases=[rel],history=[dict(revision=r,action=history[0][1],actor=history[0][3])]))
        if candidate['status']!='available':return fail(candidate['reason'])
        active={c['id']:c for c in rel['claims']}
        # Conflict detection is conservative for published keys; unrelated draft conflicts do not affect availability.
        keys={(c['subject'],c['predicate']) for c in active.values()}
        rejected={c['id'] for c in published['claims'] if c['status']=='rejected' and (c['subject'],c['predicate']) in keys}
        for _,action,raw_batch,actor in history[1:]:
            # Restores are never implicit reinstatement, even if the content matches.
            if action=='undo':return fail('restore_requires_republication')
            if action!='review' or not actor:return fail('unverified_history_change')
            batch=json.loads(raw_batch); bv=validate(batch,truth)
            if bv['errors']:return fail('historical_source_validation_failed')
            cs={c['id']:c for c in batch['claims']}
            if any(cs.get(cid)!=c for cid,c in active.items()):return fail('published_claim_changed_republication_required')
            if any(cs[cid]['status']!='rejected' for cid in rejected):return fail('rejected_alternative_reopened')
            if any((c['subject'],c['predicate']) in keys for c in bv['conflicts']):return fail('published_key_conflict')
        return {'status':'available','reason':None,'revision':revision,'release':rel}
