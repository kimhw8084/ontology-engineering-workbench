"""Enrichment of three-source draft using trusted local data and observed issue_tracker status history.
Only aggregate profiles and transition evidence, never business identity or process conformance certification.
"""
from contextlib import closing
from pathlib import Path
from datetime import datetime,timezone
import hashlib,os,tempfile
from .core import Invalid,digest,ident
from .tri_source import shape,text
from .join_profile import profile


def profile_declared_fk(compiled,fact_id,*,snapshot,expected_sha256,bindings,allowed,row_limit=10000):
    """Trusted caller provisions local snapshot and native-table -> local-table bindings.
    Native origin/permissions must be independently attested. Never accept this configuration from end users.
    Copy immutable snapshot bytes before profiling; no WAL-dependent data or live file use.
    """
    f=next((x for x in compiled['facts'] if x['id']==fact_id and x['predicate']=='declared_foreign_key'),None)
    if not f:raise Invalid('Unknown declared FK fact')
    e=next((x for x in compiled['evidence'] if x['id']==f['evidence_ids'][0]),None)
    if not e or not isinstance(e['observed'],dict):raise Invalid('Missing FK source evidence')
    fk=e['observed'];shape(fk,('target','columns','target_columns'))
    src,dst=f['subject']['value'],f['object']['value'];records={r['id']:r for r in compiled['records']}
    if src not in records or dst not in records or any(records[r]['kind']!='catalog' for r in (src,dst)):raise Invalid('Invalid table scope')
    if any(r not in bindings for r in (src,dst)):raise Invalid('Missing trusted snapshot mapping')
    for r in (src,dst):
        b=bindings[r];shape(b,('table','source_sha256','authorization_ref'))
        if b['source_sha256']!=records[r]['sha256'] or b['authorization_ref']!=records[r]['authorization_ref']:raise Invalid('Stale or unauthorized snapshot mapping')
    p=Path(snapshot)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>256*1024*1024 or any(Path(str(p)+s).exists() for s in ('-wal','-journal')):raise Invalid('Not a standalone trusted snapshot')
    # Exact expected byte hash, copy to private temporary directory; avoid operating on mutable source.
    with tempfile.TemporaryDirectory() as t:
        target=Path(t)/'profile.sqlite';h=hashlib.sha256();n=0
        with p.open('rb') as srcfile,target.open('xb') as out:
            while chunk:=srcfile.read(1024*1024):
                n+=len(chunk)
                if n>256*1024*1024:raise Invalid('Snapshot budget exceeded')
                h.update(chunk);out.write(chunk)
        if h.hexdigest()!=expected_sha256:raise Invalid('Snapshot fingerprint mismatch')
        result=profile(target,(bindings[src]['table'],fk['columns']),(bindings[dst]['table'],fk['target_columns']),allowed=allowed,row_limit=row_limit)
    proof=dict(kind='local_snapshot_join_profile',fact_id=fact_id,evidence_ids=f['evidence_ids'],source_versions={r:records[r]['sha256'] for r in (src,dst)},snapshot_sha256=expected_sha256,result=result,source_mapping_attestation_required=True,certified=False)
    proof['id']=ident('proof',proof);return proof


def issue_tracker_timelines(compiled):
    """Each ticket is its own object. No cross-ticket merging or elapsed time -> labor conversion."""
    timelines={};result=[]
    for f in compiled['facts']:
        if f['predicate']!='observed_issue_transition':continue
        v=f['object']['value'];stamp=None
        try:
            stamp=datetime.fromisoformat(v['at'].replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=None
            else:stamp=stamp.astimezone(timezone.utc)
        except (ValueError,OverflowError):pass
        timelines.setdefault(f['subject']['value'],[]).append((stamp,f))
    for obj,seq in sorted(timelines.items()):
        if any(t is None for t,_ in seq):
            result.append(dict(issue=obj,status='unknown_timestamp',transitions=[],evidence_ids=sorted({e for _,f in seq for e in f['evidence_ids']})));continue
        ordered=sorted(seq,key=lambda x:(x[0],x[1]['id']));gaps=[];ambiguous=[]
        for (ta,a),(tb,b) in zip(ordered,ordered[1:]):
            if ta==tb:ambiguous.append([a['id'],b['id']])
            elif a['object']['value']['to']!=b['object']['value']['from']:gaps.append([a['id'],b['id']])
        result.append(dict(issue=obj,status='ambiguous_or_gapped' if gaps or ambiguous else 'observed_sequence_only',transitions=[dict(fact_id=f['id'],**f['object']['value'],evidence_ids=f['evidence_ids']) for _,f in ordered],gaps=gaps,same_time_ambiguities=ambiguous,complete_history_certified=False,labor_time_inferred=False))
    return result
