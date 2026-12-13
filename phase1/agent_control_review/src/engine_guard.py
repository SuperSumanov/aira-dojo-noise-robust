"""Fresh service-log fatal evidence overrides metadata HTTP. No generated text emitted."""
import re,threading
from pathlib import Path
class EngineFault(BaseException):pass
PATTERNS={
 'CUBLAS_INTERNAL':re.compile(r'CUBLAS_STATUS_INTERNAL_ERROR'),
 'CUBLAS_EXECUTION':re.compile(r'CUBLAS_STATUS_EXECUTION_FAILED'),
 'CUDA_RUNTIME':re.compile(r'(?:RuntimeError|AcceleratorError): CUDA error:'),
 'GPU_OOM':re.compile(r'(?:OutOfMemoryError: CUDA|CUDA out of memory)'),
 'ENGINE_DEAD':re.compile(r'EngineDeadError|EngineCore encountered a fatal error'),
}
class Monitor:
    def __init__(self,path):self.path=Path(path);self.offset=0;self.tail='';self.fatal=None;self.lock=threading.Lock()
    def check(self):
        with self.lock:return self._check()
    def _check(self):
        if self.fatal:raise EngineFault(self.fatal)
        if not self.path.exists():return
        if self.path.stat().st_size<self.offset:self.fatal='SERVICE_LOG_TRUNCATED';raise EngineFault(self.fatal)
        with self.path.open('rb')as f:f.seek(self.offset);chunk=f.read();self.offset=f.tell()
        text=self.tail+chunk.decode('utf-8',errors='replace');self.tail=text[-256:]
        for name,pattern in PATTERNS.items():
            if pattern.search(text):self.fatal=name;raise EngineFault(name)
def self_test():
    import tempfile
    with tempfile.TemporaryDirectory()as d:
        p=Path(d)/'service';m=Monitor(p);m.check();p.write_text('ready HTTP200\n');m.check()
        with p.open('a')as f:f.write('RuntimeError: CUDA error: CUBLAS_STATUS_')
        try:m.check()
        except EngineFault:pass
        else:raise AssertionError('CUDA_error_not_latched')
        p.write_text('healthy metadata HTTP200')
        try:m.check()
        except EngineFault:pass
        else:raise AssertionError('metadata_cleared_fatal')
        p2=Path(d)/'other';p2.write_text('SIGTERM\nnormal cleanup\n');Monitor(p2).check()
        p3=Path(d)/'split';p3.write_text('CUBLAS_STATUS_INTER');m3=Monitor(p3);m3.check()
        with p3.open('a')as f:f.write('NAL_ERROR')
        try:m3.check()
        except EngineFault:pass
        else:raise AssertionError('split_event_missed')
    return ['fatal_before_metadata','latch_not_cleared','normal_SIGTERM_not_fatal','partial_write_detected']
