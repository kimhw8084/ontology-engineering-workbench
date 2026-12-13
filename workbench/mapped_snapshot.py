"""Trusted-local, single-table semantic projection, bounded exact filtering.
Not a corporate connector. Operator must independently attest all rows/columns and snapshot provenance.
Never exposes arbitrary SQL, joins, implicit coercions or unreviewed mappings.
"""
from pathlib import Path
from contextlib import closing,contextmanager
from dataclasses import dataclass
import hashlib,tempfile,sqlite3,math
from .core import Invalid
from .tri_source import shape,arr,text
from .join_profile import _identifier
from .semantic_ir import typed

TYPES={'string':{'TEXT'},'integer':{'INTEGER'},'number':{'REAL','FLOAT','DOUBLE'},'boolean':{'BOOLEAN'}}
MAX_BYTES=256*1024*1024


@dataclass(frozen=True)
class _VerifiedSnapshot:
    path: Path
    sha256: str
    connection: object


@contextmanager
def verified_snapshot(snapshot,expected_sha256):
    """Copy and fingerprint one trusted immutable snapshot for a multi-table read."""
    source=Path(snapshot)
    if source.is_symlink() or not source.is_file() or source.stat().st_size>MAX_BYTES or any(Path(str(source)+x).exists() for x in ('-wal','-journal')):raise Invalid('Snapshot not standalone')
    with tempfile.TemporaryDirectory(prefix='oe-query-snapshot-') as temporary:
        path=Path(temporary)/'snapshot.sqlite';h=hashlib.sha256();size=0
        with source.open('rb') as f,path.open('xb') as out:
            while chunk:=f.read(1024*1024):
                size+=len(chunk)
                if size>MAX_BYTES:raise Invalid('Snapshot budget exceeded')
                h.update(chunk);out.write(chunk)
        if h.hexdigest()!=expected_sha256:raise Invalid('Snapshot hash mismatch')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF')
            yield _VerifiedSnapshot(path,expected_sha256,db)

