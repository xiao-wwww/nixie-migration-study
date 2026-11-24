"""V2: preinitialized isolated NVML process; every request obtains a fresh value.

No CUDA operation, cached-value fallback, automatic restart or relaxed deadline.
Use ``with persistent(log_dir, env=ENV): resources(env=ENV)``.
"""
import argparse
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import secrets
import selectors
import subprocess
import sys
import threading
import time

SCHEMA='persistent-nvml-memory-v2'
LIBRARY='/usr/lib/wsl/lib/libnvidia-ml.so.1'
MAX_QUERY_SECONDS=3.0
MIB=1024**2
GPU_FLOOR_BYTES=1024*MIB
RAM_FLOOR_BYTES=1536*MIB
_active=None
INIT_STAGES=['nvmlInit_v2','nvmlDeviceGetCount_v2','nvmlDeviceGetHandleByIndex_v2','nvmlDeviceGetUUID']
ENV_IDENTITY_KEYS=('LD_LIBRARY_PATH','LD_PRELOAD','LD_AUDIT','LD_BIND_NOW')


def environment_identity(env):
    # Research NIXIE_* daemon flags do not affect this fixed-path NVML process.
    return {key:env.get(key) for key in ENV_IDENTITY_KEYS}


class ProbeError(RuntimeError):
    def __init__(self,reason,receipt=None):
        self.reason=reason;self.receipt=receipt or {}
        super().__init__(reason+' '+json.dumps(self.receipt,sort_keys=True))


class NvmlMemory(ctypes.Structure):
    _fields_=[('total',ctypes.c_ulonglong),('free',ctypes.c_ulonglong),('used',ctypes.c_ulonglong)]


def valid_memory(total,free,used):
    return all(type(x) is int and 0<=x<2**64-1 for x in (total,free,used)) and total>0 and free+used==total


def parse_meminfo(text):
    values={}
    for line in text.splitlines():
        if ':' not in line:continue
        key,value=line.split(':',1)
        if key not in {'MemAvailable','MemTotal','SwapFree','SwapTotal'}:continue
        parts=value.split()
        if key in values or len(parts)!=2 or parts[1]!='kB' or not parts[0].isdigit():raise ProbeError('invalid_meminfo')
        values[key]=int(parts[0])*1024
    if set(values)!={'MemAvailable','MemTotal','SwapFree','SwapTotal'} or not 0<=values['MemAvailable']<=values['MemTotal'] or not 0<=values['SwapFree']<=values['SwapTotal']:
        raise ProbeError('invalid_meminfo')
    return values


