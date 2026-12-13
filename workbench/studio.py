"""Project-scoped model authoring reference. Trusted caller identities only; NOT an authentication provider."""
import json,re,sqlite3
from contextlib import closing,contextmanager
from .core import Invalid,Conflict,canonical,digest
ID=re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,95}\Z')
ROLES={'viewer':0,'author':1,'reviewer':2,'admin':3}
KINDS={'class','property','relation'}
class Denied(PermissionError):pass
class Studio:
    def __init__(self,path):
        self.path=str(path)
        with self.db() as d:d.executescript('''CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,revision INTEGER NOT NULL,body TEXT NOT NULL); CREATE TABLE IF NOT EXISTS members(project TEXT,principal TEXT,role TEXT,PRIMARY KEY(project,principal)); CREATE TABLE IF NOT EXISTS audit(project TEXT,revision INTEGER,principal TEXT,action TEXT,body TEXT,PRIMARY KEY(project,revision));''')
    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path,timeout=5)) as d:
            with d:yield d
    def provision(self,project,members):
        # Trusted deployment bootstrap only; no public endpoint. Never overwrites membership.
        if not ID.fullmatch(project) or not members or any(not ID.fullmatch(p) or r not in ROLES for p,r in members.items()) or 'admin' not in members.values():raise Invalid('Invalid project or membership')
        with self.db() as d:
            d.execute('INSERT INTO projects VALUES(?,0,?)',(project,canonical({'elements':[],'status':'draft'})))
            d.executemany('INSERT INTO members VALUES(?,?,?)',[(project,p,r) for p,r in members.items()])
    def authorize(self,d,project,principal,role):
        row=d.execute('SELECT role FROM members WHERE project=? AND principal=?',(project,principal)).fetchone()
        if not row or ROLES[row[0]]<ROLES[role]:raise Denied('Project access denied')
        return row[0]
    def read(self,project,principal):
        with self.db() as d:
            d.execute('BEGIN');role=self.authorize(d,project,principal,'viewer');r,b=d.execute('SELECT revision,body FROM projects WHERE id=?',(project,)).fetchone()
            return dict(project=project,revision=r,role=role,model=json.loads(b))
    def change(self,project,principal,expected,action,element=None,reason=None,*,generated=None):
        with self.db() as d:
            d.execute('BEGIN IMMEDIATE');role=self.authorize(d,project,principal,'reviewer' if action=='review_design' else 'author');r,b=d.execute('SELECT revision,body FROM projects WHERE id=?',(project,)).fetchone()
            if type(expected)!=int or expected!=r:raise Conflict('Studio revision changed')
            m=json.loads(b); pending=set(m.get('pending_contributors',[])); elements={e['id']:e for e in m['elements']}
            if action=='generate':
                # Only the trusted service supplies generated physical proposals; no raw caller JSON.
                if not generated or not generated['elements']:raise Invalid('No physical catalog candidates')
                additions=generated['elements'];keys={e['id'] for e in additions}
                if len(keys)!=len(additions) or keys & set(elements):raise Invalid('Generated IDs overlap existing design; no overwrite')
                if len(elements)+len(additions)>10000:raise Invalid('Element budget exceeded')
                for e in additions:elements[e['id']]=dict(e,author=principal)
                m={'elements':sorted(elements.values(),key=lambda e:e['id']),'status':'draft','catalog_snapshot':generated['source_versions'],'unmapped_types':generated['unmapped_types']}
            elif action=='upsert':
                if not isinstance(element,dict) or set(element)-{'id','kind','label','description','domain','range'}:raise Invalid('Invalid element shape')
                eid=element.get('id','');kind=element.get('kind');label=element.get('label','');description=element.get('description','')
                if not isinstance(eid,str) or not ID.fullmatch(eid) or kind not in KINDS or not isinstance(label,str) or not label.strip() or len(label)>200 or not isinstance(description,str) or len(description)>2000:raise Invalid('Invalid element')
                if kind=='class' and ('domain'in element or 'range'in element):raise Invalid('Class has no domain or range')
                if kind!='class':
                    if elements.get(element.get('domain'),{}).get('kind')!='class':raise Invalid('Domain must be an existing class')
                    if kind=='relation' and elements.get(element.get('range'),{}).get('kind')!='class':raise Invalid('Relation range must be an existing class')
                    if kind=='property' and element.get('range') not in ('string','integer','decimal','boolean','dateTime'):raise Invalid('Unsupported datatype')
                if eid in elements and elements[eid]['kind']!=kind:raise Invalid('Element kind is immutable')
                if len(elements)>=10000 and eid not in elements:raise Invalid('Element budget exceeded')
                previous=elements.get(eid,{})
                updated=dict(element,author=principal,contributors=sorted(set(previous.get('contributors',[previous.get('author',principal)]))|{principal}))
                # Keep historical derivation, not an assertion that edited semantics are supported.
                if previous.get('evidence_ids'):
                    for k in ('source_claim_ids','evidence_ids'):updated[k]=previous[k]
                    updated['binding_status']='historical_derivation_requires_revalidation'
                elements[eid]=updated
                m={**{k:m[k] for k in ('catalog_snapshot','unmapped_types') if k in m},'elements':sorted(elements.values(),key=lambda e:e['id']),'status':'draft'}
            elif action=='delete':
                if not isinstance(element,str) or element not in elements:raise Invalid('Unknown element')
                if any(e.get('domain')==element or e.get('range')==element for e in elements.values()):raise Invalid('Referenced element cannot be deleted')
                del elements[element];m={**{k:m[k] for k in ('catalog_snapshot','unmapped_types') if k in m},'elements':sorted(elements.values(),key=lambda e:e['id']),'status':'draft'}
            elif action=='review_design':
                if not elements or not isinstance(reason,str) or not reason.strip() or len(reason)>1000:raise Invalid('Nonempty model and review reason required')
                if principal in pending or any(principal in e.get('contributors',[e['author']]) for e in elements.values()):raise Denied('Independent design reviewer required')
                m.update(status='design_reviewed_not_certified',reviewer=principal,reason=reason.strip(),design_sha256=digest(m['elements']))
            else:raise Invalid('Unsupported studio action')
            m['pending_contributors']=[] if action=='review_design' else sorted(pending|{principal})
            body=canonical(m);d.execute('UPDATE projects SET revision=?,body=? WHERE id=?',(r+1,body,project));d.execute('INSERT INTO audit VALUES(?,?,?,?,?)',(project,r+1,principal,action,body))
        return dict(project=project,revision=r+1,role=role,model=m)
