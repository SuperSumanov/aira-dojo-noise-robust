# Scope a small set of tasks to one absolute deadline.
import os
import queue
import threading

from controls_v73 import require as check


def fan(limit,tasks):
    """One-shot barriers, fail closed. Each worker owns any duplicated directory fd.
    An expired or failed group is never reused. In-flight kernel IO may still finish.
    """
    check(0<len(tasks)<=6,"fanout bound")
    out=queue.Queue(maxsize=len(tasks))
    threads=[]
    def run(k,fn,fd):
        try:
            try:
                limit.check("branch start")
                v=fn() if fd is None else fn(fd)
            finally:
                if fd is not None:os.close(fd)
            limit.check("late branch result")
        except BaseException as e:out.put((k,None,e))
        else:out.put((k,v,None))
    for k,item in tasks.items():
        limit.check("fan launch")
        fn,fd=(item[0],os.dup(item[1])) if type(item) is tuple else (item,None)
        try:
            t=threading.Thread(target=run,args=(k,fn,fd),daemon=True)
            t.start()
        except BaseException:
            if fd is not None:os.close(fd)
            raise
        threads.append(t)
    results={}
    while len(results)<len(tasks):
        try:k,value,error=out.get(timeout=min(.05,limit.seconds()))
        except queue.Empty:continue
        if error is not None:raise error
        results[k]=value
    for t in threads:
        t.join(timeout=limit.seconds())
        check(not t.is_alive(),"unfinished branch")
    limit.check("fan barrier")
    return results