class NvmlSession:
    """Child-only owner. Tests inject a fake library; production uses ctypes."""
    def __init__(self,session,loader=ctypes.CDLL,emit=None):
        self.session=session;self.loader=loader;self.library=None;self.initialized=False
        self.handle=ctypes.c_void_p();self.count=ctypes.c_uint();self.uuid=None
        self.emit=emit or (lambda x:print(json.dumps(x),file=sys.stderr,flush=True))

    def phase(self,stage,phase,request,**extra):
        self.emit(dict(schema=SCHEMA,event='nvml_stage',session=self.session,probe_pid=os.getpid(),
            seq=request['seq'],nonce=request['nonce'],stage=stage,phase=phase,monotonic_ns=time.monotonic_ns(),**extra))

    def call(self,name,args,request,calls):
        self.phase(name,'begin',request)
        code=int(getattr(self.library,name)(*args))
        self.phase(name,'end',request,nvml_result=code)
        calls.append(dict(stage=name,nvml_result=code))
        if code:raise ProbeError('nvml_call_failed',dict(stage=name,nvml_result=code))

    def perform(self,request):
        kind=request['kind'];start=time.monotonic_ns();calls=[];errors=[];memory=None
        ms=me=None
        try:
            self.phase('request','begin',request,kind=kind)
            if kind=='ready':
                self.phase('load_library','begin',request)
                self.library=self.loader(LIBRARY)
                for name,args in [('nvmlInit_v2',[]),('nvmlShutdown',[]),
                    ('nvmlDeviceGetCount_v2',[ctypes.POINTER(ctypes.c_uint)]),
                    ('nvmlDeviceGetHandleByIndex_v2',[ctypes.c_uint,ctypes.POINTER(ctypes.c_void_p)]),
                    ('nvmlDeviceGetUUID',[ctypes.c_void_p,ctypes.POINTER(ctypes.c_char),ctypes.c_uint]),
                    ('nvmlDeviceGetMemoryInfo',[ctypes.c_void_p,ctypes.POINTER(NvmlMemory)])]:
                    fn=getattr(self.library,name);fn.argtypes=args;fn.restype=ctypes.c_int
                self.phase('load_library','end',request)
                self.call('nvmlInit_v2',[],request,calls);self.initialized=True
                self.call('nvmlDeviceGetCount_v2',[ctypes.byref(self.count)],request,calls)
                if not self.count.value:raise ProbeError('no_gpu_zero')
                self.call('nvmlDeviceGetHandleByIndex_v2',[0,ctypes.byref(self.handle)],request,calls)
                if not self.handle.value:raise ProbeError('null_gpu_handle')
                buffer=ctypes.create_string_buffer(256)
                self.call('nvmlDeviceGetUUID',[self.handle,buffer,ctypes.sizeof(buffer)],request,calls)
                self.uuid=buffer.value.decode('ascii',errors='strict')
                if not self.uuid.startswith('GPU-') or len(self.uuid)<8:raise ProbeError('invalid_gpu_uuid')
            elif kind=='memory':
                if not self.initialized:raise ProbeError('not_initialized')
                memory=NvmlMemory();ms=time.monotonic_ns()
                self.call('nvmlDeviceGetMemoryInfo',[self.handle,ctypes.byref(memory)],request,calls);me=time.monotonic_ns()
                if not valid_memory(memory.total,memory.free,memory.used):raise ProbeError('invalid_memory_accounting')
            elif kind=='shutdown':
                if not self.initialized:raise ProbeError('not_initialized')
                self.call('nvmlShutdown',[],request,calls);self.initialized=False
            else:raise ProbeError('unknown_request_kind')
        except Exception as exc:
            errors.append(dict(exception_type=type(exc).__name__,error=str(exc)))
        self.phase('request','end',request,kind=kind,status='ERROR' if errors else 'OK')
        result=dict(schema=SCHEMA,kind=kind,session=self.session,seq=request['seq'],nonce=request['nonce'],
            status='ERROR' if errors else 'OK',errors=errors,calls=calls,probe_pid=os.getpid(),gpu_index=0,
            gpu_uuid=self.uuid,device_count=self.count.value,library_path=LIBRARY,
            query_start_ns=start,query_end_ns=time.monotonic_ns(),memory_query_start_ns=ms,memory_query_end_ns=me)
        if memory is not None and not errors:result.update(total_bytes=memory.total,free_bytes=memory.free,used_bytes=memory.used)
        return result


def serve(session):
    owner=NvmlSession(session)
    response=owner.perform(dict(kind='ready',seq=0,nonce=session))
    print(json.dumps(response),flush=True)
    if response['status']!='OK':return 1
    last=0
    while True:
        line=sys.stdin.buffer.readline(4097)
        if not line:return 1
        try:
            if len(line)>4096 or not line.endswith(b'\n'):raise ValueError('bad_frame')
            request=json.loads(line)
            if (not isinstance(request,dict) or request.get('session')!=session
                or type(request.get('seq')) is not int or request['seq']!=last+1
                or not isinstance(request.get('nonce'),str) or len(request['nonce'])!=32
                or request.get('kind') not in {'memory','shutdown'}):raise ValueError('bad_request_identity')
        except Exception as exc:
            print(json.dumps(dict(schema=SCHEMA,event='invalid_request',error=str(exc),monotonic_ns=time.monotonic_ns())),file=sys.stderr,flush=True)
            return 1
        last=request['seq'];response=owner.perform(request);print(json.dumps(response),flush=True)
        if response['status']!='OK':return 1
        if request['kind']=='shutdown':return 0