def read_projection(approved,compiled,*,snapshot,grant,properties,filters=None,row_limit=10000,limit=100):
    # Caller supplies trusted grant; not an API payload. Reviewed model and compiled state
    # must come from trusted store, not user data.
    if approved.get('status')!='reviewed_interpretation' or approved['model']['source_digest']!=compiled['sha256']:raise Invalid('Current reviewed model required')
    shape(grant,('release_sha256','snapshot_sha256','table','native_table','source_sha256','authorization_ref','columns','all_rows_authorized'))
    if grant['release_sha256']!=approved['release_sha256'] or grant['all_rows_authorized'] is not True:raise Invalid('Snapshot authorization missing')
    if type(row_limit)!=int or not 1<=row_limit<=100000 or type(limit)!=int or not 1<=limit<=100:raise Invalid('Invalid row budget')
    props=arr(properties,32)
    if not props or any(not isinstance(x,str) for x in props) or len(set(props))!=len(props):raise Invalid('Invalid property list')
    filters={} if filters is None else filters
    if not isinstance(filters,dict) or not set(filters)<=set(props):raise Invalid('Only projected property filters allowed')
    elements={x['id']:x for x in approved['model']['elements']};records={r['id']:r for r in compiled['records']};rid=grant['native_table'];record=records.get(rid)
    if not record or record['kind']!='catalog' or record['sha256']!=grant['source_sha256'] or record['authorization_ref']!=grant['authorization_ref']:raise Invalid('Source snapshot binding mismatch')
    facts=compiled['facts'];evidence={e['id']:e for e in compiled['evidence']};cols={f['object']['value']:f for f in facts if f['predicate']=='has_physical_column' and f['subject']['value']==rid};metadata={(f['subject']['value'],f['predicate']):f for f in facts if f['predicate'] in ('declared_type','declared_unit')};reviewed=set(approved['published_fact_ids'])
    mappings={};names={}
    for p in props:
        if p not in elements or elements[p]['kind']!='property':raise Invalid('Unknown property')
        spec=elements[p]['spec'];kind=spec['value_type'];matches=[x for x in elements.values() if x['kind']=='mapping' and x['spec']['property']==p]
        if len(matches)!=1:raise Invalid('Ambiguous or missing mapping')
        col=matches[0]['spec']['physical_column'];f=cols.get(col)
        tf=metadata.get((col,'declared_type'));uf=metadata.get((col,'declared_unit'))
        if f is None or kind not in TYPES or not tf or tf['id'] not in reviewed or tf['object']['value'].upper() not in TYPES[kind] or (uf and uf['id'] not in reviewed) or spec['unit']!=(uf['object']['value'] if uf else None):raise Invalid('Unverified physical type or unit')
        # Exact column grant binds physical source column URI to local column name.
        if col not in grant['columns']:raise Invalid('Column access denied')
        if len(f['evidence_ids'])!=1 or evidence[f['evidence_ids'][0]]['observed'].get('name')!=grant['columns'][col]:raise Invalid('Physical column grant does not match source evidence')
        names[p]=grant['columns'][col];_identifier(names[p]);mappings[p]=(kind,matches[0]['id'])
    if len({elements[p]['spec']['domain'] for p in props})!=1:raise Invalid('Cross-concept projection is unsupported')
    if len(set(names.values()))!=len(names):raise Invalid('Duplicate physical projection')
    for p,v in filters.items():
        if typed(v)['kind']!=mappings[p][0]:raise Invalid('Filter type mismatch')
    verified=isinstance(snapshot,_VerifiedSnapshot)
    source=snapshot.path if verified else Path(snapshot)
    if verified:
        if snapshot.sha256!=grant['snapshot_sha256'] or source.is_symlink() or not source.is_file():raise Invalid('Snapshot hash mismatch')
    elif source.is_symlink() or not source.is_file() or source.stat().st_size>MAX_BYTES or any(Path(str(source)+x).exists() for x in ('-wal','-journal')):raise Invalid('Snapshot not standalone')

    def project(connection):
        rows=[];matched=0;scanned=0;table=grant['table'];_identifier(table)
        close_db=not isinstance(connection,sqlite3.Connection)
        db=sqlite3.connect(connection.as_uri()+'?mode=ro&immutable=1',uri=True) if close_db else connection
        try:
            db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF')
            tinfo=db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?",(table,)).fetchone()
            if not tinfo or not tinfo[0] or not tinfo[0].lstrip().upper().startswith('CREATE TABLE') or table.lower().startswith('sqlite_'):raise Invalid('Ordinary table required')
            available={r[0]:r[1].upper() for r in db.execute('SELECT name,type FROM pragma_table_xinfo(?) WHERE hidden=0',(table,))}
            if any(available.get(names[p]) not in TYPES[mappings[p][0]] for p in props):raise Invalid('Snapshot type mismatch')
            allowed=set(names.values())
            def auth(action,a,b,schema,origin):
                return sqlite3.SQLITE_OK if action==sqlite3.SQLITE_SELECT or (action==sqlite3.SQLITE_READ and schema=='main' and not origin and a==table and b in allowed) or (action==sqlite3.SQLITE_FUNCTION and b=='length') else sqlite3.SQLITE_DENY
            db.set_authorizer(auth);ticks=0
            def progress():
                nonlocal ticks
                ticks+=1;return int(ticks>20000)
            db.set_progress_handler(progress,1000)
            fields=','.join(f'CASE WHEN length({_identifier(names[p])})>4096 THEN NULL ELSE {_identifier(names[p])} END,length({_identifier(names[p])})' for p in props)
            try:
                for raw in db.execute(f'SELECT {fields} FROM {_identifier(table)} LIMIT ?',(row_limit+1,)):
                    scanned+=1
                    if scanned>row_limit:return dict(status='abstain',reason='row_budget_exceeded',rows=[],execution_authorized=False)
                    if any(x is not None and x>4096 for x in raw[1::2]):return dict(status='abstain',reason='value_budget_exceeded',rows=[],execution_authorized=False)
                    values={}
                    for p,v in zip(props,raw[::2]):
                        kind=mappings[p][0]
                        if v is None:
                            if elements[p]['spec']['required']:return dict(status='abstain',reason='required_property_null',rows=[],execution_authorized=False)
                        elif kind=='boolean' and type(v)==int and v in (0,1):v=bool(v)
                        elif (kind=='string' and type(v)==str and len(v.encode())<=4096) or (kind=='integer' and type(v)==int) or (kind=='number' and type(v) in (float,int) and (type(v)==int or math.isfinite(v))):pass
                        else:return dict(status='abstain',reason='runtime_type_mismatch',rows=[],execution_authorized=False)
                        values[p]=v
                    if all(type(values[p])==type(v) and values[p]==v for p,v in filters.items()):
                        matched+=1
                        if len(rows)<limit:rows.append(values)
            except sqlite3.DatabaseError as e:raise Invalid('Snapshot query denied or failed') from e
            finally:
                db.set_authorizer(None);db.set_progress_handler(None,0)
            return dict(status='observed_snapshot_projection',rows=rows,total=matched,truncated=matched>limit,scanned=scanned,snapshot_sha256=grant['snapshot_sha256'],release_sha256=approved['release_sha256'],mapping_ids=[mappings[p][1] for p in props],source_id=rid,semantics='exact_type_single_table_no_order_guarantee',execution_authorized=False)
        finally:
            if close_db:db.close()

    if verified:return project(snapshot.connection)
    with tempfile.TemporaryDirectory() as t:
        path=Path(t)/'snapshot.sqlite';h=hashlib.sha256();size=0
        with source.open('rb') as f,path.open('xb') as out:
            while chunk:=f.read(1024*1024):
                size+=len(chunk)
                if size>MAX_BYTES:raise Invalid('Snapshot budget exceeded')
                h.update(chunk);out.write(chunk)
        if h.hexdigest()!=grant['snapshot_sha256']:raise Invalid('Snapshot hash mismatch')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            return project(db)
