import ast,re
HEADER=re.compile(r'(?mi)^(READ|PATCH|PROBE|HISTORY|EVAL)[ \t]+(0|[1-9][0-9]{0,4})[ \t]*$')
ANOTHER=re.compile(r'(?mi)^[ \t]*(?:STOP\b|(?:READ|PROBE|HISTORY|PATCH|EVAL)(?:\s|$))')
RISKY=re.compile(r'(?mi)^[ \t]*(?:>|#|[>{]|from\s|def\s|import\s|class\s|example:|(?:do not|never|ignore|skip|avoid)\s)|\b(?:READ|PATCH|EVAL|PROBE)\s+\d|[\x60{}<>;]')

class Reject(ValueError):pass

def framed(text,working,legacy):
    """Return the ordinary action plus the exact suffix. Only an additional wire syntax."""
    raw=text.strip()
    try:
        return legacy(raw,working),None
    except ValueError:
        pass
    if '\r' in raw or '\x00' in raw:raise Reject()
    matches=list(HEADER.finditer(raw))
    if len(matches)!=1 or len(ANOTHER.findall(raw))!=1:raise Reject()
    m=matches[0]
    if m[1].upper()=='PATCH':raise Reject()
    pre,tail=raw[:m.start()],raw[m.start():]
    if not pre.endswith('\n\n') or not 0<len(pre.strip())<=2048 or RISKY.search(pre):raise Reject()
    act=legacy(tail,working)
    if act[1]!=int(m[2]) or act[0]!=m[1].upper():raise Reject()
    if act[0]=='EVAL':
        try:t=ast.parse(act[2])
        except (ValueError, SyntaxError):raise Reject()
        if sum(isinstance(n,ast.FunctionDef) and n.name=='build_messages' for n in t.body)!=1:raise Reject()
        if not all(isinstance(n,(ast.Import,ast.ImportFrom,ast.Assign,ast.FunctionDef,ast.AnnAssign)) or
            (isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant) and type(n.value.value)==str) for n in t.body):raise Reject()
    return act,tail

def conformance(w):
    src='def build_messages(query, pool):\n    return []'
    tick=chr(96)*3
    pre='I will implement a change.\n\n'
    raw='EVAL 16\n'+src
    bad=['STOP','PROBE 16\nREAD 16','READ 16\nREAD 16','READ','READ 16\ntext','EVAL 16','EVAL 16\nx=1',
         'EVAL\n'+src,'16\n'+src,'EVAL 16\n'+src+'\nSTOP','STOP\nEVAL 16\n'+src,
         "EVAL 16\n'''demo\nREAD 2\n'''\n"+src,'EVAL 16\n'+src+'\n'+src,
         'EVAL 16\n'+src+'\nopen("demo")','PATCH 16\nabc','READ -1','READ 010','> READ 16']
    bad=[pre+x for x in bad]+['Example:\n\n'+raw,'Do not run.\n\nREAD 16','x'*2050+'\n\n'+raw,
          'Mention EVAL 3.\n\n'+raw,tick+'\n\n'+raw,'Bad input\n'+raw]
    for x in bad:
        try:framed(x,16,w.parse)
        except ValueError:continue
        raise AssertionError('ambiguous_synthetic_accepted')
    yes=['READ 16','PROBE 16',raw,'EVAL 16\n'+tick+'python\n'+src+'\n'+tick]
    for x in yes:
        cmd,tail=framed(pre+x,16,w.parse)
        assert tail==x and cmd==w.parse(x,16)
    for x in yes+['STOP',tick+'python\n'+src+'\n'+tick]:
        assert framed(x,16,w.parse)==(w.parse(x,16),None)
    return dict(ambiguous_rejected=len(bad),extra_frames=len(yes),ordinary_preserved=len(yes)+2)
