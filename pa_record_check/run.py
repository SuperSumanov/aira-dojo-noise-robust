"""Local four-case controller. Input and statement hashes must match before use."""
import time
START=time.monotonic()
from pathlib import Path
import json, os, subprocess, sys
from ctypes import WinDLL, c_wchar_p, c_uint
CODE=Path(__file__).resolve().parent
sys.path.insert(0,str(CODE))
from isolate import PIN, FILE_DIGEST, BLOB, PARTS, raw, sha, prepare, trial, need
from checks import compare, tests, locked_reader
from limits import job

FILES=["run.py","isolate.py","reader.py","checks.py","limits.py","README.md"]
SPEC="ordered-empty-two-v1"
OUT=None

def local_path(p):
    candidate=Path(p).absolute()
    need(len(candidate.drive)==2 and candidate.drive[1]==":","LOCAL_DRIVE")
    drive=WinDLL("kernel32",use_last_error=True).GetDriveTypeW
    drive.argtypes=[c_wchar_p]
    drive.restype=c_uint
    need(drive(candidate.anchor)==3,"FIXED_DRIVE")
    resolved=candidate.resolve()
    need(resolved.drive.lower()==candidate.drive.lower(),"DRIVE_CHANGE")
    return resolved

def paths(repo,out):
    source=local_path(repo)
    dest=local_path(out)
    need(source.is_dir() and dest.parent.is_dir() and dest.name not in ("",".",".."),"PATHS")
    need(not dest.is_relative_to(source) and not dest.is_relative_to(CODE),"OVERLAP")
    need(not os.path.lexists(dest) and not os.path.lexists(out),"EXISTING_OUTPUT")
    return source,dest

def elapsed():return time.monotonic()-START
def manifest():return {name:sha((CODE/name).read_bytes()) for name in FILES}

def freeze(name,record):
    buf=raw(record)
    need(len(buf)<=65536,"FILE_SIZE")
    p=OUT/name
    with p.open("xb") as handle:
        handle.write(buf)
        handle.flush()
        os.fsync(handle.fileno())
    need(p.read_bytes()==buf,"READBACK")
    return sha(buf)

def final_check(name,body):
    key=freeze(name,body)
    obj=json.loads((OUT/name).read_bytes())
    need(sha(raw(obj))==key and obj==body,"COMMITMENT")
    return key

def restrict(code):
    active=[False]
    def hook(event,args):
        if not active[0]:return
        if event=="exec":
            if not any(args[0] is c for c in code.values()):raise PermissionError("UNAPPROVED")
        elif event in ("import","compile","open","os.system","os.exec","os.spawn","os.listdir",
                       "os.scandir","subprocess.Popen","socket.connect","socket.bind","socket.__new__",
                       "ctypes.dlopen","os.remove","os.rename","os.mkdir","os.chdir"):
            raise PermissionError("BLOCKED")
    sys.addaudithook(hook)
    return active

