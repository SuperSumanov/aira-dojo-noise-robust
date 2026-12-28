"""Bound the controller, local object reader and anonymous consumer processes."""
import ctypes as ct
import time
from ctypes import wintypes as w

def job():
    k=ct.WinDLL("kernel32",use_last_error=True)
    size=ct.c_size_t
    class Limits(ct.Structure):
        _fields_=[("times",ct.c_int64*2),("flags",w.DWORD),("low",size),("high",size),
                  ("n",w.DWORD),("bits",size),("priority",w.DWORD),("schedule",w.DWORD),
                  ("io",ct.c_uint64*6),("pm",size),("jm",size),("pp",size),("peak",size)]
    class Accounting(ct.Structure):
        _fields_=[("used",ct.c_int64*4),("faults",w.DWORD),("count",w.DWORD),
                  ("active",w.DWORD),("terminated",w.DWORD)]
    def call(name,args,ret=w.BOOL):
        fn=getattr(k,name)
        fn.argtypes=args
        fn.restype=ret
        def run(*argv):
            r=fn(*argv)
            if not r: raise RuntimeError("OS_LIMIT")
            return r
        return run
    ptr=ct.c_void_p
    proc=call("GetCurrentProcess",[],ptr)()
    h=call("CreateJobObjectW",[ptr,ptr],ptr)(None,None)
    a,b=size(),size()
    read_mask=call("GetProcessAffinityMask",[ptr,ptr,ptr])
    read_mask(proc,ct.byref(a),ct.byref(b))
    cfg=Limits()
    cfg.n=4
    cfg.jm=512*1024**2
    cfg.bits=a.value&-a.value
    cfg.flags=0x2218
    call("SetProcessAffinityMask",[ptr,size])(proc,cfg.bits)
    call("SetInformationJobObject",[ptr,ct.c_int,ptr,w.DWORD])(h,9,ct.byref(cfg),ct.sizeof(cfg))
    call("AssignProcessToJobObject",[ptr,ptr])(h,proc)
    query=call("QueryInformationJobObject",[ptr,ct.c_int,ptr,w.DWORD,ptr])
    def snapshot():
        r=Limits()
        acct=Accounting()
        stop=time.monotonic()+.5
        while True:
            query(h,1,ct.byref(acct),ct.sizeof(acct),None)
            if acct.active==1: break
            if time.monotonic()>=stop: raise RuntimeError("DRAIN")
            time.sleep(.005)
        query(h,9,ct.byref(r),ct.sizeof(r),None)
        read_mask(proc,ct.byref(a),ct.byref(b))
        if not (a.value==r.bits==cfg.bits and r.jm==cfg.jm and r.n==cfg.n and
                r.peak<=r.jm and not acct.terminated):
            raise RuntimeError("JOB_STATE")
        return dict(processes=acct.count,active=acct.active,peak_commit_bytes=r.peak,
                    cpu_s=(acct.used[0]+acct.used[1])/1e7,logical_cpu=r.bits.bit_length()-1)
    snapshot()
    return snapshot
