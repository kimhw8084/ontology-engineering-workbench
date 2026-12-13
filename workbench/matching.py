"""Conservative synthetic schema match screen. Results are proposals, never merges."""
import re

def normalized(s):return re.sub(r'[^a-z0-9]','',s.lower())
def signals(a,b):
    lexical=normalized(a['name'])==normalized(b['name'])
    required=('entity','grain','type','unit','namespace')
    semantic=all(k in a and k in b and a[k] is not None and b[k] is not None and a[k]==b[k] for k in required)
    # IDs must carry a declared common identifier domain; a shared name is insufficient.
    declared=bool(a.get('identifier_domain')) and a.get('identifier_domain')==b.get('identifier_domain') and b.get('unique') is True and a.get('nullable') is False
    return dict(lexical=lexical,semantic=semantic,declared=declared)
def screen(a,b,mode='combined'):
    s=signals(a,b)
    if mode=='name':return s['lexical']
    if mode=='shape':return s['semantic']
    if mode=='combined':return s['semantic'] and s['declared']
    raise ValueError('Unknown matching mode')
