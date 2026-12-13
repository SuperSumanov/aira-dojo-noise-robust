"""Container-side code, not a security boundary. Never run untrusted builders on the host."""
import ast,copy,hashlib,json,math,os,random,signal,sys,traceback
from pathlib import Path
from article_identity import article_key
ALLOWED={'re','math','random','statistics','collections','itertools','heapq','unicodedata','typing'}
def validate(source):
    t=ast.parse(source);assert len(source)<=50000,'source_limit'
    assert any(isinstance(n,ast.FunctionDef) and n.name=='build_messages' for n in t.body),'missing_build_messages'
    for n in ast.walk(t):
        if isinstance(n,(ast.Global,ast.Nonlocal,ast.ClassDef,ast.AsyncFunctionDef,ast.Await)):raise ValueError('unsupported_mutable_or_async_construct')
        if isinstance(n,ast.Name) and n.id.startswith('__'):raise ValueError('dunder_name')
        if isinstance(n,ast.Attribute) and n.attr.startswith('_'):raise ValueError('private_attribute')
        if isinstance(n,ast.Import):assert all(a.name in ALLOWED for a in n.names),'import_not_allowed'
        if isinstance(n,ast.ImportFrom):assert n.module in ALLOWED and n.level==0 and all(not x.name.startswith('_') for x in n.names),'import_not_allowed'
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name):assert n.func.id not in {'open','eval','exec','compile','getattr','setattr','delattr','globals','locals','vars','input','breakpoint','help'},'unsafe_call'
    return compile(t,'<candidate>','exec')
def run(source,queries,pool,seed):
    code=validate(source);builtins={}
    import builtins as bi
    for k in ['abs','all','any','bool','dict','enumerate','filter','float','int','isinstance','len','list','map','max','min','next','range','reversed','round','set','slice','sorted','str','sum','tuple','zip','ord','chr','divmod','pow','hash','ValueError','TypeError','Exception','KeyError','IndexError','AttributeError','RuntimeError','ZeroDivisionError','NameError','StopIteration','AssertionError']:builtins[k]=getattr(bi,k)
    def safe_import(name,*args,**kwargs):
        if name not in ALLOWED:raise ImportError('module_not_allowed')
        return __import__(name,*args,**kwargs)
    builtins['__import__']=safe_import
    out=[];article_keys={p['context']:article_key(p['context'])for p in pool}
    for q in queries:
        assert set(q)=={'row_index','context','question','language'}
        target_key=article_key(q['context'])
        eligible=[x for x in pool if article_keys[x['context']]!=target_key]
        assert all(article_keys[x['context']]!=target_key for x in eligible)
        a,b=copy.deepcopy(q),copy.deepcopy(eligible);before=json.dumps([a,b],sort_keys=True,ensure_ascii=False)
        random.seed(seed+q['row_index']);ns={'__builtins__':builtins};exec(code,ns);messages=ns['build_messages'](a,b)
        assert json.dumps([a,b],sort_keys=True,ensure_ascii=False)==before,'mutated_inputs'
        assert isinstance(messages,list) and 1<=len(messages)<=32,'message_count'
        for m in messages:assert isinstance(m,dict) and set(m)=={'role','content'} and m['role'] in ('system','user','assistant') and isinstance(m['content'],str) and len(m['content'])<=250000,'message_schema'
        assert messages[-1]['role']=='user' and any(q['question'] in m['content'] for m in messages),'missing_target_question'
        out.append({'row_index':q['row_index'],'messages':messages})
    return out
def main():
    import resource
    seconds=int(os.environ.get('BUILDER_CPU_SECONDS','120'));assert 1<=seconds<=120
    resource.setrlimit(resource.RLIMIT_CPU,(seconds,seconds+1));resource.setrlimit(resource.RLIMIT_AS,(4*1024**3,4*1024**3));signal.alarm(seconds+3)
    r=Path('/work');data=json.loads((r/'input.private.json').read_bytes());source=(r/'candidate.private.py').read_text()
    reserved=set(data['reserved_article_keys'])
    assert not({article_key(p['context'])for p in data['pool']}&reserved),'reserved_article_in_pool'
    assert os.environ.get('PYTHONHASHSEED')==str(data['seed'])
    with (r/'started.safe.json').open('x') as f:json.dump({'started':True,'CPU_seconds':seconds},f)
    try:out={'valid':True,'rows':run(source,data['queries'],data['pool'],data['seed'])}
    except Exception as e:out={'valid':False,'error':{'type':type(e).__name__,'message':str(e)[:3000],'frames':[{'fn':x.name,'line':x.lineno} for x in traceback.extract_tb(e.__traceback__)[-5:]]}}
    with (r/'output.private.json').open('x') as f:json.dump(out,f,ensure_ascii=False);f.write('\n')
