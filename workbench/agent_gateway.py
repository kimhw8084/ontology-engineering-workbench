"""Transport-neutral read-only tool gateway for an approved MCP SDK adapter.
No claim of wire-level MCP compliance. Fixed principal and project, never supplied by a tool call.
"""
from .core import Invalid
from .studio import Denied
from .tri_source import shape
from .semantic_ir import validate_query

TOOLS={
 'ontology_query':('semantic.query','Find positive matches in the approved observed graph, with evidence. No arbitrary SQL or action execution.',{'patterns':{'type':'array','minItems':1,'maxItems':4,'items':{'type':'object','required':['subject','predicate','object'],'additionalProperties':False,'properties':{'subject':{'anyOf':[{'type':'string'},{'type':'object'}]},'predicate':{'type':'string'},'object':{'anyOf':[{'type':'string'},{'type':'object'}]}}}},'limit':{'type':'integer','minimum':1,'maximum':100}},['patterns']),
 'ontology_model_context':('model.context','Return explicitly reviewed business interpretations with supporting evidence; no authorization to perform actions.',{'element_ids':{'type':'array','items':{'type':'string'},'minItems':1,'maxItems':20},'release_sha256':{'type':'string'}},['element_ids']),
 'ontology_model_page':('model.page','Browse the current reviewed model. Interpretations are not observed facts.',{'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100},'release_sha256':{'type':'string'}},[]),
}
class Gateway:
    def __init__(self,service,principal,project):
        if project not in service.stores or service.stores[project].members.get(principal)!='viewer':raise Denied('Agent requires dedicated viewer identity')
        self.service=service;self.principal=principal;self.project=project
    def list_tools(self):
        return [dict(name=n,description=d,inputSchema=dict(type='object',properties=p,required=r,additionalProperties=False),annotations=dict(readOnlyHint=True,destructiveHint=False,openWorldHint=False)) for n,(_,d,p,r) in TOOLS.items()]
    def call(self,name,arguments):
        if name not in TOOLS:raise Invalid('Unknown or non-read-only tool')
        op,_,props,required=TOOLS[name];shape(arguments,required,set(props)-set(required))
        return self.service.call(self.principal,self.project,op,arguments)