def controller(repo):
    OUT.mkdir()
    progress=["not_started"]*4
    phase="precheck"
    started=0
    try:
        measure=job()
        files=manifest()
        need(sys.version.split()[0]=="3.13.4" and sys.flags.no_site and sys.flags.isolated
             and sys.dont_write_bytecode,"ENV")
        env={k:v for k,v in os.environ.items() if k.upper() in (
            "SYSTEMROOT","WINDIR","SYSTEMDRIVE","COMSPEC","PATH","PATHEXT","LANG")}
        no_network=dict(env,GIT_NO_LAZY_FETCH="1",GIT_TERMINAL_PROMPT="0",
                        GIT_ALLOW_PROTOCOL="",GIT_NO_REPLACE_OBJECTS="1",GIT_OPTIONAL_LOCKS="0")
        pre=final_check("selfcheck.json",tests())
        def ask(packet,end):
            left=min(3,end-elapsed())
            need(left>0,"READER_LIMIT")
            p=subprocess.run([sys.executable,"-I","-B","-S",str(CODE/"reader.py"),"--fixed-two"],cwd=CODE,
                             input=packet,capture_output=True,timeout=left,env=env)
            need(p.returncode==0 and not p.stderr and len(p.stdout)<512,"READER")
            out=json.loads(p.stdout)
            need(set(out)=={"first","reconstructed","latest","lowest_warmup"} and
                 all(v is None or type(v) is int and v in (1,2) for v in out.values()),"OUTPUT_KEYS")
            measure()
            return out
        need(all(v is None for v in ask(b"{}",30).values()),"NEGATIVE")
        phase="assembly"
        code=prepare(repo,no_network)
        ready=measure()
        active=restrict(code)
        need(elapsed()<30,"ASSEMBLY_CLOCK")
        initial=elapsed()
        deadline=initial+40
        packets=[]
        observations=[]
        answers=[]
        phase="host"
        for i,(cv,bug) in enumerate(((.125,False),(None,False),(.25,False),(.125,True))):
            need(elapsed()<deadline,"HOST_DEADLINE")
            progress[i]="entered"
            started+=1
            active[0]=True
            try:
                thin,rich,observation=trial(code,cv,bug)
            finally:
                active[0]=False
            progress[i]="projected"
            observations.append(observation)
            packets.append((thin,rich))
        phase="reader"
        for i,(thin,rich) in enumerate(packets):
            need(sha((CODE/"reader.py").read_bytes())==files["reader.py"],"READER_DRIFT")
            answers.append((ask(thin,deadline),ask(rich,deadline)))
            progress[i]="reader_returned"
        before=elapsed()
        locked=freeze("reader.json",dict(inputs=[[sha(a),sha(b)] for a,b in packets],
                                         answers=answers,locked_at=before))
        readers_done=elapsed()
        need(readers_done<deadline,"CASE_LIMIT")
        phase="compare"
        sealed=(OUT/"reader.json").read_bytes()
        need(manifest()==files,"SEAL")
        result=compare(packets,locked_reader(sealed,locked,packets),observations)
        need(os.getpid()>0 and started==4,"COUNT")
        result.update(status="function_only",submitted_keys="given",precheck=pre,reader_receipt=locked,
                      original=dict(pin=PIN,blob=BLOB,file_sha=FILE_DIGEST,parts=PARTS),
                      fixture=SPEC,version=sha(raw(files)),files=files,interpreter=sys.version.split()[0],
                      pre_s=initial,case_s=readers_done-initial,terminal_s=elapsed()-readers_done,
                      cost=measure(),before_cases=ready,source_writes=0,outputs_transferred=0)
        result["original"]["parts"]={str(a):list(b) for a,b in PARTS.items()}
        receipt=final_check("summary.json",result)
        need(elapsed()-readers_done<19 and elapsed()<89,"END_LIMIT")
        freeze("closed.json",dict(status="four_cases",sha256=receipt,total_s=elapsed(),cost=measure()))
        print("CLOSED",result["version"],receipt,round(elapsed(),4),flush=True)
    except Exception as exc:
        code=str(exc) if type(exc) is ValueError and str(exc).isupper() and len(str(exc))<32 else type(exc).__name__
        trace=[]
        tb=exc.__traceback__
        while tb is not None:
            name=Path(tb.tb_frame.f_code.co_filename).name
            if name in FILES:trace.append([name,tb.tb_lineno])
            tb=tb.tb_next
        failure=dict(phase=phase,cases=progress,started=started,reason=code,
                     wall_s=elapsed(),cpu_s=time.process_time(),trace=trace)
        freeze("failed.json",failure)
        print("STOPPED",phase,code,trace,flush=True)
        return 1
    return 0

if __name__=="__main__":
    if sys.argv[1:]==["--identity"]:
        print(sha(raw(manifest())))
    elif len(sys.argv)==6 and sys.argv[1:3]==["--once","--repo"] and sys.argv[4]=="--out":
        try:
            source,OUT=paths(sys.argv[3],sys.argv[5])
            sys.exit(controller(source))
        except Exception:
            raise SystemExit("STOPPED: local path or output unavailable")
    else:raise SystemExit("Use --once --repo LOCAL_REPOSITORY --out NEW_DIRECTORY")