def validate_response(response,request,parent_start,parent_end,*,expected_pid,expected_uuid=None):
    if not isinstance(response,dict):raise ProbeError('invalid_response_type')
    for key in ('session','seq','nonce','kind'):
        if response.get(key)!=request.get(key) or (key=='seq' and type(response.get(key)) is not int):
            raise ProbeError('response_identity_mismatch',response)
    if response.get('schema')!=SCHEMA or response.get('status')!='OK' or response.get('errors')!=[]:
        raise ProbeError('response_error',response)
    if (type(response.get('probe_pid')) is not int or response['probe_pid']!=expected_pid
        or type(response.get('gpu_index')) is not int or response['gpu_index']!=0
        or type(response.get('device_count')) is not int or response['device_count']<1
        or response.get('library_path')!=LIBRARY or not isinstance(response.get('gpu_uuid'),str)
        or not response['gpu_uuid'].startswith('GPU-') or len(response['gpu_uuid'])<8
        or (expected_uuid is not None and response['gpu_uuid']!=expected_uuid)):
        raise ProbeError('gpu_or_process_identity_mismatch',response)
    times=[parent_start,response.get('query_start_ns')]
    if request['kind']=='memory':times += [response.get('memory_query_start_ns'),response.get('memory_query_end_ns')]
    times += [response.get('query_end_ns'),parent_end]
    if any(type(x) is not int or x<0 for x in times) or times!=sorted(times) or parent_end-parent_start>3_000_000_000:
        raise ProbeError('invalid_or_stale_timestamps',response)
    expected={'ready':INIT_STAGES,'memory':['nvmlDeviceGetMemoryInfo'],'shutdown':['nvmlShutdown']}[request['kind']]
    calls=response.get('calls')
    if (not isinstance(calls,list) or any(not isinstance(c,dict) for c in calls)
        or [c.get('stage') for c in calls]!=expected
        or any(type(c.get('nvml_result')) is not int or c['nvml_result']!=0 for c in calls)):
        raise ProbeError('incomplete_success_chain',response)
    if request['kind']=='memory' and not valid_memory(response.get('total_bytes'),response.get('free_bytes'),response.get('used_bytes')):
        raise ProbeError('invalid_memory_accounting',response)
    return dict(response,parent_start_ns=parent_start,parent_end_ns=parent_end,
                parent_duration_ns=parent_end-parent_start,timeout_seconds=MAX_QUERY_SECONDS)


