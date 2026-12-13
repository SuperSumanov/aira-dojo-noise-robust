"""Shared precedence: identity/framework faults outrank retryable backend faults."""
from pathlib import Path
import common as c
def is_recoverable(info):
    code=info.get('code','')
    return code.startswith('GPU_ENGINE_')or code in('early_transport_failure','tokenizer_transport','early_connection_timeout','service_exited','tokenizer_endpoint')
def rank(error):
    if isinstance(error,c.Fatal):return 2 if is_recoverable(c.error(error))else 3
    if isinstance(error,c.Exhausted):return 1
    if isinstance(error,c.CandidateError):return 0
    return 3
def strongest(errors):return max(errors,key=lambda x:(rank(x),str(x)))if errors else None
def signal_infos(root,epoch):return[c.rd(p)for p in sorted((Path(root)/'fatal-signals').glob(f'{epoch}-*.safe.json'))]
def worker_infos(run,phase,epoch):
    infos=signal_infos(Path(run)/phase,epoch)
    if phase=='search':infos+=signal_infos(Path(run)/'sampler-qualification',epoch)
    path=Path(run)/f'worker-{phase}-{epoch}.error.safe.json'
    if path.exists():infos.append(c.rd(path))
    return infos
def raise_infos(infos):
    if not infos:return
    chosen=max(infos,key=lambda x:(not is_recoverable(x),x.get('code','')))
    raise c.Fatal(chosen.get('code')or'worker_contract_'+chosen.get('type','unknown'))
