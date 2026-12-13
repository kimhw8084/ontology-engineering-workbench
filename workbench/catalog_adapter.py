"""Read-only metadata discovery from local synthetic SQLite fixtures. No row queries or SQL supplied by users."""
import sqlite3,pathlib,json,hashlib
from contextlib import closing
from urllib.parse import quote
from .core import Invalid

def snapshot(path,source_id,*,table_limit=2000,column_limit=50000):
    p=pathlib.Path(path).resolve(strict=True)
    if not p.is_file() or p.stat().st_size>256*1024*1024:raise Invalid('Invalid fixture database or byte budget exceeded')
    if not isinstance(source_id,str) or not source_id.strip() or len(source_id)>200:raise Invalid('Invalid source ID')
    # A consistent read transaction; no data rows, no attached databases or extensions.
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF');db.execute('BEGIN')
        tables=db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT ?",(table_limit+1,)).fetchall()
        if len(tables)>table_limit:raise Invalid('Table budget exceeded')
        result=[];count=0
        for (name,) in tables:
            cols=db.execute('SELECT cid,name,type,"notnull",pk,hidden FROM pragma_table_xinfo(?) ORDER BY cid',(name,)).fetchall()
            count+=len(cols)
            if count>column_limit:raise Invalid('Column budget exceeded')
            fk=db.execute('SELECT id,seq,"table","from","to",on_update,on_delete FROM pragma_foreign_key_list(?) ORDER BY id,seq',(name,)).fetchall()
            result.append(dict(name=name,columns=[dict(ordinal=c,name=n,declared_type=t,not_null=bool(nn),pk_position=pk,hidden=h) for c,n,t,nn,pk,h in cols],foreign_keys=[dict(group=i,position=s,target_table=t,source_column=f,target_column=to,on_update=u,on_delete=d) for i,s,t,f,to,u,d in fk]))
        db.rollback()
    return dict(schema_version='1.0',source_id=source_id,kind='sqlite_catalog',tables=result)

def claims_from_catalog(obj):
    """Physical metadata statements, never domain equivalence or actual join correctness."""
    def uri(*parts):return 'urn:oe:catalog:'+':'.join(quote(str(x),safe='') for x in parts)
    if obj.get('kind')!='sqlite_catalog' or obj.get('schema_version')!='1.0':raise Invalid('Unsupported catalog format')
    sid=obj['source_id']; names={t['name'] for t in obj['tables']}
    for i,t in enumerate(obj['tables']):
        tab=uri(sid,t['name']);loc=f'/tables/{i}'
        yield dict(subject=tab,predicate='physical_table',object=t['name']),loc+'/name'
        for j,col in enumerate(t['columns']):
            c=uri(sid,t['name'],col['name']);l=loc+f'/columns/{j}'
            yield dict(subject=tab,predicate='has_physical_column',object=c),l+'/name'
            yield dict(subject=c,predicate='declared_type',object=col['declared_type']),l+'/declared_type'
            if col['pk_position']:
                yield dict(subject=c,predicate='primary_key_position',object=col['pk_position']),l+'/pk_position'
        for j,f in enumerate(t['foreign_keys']):
            if f['target_table'] not in names:continue
            yield dict(subject=tab,predicate='declared_foreign_key_component',object=dict(f,target_table_id=uri(sid,f['target_table']))),loc+f'/foreign_keys/{j}'
