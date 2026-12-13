"""Location-neutral constants and write-once receipts, without any deployment launcher."""
import hashlib, json, os, secrets, sys, time, traceback
from pathlib import Path

assert __debug__
D = Path(os.environ.get('AGENT_REVIEW_DATA', Path(__file__).resolve().parent / 'offline'))
PORT = {name: 0 for name in ('qual', 'run1', 'run2')}  # inject a service only in an isolated deployment
SEED={'qual':913121,'run1':26121371,'run2':26121391}
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def rd(p):return json.loads(Path(p).read_bytes())
def safeerr(e):return dict(error=type(e).__name__,frames=[(Path(x.filename).name,x.name,x.lineno) for x in traceback.extract_tb(e.__traceback__)[-7:]])
def save(p,v):
    tmp=p.with_name('.'+p.name+'.'+secrets.token_hex(6))
    try:
        with tmp.open('x') as f:
            json.dump(v,f,sort_keys=True,allow_nan=False,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.link(tmp,p)
    finally:
        if tmp.exists():tmp.unlink()
