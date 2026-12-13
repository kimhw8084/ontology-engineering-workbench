"""Bounded two-table semantic snapshot join. Trusted local grants only, no SQL input.
Requires reviewed relation + complete declared FK + reviewed physical key mappings.
No arbitrary joins, implicit conversions, row ACL inference, or production connector.
"""
from collections import defaultdict
from .core import Invalid
from .mapped_snapshot import read_projection


def _join(approved,compiled,*,snapshot,left_grant,right_grant,relation,left_keys,right_keys,left_properties,right_properties,row_limit=100,limit=100,projected_rows=None):
    if approved.get('status')!='reviewed_interpretation' or approved['model']['source_digest']!=compiled['sha256']:raise Invalid('Current reviewed model required')
    if type(row_limit)!=int or not 1<=row_limit<=100 or type(limit)!=int or not 1<=limit<=100:raise Invalid('Invalid join budget')
    if left_grant['snapshot_sha256']!=right_grant['snapshot_sha256'] or left_grant['native_table']==right_grant['native_table'] or left_grant['table']==right_grant['table']:raise Invalid('Distinct tables in same pinned snapshot required')
    elements={a['id']:a for a in approved['model']['elements']};r=elements.get(relation)
    if not r or r['kind']!='relation':raise Invalid('Reviewed relation required')
    rs=r['spec'];card=rs['cardinality'];reviewed=set(approved['published_fact_ids']);facts={f['id']:f for f in compiled['facts']};evidence={e['id']:e for e in compiled['evidence']}
    fk=[facts[i] for i in r['support'] if i in reviewed and facts[i]['predicate']=='declared_foreign_key' and facts[i]['subject']['value']==left_grant['native_table'] and facts[i]['object']['value']==right_grant['native_table']]
    if len(fk)!=1:raise Invalid('Exactly one reviewed directional FK required')
    ev=[evidence[i]['observed'] for i in fk[0]['evidence_ids']]
    if len(ev)!=1:raise Invalid('Ambiguous FK evidence')
    observed=ev[0]
    if not isinstance(left_keys,list) or not isinstance(right_keys,list) or not 1<=len(left_keys)==len(right_keys)<=8:raise Invalid('Complete composite keys required')
    if any(not isinstance(x,str) for x in left_keys+right_keys) or len(set(left_keys))!=len(left_keys) or len(set(right_keys))!=len(right_keys):raise Invalid('Invalid keys')
    def side(keys,props,domain,grant,expected_names):
        if not isinstance(props,list) or not props or any(not isinstance(x,str) for x in props) or len(set(props))!=len(props):raise Invalid('Invalid properties')
        all_props=list(dict.fromkeys(keys+props));names=[];types=[]
        for p in all_props:
            a=elements.get(p)
            if not a or a['kind']!='property' or a['spec']['domain']!=domain:raise Invalid('Wrong concept property')
            if p not in keys:continue
            spec=a['spec']
            if spec['value_type'] not in ('string','integer','boolean'):raise Invalid('Non-exact identity key type')
            matches=[m for m in elements.values() if m['kind']=='mapping' and m['spec']['property']==p]
            if len(matches)!=1:raise Invalid('Ambiguous key mapping')
            col=matches[0]['spec']['physical_column'];fs=[f for f in facts.values() if f['predicate']=='has_physical_column' and f['subject']['value']==grant['native_table'] and f['object']['value']==col and f['id'] in reviewed]
            if len(fs)!=1 or len(fs[0]['evidence_ids'])!=1:raise Invalid('Unreviewed physical key')
            names.append(evidence[fs[0]['evidence_ids'][0]]['observed']['name']);types.append((spec['value_type'],spec['unit']))
        if names!=expected_names:raise Invalid('Key mapping does not match complete ordered FK')
        return all_props,types
    lp,lt=side(left_keys,left_properties,rs['domain'],left_grant,observed['columns']);rp,rt=side(right_keys,right_properties,rs['range'],right_grant,observed['target_columns'])
    if lt!=rt:raise Invalid('Key types or units differ')
    base=dict(release_sha256=approved['release_sha256'],snapshot_sha256=left_grant['snapshot_sha256'],relation_id=relation,foreign_key_fact_id=fk[0]['id'],identity_certified=False,execution_authorized=False)
    def abstain(reason):return dict(base,status='abstain',reason=reason,rows=[])
    if card=='unknown':return abstain('cardinality_unreviewed')
    if projected_rows is None:
        left=read_projection(approved,compiled,snapshot=snapshot,grant=left_grant,properties=lp,row_limit=row_limit,limit=100)
        right=read_projection(approved,compiled,snapshot=snapshot,grant=right_grant,properties=rp,row_limit=row_limit,limit=100)
    else:
        if not isinstance(projected_rows,(tuple,list)) or len(projected_rows)!=2:
            raise Invalid('Invalid trusted query projection')
        left,right=projected_rows
        for projection,required in ((left,lp),(right,rp)):
            if (not isinstance(projection,dict) or projection.get('status')!='observed_snapshot_projection' or
                    projection.get('truncated') or not isinstance(projection.get('rows'),list) or
                    any(not isinstance(row,dict) or not set(required)<=set(row) for row in projection['rows'])):
                raise Invalid('Incomplete trusted query projection')
    if any(x['status']!='observed_snapshot_projection' or x['truncated'] for x in (left,right)):return abstain('projection_incomplete')
    def key(row,keys):
        if any(row[k] is None for k in keys):return None
        return tuple((type(row[k]).__name__,row[k]) for k in keys)
    L=defaultdict(list);R=defaultdict(list)
    for rows,keys,out in ((left['rows'],left_keys,L),(right['rows'],right_keys,R)):
        for row in rows:
            k=key(row,keys)
            if k is not None:out[k].append(row)
    overlap=L.keys()&R.keys()
    # Conservatively require uniqueness across complete non-null key populations on constrained sides.
    if (card in ('one_to_one','one_to_many') and any(len(v)>1 for v in L.values())) or (card in ('one_to_one','many_to_one') and any(len(v)>1 for v in R.values())):return abstain('cardinality_violation')
    pairs=sum(len(L[k])*len(R[k]) for k in overlap);rows=[]
    for k in sorted(overlap):
        for a in L[k]:
            for b in R[k]:
                if len(rows)>=limit:break
                rows.append(dict(left={p:a[p] for p in left_properties},right={p:b[p] for p in right_properties}))
            if len(rows)>=limit:break
        if len(rows)>=limit:break
    return dict(base,status='observed_snapshot_join',rows=rows,total=pairs,truncated=pairs>limit,left_rows=len(left['rows']),right_rows=len(right['rows']),left_null_keys=len(left['rows'])-sum(map(len,L.values())),right_null_keys=len(right['rows'])-sum(map(len,R.values())),semantics='exact_typed_inner_join_not_business_identity')


def join(approved,compiled,*,snapshot,left_grant,right_grant,relation,left_keys,right_keys,left_properties,right_properties,row_limit=100,limit=100):
    """Public two-table helper; projections always come from the pinned snapshot."""
    return _join(approved,compiled,snapshot=snapshot,left_grant=left_grant,right_grant=right_grant,
                 relation=relation,left_keys=left_keys,right_keys=right_keys,
                 left_properties=left_properties,right_properties=right_properties,
                 row_limit=row_limit,limit=limit)