class PersistentProbe:
    def __init__(self,log_dir,*,env=None,argv=None,timeout_seconds=MAX_QUERY_SECONDS):
        if not 0<timeout_seconds<=3:raise ValueError('deadline must be at most 3 seconds')
        self.folder=Path(log_dir);self.folder.mkdir(parents=True,exist_ok=True)
        self.env=dict(os.environ if env is None else env);self.child_env=dict(self.env);self.child_env.pop('LD_PRELOAD',None)
        self.timeout_seconds=timeout_seconds;self.session=secrets.token_hex(16);self.seq=0;self.uuid=None
        self.child=None;self.buffer=b'';self.poisoned=False;self.closed=False;self.lock=threading.Lock()
        self.stderr_path=self.folder/'persistent-probe-stages.jsonl'
        self.receipt_path=self.folder/'persistent-probe-receipts.jsonl'
        self.stderr=self.stderr_path.open('xb',buffering=0);self.receipts=self.receipt_path.open('x',buffering=1)
        start=time.monotonic_ns();deadline=start+int(timeout_seconds*1e9)
        args=argv or [sys.executable,'-I','-S',str(Path(__file__).resolve()),'--serve','--session',self.session]
        if argv is not None:args=[x.replace('{session}',self.session) for x in argv]
        self.argv=args
        request=dict(kind='ready',session=self.session,seq=0,nonce=self.session)
        try:
            self.child=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.stderr,
                                        env=self.child_env,start_new_session=True)
            os.set_blocking(self.child.stdout.fileno(),False);os.set_blocking(self.child.stdin.fileno(),False)
            self.ready=self._receive(request,start,deadline)
            self.uuid=self.ready['gpu_uuid']
            self._record(dict(success=True,operation='startup',observation=self.ready))
        except BaseException as exc:
            error=self._failure('startup_failed',exc,request,start)
            self._kill();self._close_files();raise error from exc

    def _record(self,data):
        self.receipts.write(json.dumps(data)+'\n')

    def _failure(self,reason,exc,request,start):
        self.poisoned=True
        try:
            with self.stderr_path.open('rb') as f:
                f.seek(max(0,self.stderr_path.stat().st_size-65536));tail=f.read(65536).decode('utf-8',errors='replace')
        except OSError as err:tail='unavailable: '+repr(err)
        receipt=dict(reason=reason,cause=repr(exc),cause_receipt=getattr(exc,'receipt',None),request=request,
            parent_start_ns=start,parent_end_ns=time.monotonic_ns(),timeout_seconds=self.timeout_seconds,
            probe_pid=self.child.pid if self.child else None,child_returncode=self.child.poll() if self.child else None,
            partial_stdout=self.buffer.decode('utf-8',errors='replace'),stderr_path=str(self.stderr_path),stderr_tail=tail)
        error=ProbeError(reason,receipt);self._record(dict(success=False,operation=request['kind'],receipt=receipt));return error

    def _receive(self,request,start,deadline):
        with selectors.DefaultSelector() as selector:
            selector.register(self.child.stdout,selectors.EVENT_READ)
            while b'\n' not in self.buffer:
                remaining=(deadline-time.monotonic_ns())/1e9
                if remaining<=0:raise ProbeError('query_timeout')
                if not selector.select(remaining):raise ProbeError('query_timeout')
                try:chunk=os.read(self.child.stdout.fileno(),65537-len(self.buffer))
                except BlockingIOError:continue
                if not chunk:raise ProbeError('probe_closed_before_response')
                self.buffer+=chunk
                if len(self.buffer)>65536:raise ProbeError('oversized_response')
        now=time.monotonic_ns()
        if now>deadline:raise ProbeError('query_timeout')
        line,remainder=self.buffer.split(b'\n',1)
        # Do not discard partial evidence until all response checks have passed.
        if remainder:raise ProbeError('unexpected_extra_response')
        try:response=json.loads(line)
        except (ValueError,UnicodeError) as exc:raise ProbeError('invalid_response_json') from exc
        result=validate_response(response,request,start,now,expected_pid=self.child.pid,expected_uuid=self.uuid)
        if time.monotonic_ns()>deadline:raise ProbeError('query_timeout')
        self.buffer=remainder
        return result

    def _request(self,kind,*,start=None):
        if self.closed or self.poisoned:raise ProbeError('probe_session_unusable')
        if not self.lock.acquire(blocking=False):
            self.poisoned=True;self._kill();raise ProbeError('concurrent_probe_request')
        self.seq+=1;request=dict(kind=kind,session=self.session,seq=self.seq,nonce=secrets.token_hex(16))
        start=time.monotonic_ns() if start is None else start;deadline=start+int(self.timeout_seconds*1e9)
        try:
            payload=(json.dumps(request)+'\n').encode()
            if time.monotonic_ns()>=deadline:raise ProbeError('query_timeout')
            # One outstanding request, below PIPE_BUF; a blocked pipe is unknown.
            written=os.write(self.child.stdin.fileno(),payload)
            if written!=len(payload):raise ProbeError('partial_request_write')
            result=self._receive(request,start,deadline)
            self._record(dict(success=True,operation=kind,observation=result));return result
        except BaseException as exc:
            error=self._failure('request_failed',exc,request,start);self._kill();raise error from exc
        finally:self.lock.release()

    def resources(self,*,env=None):
        if env is not None and environment_identity(env)!=environment_identity(self.env):
            self.poisoned=True;self._kill();raise ProbeError('immutable_environment_mismatch')
        start=time.monotonic_ns()
        try:memory=parse_meminfo(Path('/proc/meminfo').read_text())
        except (OSError,ProbeError) as exc:
            self.poisoned=True;self._kill();raise ProbeError('ram_query_failed',dict(error=repr(exc))) from exc
        ram_end=time.monotonic_ns();sample=self._request('memory',start=start)
        observation=dict(mem_available_bytes=memory['MemAvailable'],swap_free_bytes=memory['SwapFree'],
            gpu_free_bytes=sample['free_bytes'],monitor=dict(sample,ram_query_start_ns=start,ram_query_end_ns=ram_end,
                gpu_floor_bytes=GPU_FLOOR_BYTES,ram_floor_bytes=RAM_FLOOR_BYTES,
                startup_query_start_ns=self.ready['query_start_ns'],startup_query_end_ns=self.ready['query_end_ns']))
        if time.monotonic_ns()-start>3_000_000_000:
            self.poisoned=True;self._kill();raise ProbeError('combined_query_stale',observation)
        if observation['gpu_free_bytes']<GPU_FLOOR_BYTES or observation['mem_available_bytes']<RAM_FLOOR_BYTES:
            self.poisoned=True;self._kill();raise ProbeError('resource_safety_floor',observation)
        return observation

    def _kill(self):
        if self.child is not None and self.child.poll() is None:
            try:self.child.kill()
            except ProcessLookupError:pass
            try:self.child.wait(timeout=.25)
            except subprocess.TimeoutExpired:pass

    def _close_files(self):
        for f in (self.receipts,self.stderr):
            if not f.closed:f.close()
        if self.child is not None:
            for f in (self.child.stdin,self.child.stdout):
                if f is not None and not f.closed:f.close()

    def close(self):
        if self.closed:return
        try:
            if not self.poisoned:
                response=self._request('shutdown');start=response['parent_start_ns']
                request={k:response[k] for k in ('kind','session','seq','nonce')}
                try:
                    remaining=self.timeout_seconds-(time.monotonic_ns()-start)/1e9
                    if remaining<=0:raise ProbeError('shutdown_timeout')
                    code=self.child.wait(timeout=remaining)
                    if code!=0:raise ProbeError('shutdown_nonzero_exit',dict(returncode=code))
                    if time.monotonic_ns()-start>int(self.timeout_seconds*1e9):raise ProbeError('shutdown_timeout')
                except BaseException as exc:
                    raise self._failure('shutdown_exit_failed',exc,request,start) from exc
        finally:self.closed=True;self._kill();self._close_files()


@contextmanager
def persistent(log_dir,*,env=None):
    global _active
    if _active is not None:raise ProbeError('nested_persistent_context')
    process=PersistentProbe(log_dir,env=env);_active=process
    active_exception=False
    try:yield process
    except BaseException:active_exception=True;raise
    finally:
        _active=None
        try:process.close()
        except BaseException:
            if not active_exception:raise


def resources(*,env=None):
    if _active is None:raise ProbeError('persistent_context_required')
    return _active.resources(env=env)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serve',action='store_true');parser.add_argument('--session')
    a=parser.parse_args()
    if not a.serve or not a.session:parser.error('child mode requires --serve and --session')
    return serve(a.session)


if __name__=='__main__':raise SystemExit(main())
