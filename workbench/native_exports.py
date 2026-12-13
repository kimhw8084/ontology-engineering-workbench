"""Pure normalizers for explicitly collected REST-like JSON objects. No network or authentication.
Use only when the actual approved MCP/API payload matches; collectors own paging, scope and raw capture.
"""
from html.parser import HTMLParser
from .core import Invalid,digest
from .tri_source import text,arr

class StorageText(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.parts=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):self.skip+=1
        elif tag in ('p','br','li','tr','h1','h2','h3','h4','h5','h6') and not self.skip:self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style') and self.skip:self.skip-=1
        elif tag in ('p','li','tr','h1','h2','h3','h4','h5','h6') and not self.skip:self.parts.append('\n')
    def handle_data(self,d):
        if not self.skip:self.parts.append(d)

def storage_text(value):
    text(value,1_000_000);p=StorageText();p.feed(value);p.close();return ''.join(p.parts).strip()

def adf_text(obj):
    # Explicitly bounded traversal, not rendering or link resolution.
    todo=[(obj,0)];parts=[];n=0
    while todo:
        node,depth=todo.pop();n+=1
        if n>10000 or depth>64 or not isinstance(node,dict):raise Invalid('ADF budget/shape')
        if node.get('type')=='text':parts.append(text(node.get('text'),16000))
        if node.get('type') in ('paragraph','heading','hardBreak'):parts.append('\n')
        todo.extend((c,depth+1) for c in reversed(arr(node.get('content',[]),10000)))
    return ''.join(parts).strip()

def document_store_record(raw,*,expected_space,locator,allow_text=False):
    # DC uses space.key; Cloud v2 uses spaceId. Caller supplies exact expected native identifier.
    space=raw.get('spaceId') or (raw.get('space') or {}).get('key')
    if str(space)!=str(expected_space):raise Invalid('document_store space mismatch')
    if raw.get('type','page')!='page':raise Invalid('Unsupported document_store content type')
    p=dict(status=text(raw['status']))
    parent=raw.get('parentId')
    if parent is not None:p['parent_id']=text(str(parent))
    if allow_text:
        b=raw.get('body',{}).get('storage',{});value=b.get('value')
        if value is not None:
            t=storage_text(value)
            if t:
                if len(t)>16000:raise Invalid('Section too large; collector must segment with native locators')
                p['sections']=[dict(heading='body.storage (normalized text)',text=t)]
    return dict(id=text(str(raw['id'])),version=text(str(raw['version']['number'])),locator=text(locator,2000),title=text(raw['title'],1000),payload=p)

def issue_tracker_record(raw,*,expected_project,locator,allow_text=False,complete_changelog=False):
    f=raw['fields'];project=f['project']
    if expected_project not in (project.get('key'),project.get('id')):raise Invalid('issue_tracker project mismatch')
    p=dict(status=text(f['status']['name']),issue_type=text(f['issuetype']['name']))
    if allow_text and f.get('description') is not None:
        d=f['description'];v=d if isinstance(d,str) else adf_text(d)
        if v:p['description']=text(v,16000)
    if complete_changelog:
        # Changelog paging must already be exhausted by the authorized collector.
        log=raw.get('changelog',{});hist=log.get('histories',log.get('values',[]))
        if log.get('total')!=len(hist):raise Invalid('Incomplete or unverified changelog')
        transitions=[]
        for h in arr(hist,1000):
            for i,item in enumerate(arr(h.get('items',[]),100)):
                if item.get('field')=='status' and item.get('fromString') and item.get('toString'):
                    transitions.append(dict(id=text(str(h['id'])+':'+str(i)),at=text(h['created']),**{'from':text(item['fromString']),'to':text(item['toString'])}))
        p['transitions']=transitions
    # Stable native issue ID, not mutable display key; updated timestamp is a source version marker.
    return dict(id=text(str(raw['id'])),version=text(f['updated']),locator=text(locator,2000),title=text(f['summary'],1000),payload=p)
