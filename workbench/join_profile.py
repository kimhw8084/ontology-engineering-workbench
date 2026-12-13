"""Bounded exact key profiling for explicitly approved local SQLite snapshots.
Not a corporate connector, identity certification, or arbitrary SQL interface.
Results contain counts only; never raw keys, SQL supplied by caller, or credentials.
"""
from collections import Counter
from contextlib import closing
from pathlib import Path
import sqlite3
from .core import Invalid

MAX_ROWS=100_000
MAX_KEY_WIDTH=8
MAX_KEY_BYTES=4096
MAX_TOTAL_KEY_BYTES=32*1024*1024

def _identifier(s):
    if not isinstance(s,str) or not s or len(s)>200 or '\x00' in s:raise Invalid('Invalid identifier')
    return '"'+s.replace('"','""')+'"'

def profile(path,left,right,*,allowed, row_limit=10000):
    """allowed is a trusted {table: set(columns)} grant, not user request data.
    left/right are (table, ordered key columns). Entire snapshot or explicit abstention.
    Exact type-sensitive keys; deliberately no SQLite implicit coercion/collation equivalence.
    """
    if type(row_limit)!=int or not 1<=row_limit<=MAX_ROWS:raise Invalid('Invalid row budget')
    def spec(value):
        if not isinstance(value,(tuple,list)) or len(value)!=2:raise Invalid('Invalid key specification')
        t,cols=value;_identifier(t)
        if not isinstance(cols,(tuple,list)) or not 1<=len(cols)<=MAX_KEY_WIDTH:raise Invalid('Invalid key width')
        for c in cols:_identifier(c)
        if len(set(cols))!=len(cols):raise Invalid('Duplicate key columns')
        if t not in allowed or not set(cols)<=set(allowed[t]):raise Invalid('Key access denied')
        return t,tuple(cols)
    a,b=spec(left),spec(right)
    if len(a[1])!=len(b[1]):raise Invalid('Unequal key widths')
    p=Path(path).resolve(strict=True)
    if not p.is_file() or p.stat().st_size>256*1024*1024:raise Invalid('Snapshot byte budget exceeded')
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF');db.execute('BEGIN')
        # Restrict to ordinary physical tables and ordinary stored columns; no view/virtual evaluation.
        for t,cols in (a,b):
            entry=db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?",(t,)).fetchone()
            if not entry or not entry[0] or not entry[0].lstrip().upper().startswith('CREATE TABLE') or t.lower().startswith('sqlite_'):raise Invalid('Not an ordinary table')
            available={r[0] for r in db.execute('SELECT name FROM pragma_table_xinfo(?) WHERE hidden=0',(t,))}
            if not set(cols)<=available:raise Invalid('Unavailable key column')
        requested={}
        for t,cols in (a,b):requested.setdefault(t,set()).update(cols)
        def auth(action,arg1,arg2,schema,origin):
            if action==sqlite3.SQLITE_SELECT:return sqlite3.SQLITE_OK
            if action==sqlite3.SQLITE_READ and schema=='main' and not origin and arg1 in requested and arg2 in requested[arg1]:return sqlite3.SQLITE_OK
            if action==sqlite3.SQLITE_FUNCTION and arg2=='length':return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        db.set_authorizer(auth)
        ticks=0
        def progress():
            nonlocal ticks
            ticks+=1
            return int(ticks>20000)
        db.set_progress_handler(progress,1000)
        used=0
        def read(s):
            nonlocal used
            t,cols=s
            # Bound individual values before transferring them to Python. Null remains distinct.
            quoted=[_identifier(c) for c in cols]
            fields=','.join(f'CASE WHEN length({c})>{MAX_KEY_BYTES} THEN NULL ELSE {c} END, length({c})' for c in quoted)
            counts=Counter();nulls=0;n=0;oversize=False
            for raw in db.execute(f'SELECT {fields} FROM {_identifier(t)} LIMIT ?', (row_limit+1,)):
                n+=1
                if n>row_limit:return None,'row_budget_exceeded'
                row=raw[::2];lengths=raw[1::2]
                if any(x is not None and x>MAX_KEY_BYTES for x in lengths):oversize=True;break
                sizes=[len(v.encode('utf-8')) if isinstance(v,str) else len(v) if isinstance(v,bytes) else 8 for v in row]
                used+=sum(sizes)
                if max(sizes)>MAX_KEY_BYTES or used>MAX_TOTAL_KEY_BYTES:oversize=True;break
                if any(v is None for v in row):nulls+=1;continue
                counts[tuple((type(v).__name__,v) for v in row)]+=1
            if oversize:return None,'key_byte_budget_exceeded'
            return (n,nulls,counts),None
        try:
            x,reason=read(a)
            if not reason:y,reason=read(b)
        except sqlite3.DatabaseError as e:
            raise Invalid('Snapshot query denied or failed') from e
        finally:
            db.set_authorizer(None);db.set_progress_handler(None,0);db.rollback()
    base=dict(semantics='exact_typed_non_null_key_snapshot_not_business_identity',identity_certified=False,reuse_authorized=False)
    if reason:return dict(base,status='abstain',reason=reason,metrics=None)
    ln,lz,L=x;rn,rz,R=y
    overlap=L.keys()&R.keys();pairs=sum(L[k]*R[k] for k in overlap)
    lmatched=sum(L[k] for k in overlap);rmatched=sum(R[k] for k in overlap)
    ld=any(L[k]>1 for k in overlap);rd=any(R[k]>1 for k in overlap)
    card='no_matches' if not overlap else ('many_to_many' if ld and rd else 'many_to_one' if ld else 'one_to_many' if rd else 'one_to_one')
    return dict(base,status='profiled',reason=None,metrics=dict(left_rows=ln,right_rows=rn,left_null_keys=lz,right_null_keys=rz,left_distinct_keys=len(L),right_distinct_keys=len(R),left_duplicate_rows=ln-lz-len(L),right_duplicate_rows=rn-rz-len(R),matched_distinct_keys=len(overlap),left_matched_rows=lmatched,right_matched_rows=rmatched,left_unmatched_nonnull_rows=ln-lz-lmatched,right_unmatched_nonnull_rows=rn-rz-rmatched,inner_join_pairs=pairs,matched_cardinality=card,left_rows_not_multiplied_for_inner_matches=not rd if overlap else None))
