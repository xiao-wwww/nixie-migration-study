"""Isolated, fail-closed NVML memory observation for a new monitor cohort.

No CUDA allocation, compute, driver modification, cached-value fallback or Nixie
RPC. The controller must preserve this receipt and mark the monitor change.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

MIB=1024**2
MAX_QUERY_SECONDS=3.0
GPU_FLOOR_BYTES=1024*MIB
RAM_FLOOR_BYTES=1536*MIB
LIBRARY='/usr/lib/wsl/lib/libnvidia-ml.so.1'
SCHEMA='isolated-nvml-memory-v1'


class NvmlMemory(ctypes.Structure):
    # NVIDIA nvmlMemory_t v1 ABI: total/free/used, all unsigned long long.
    _fields_=[('total',ctypes.c_ulonglong),('free',ctypes.c_ulonglong),('used',ctypes.c_ulonglong)]


class ProbeError(RuntimeError):
    def __init__(self, reason, receipt=None):
        self.reason=reason;self.receipt=receipt or {}
        super().__init__(reason+' '+json.dumps(self.receipt,sort_keys=True))


def valid_memory(total,free,used):
    return (all(type(x) is int and 0<=x<2**64-1 for x in (total,free,used))
            and total>0 and free<=total and used<=total and free+used==total)


def probe_nvml(nonce, *, loader=ctypes.CDLL, clock=time.monotonic_ns):
    start=clock();calls=[];errors=[];initialized=False;library=None;memory=None;gpu_uuid=None
    memory_start=memory_end=None;stage='load_library';count=ctypes.c_uint();handle=ctypes.c_void_p()
    def bind(name,args):
        function=getattr(library,name);function.argtypes=args;function.restype=ctypes.c_int;return function
    def checked(name,*args):
        nonlocal stage
        stage=name;code=int(getattr(library,name)(*args));calls.append(dict(stage=name,nvml_result=code))
        if code!=0:raise ProbeError('nvml_call_failed',dict(stage=name,nvml_result=code))
    try:
        library=loader(LIBRARY)
        for name,args in [
            ('nvmlInit_v2',[]),('nvmlShutdown',[]),
            ('nvmlDeviceGetCount_v2',[ctypes.POINTER(ctypes.c_uint)]),
            ('nvmlDeviceGetHandleByIndex_v2',[ctypes.c_uint,ctypes.POINTER(ctypes.c_void_p)]),
            ('nvmlDeviceGetUUID',[ctypes.c_void_p,ctypes.POINTER(ctypes.c_char),ctypes.c_uint]),
            ('nvmlDeviceGetMemoryInfo',[ctypes.c_void_p,ctypes.POINTER(NvmlMemory)]),
        ]:bind(name,args)
        checked('nvmlInit_v2');initialized=True
        checked('nvmlDeviceGetCount_v2',ctypes.byref(count))
        if count.value<1:raise ProbeError('no_gpu_zero')
        checked('nvmlDeviceGetHandleByIndex_v2',0,ctypes.byref(handle))
        if not handle.value:raise ProbeError('null_gpu_handle')
        uuid_buffer=ctypes.create_string_buffer(256)
        checked('nvmlDeviceGetUUID',handle,uuid_buffer,ctypes.sizeof(uuid_buffer))
        gpu_uuid=uuid_buffer.value.decode('ascii',errors='strict')
        if not gpu_uuid.startswith('GPU-') or len(gpu_uuid)<8:raise ProbeError('invalid_gpu_uuid')
        memory=NvmlMemory();memory_start=clock()
        checked('nvmlDeviceGetMemoryInfo',handle,ctypes.byref(memory));memory_end=clock()
        if not valid_memory(memory.total,memory.free,memory.used):raise ProbeError('invalid_memory_accounting')
    except Exception as exc:
        errors.append(dict(stage=stage,error=str(exc),exception_type=type(exc).__name__))
    finally:
        if initialized:
            try:checked('nvmlShutdown')
            except Exception as exc:errors.append(dict(stage='nvmlShutdown',error=str(exc),exception_type=type(exc).__name__))
    end=clock()
    result=dict(schema=SCHEMA,source='ctypes_nvml_isolated',nonce=nonce,probe_pid=os.getpid(),
        gpu_index=0,library_path=LIBRARY,query_start_ns=start,query_end_ns=end,
        memory_query_start_ns=memory_start,memory_query_end_ns=memory_end,
        device_count=count.value,gpu_uuid=gpu_uuid,calls=calls,errors=errors,
        status='ERROR' if errors else 'OK')
    if not errors:result.update(total_bytes=memory.total,free_bytes=memory.free,used_bytes=memory.used)
    return result


def _run_bounded(argv, *, timeout_seconds=MAX_QUERY_SECONDS, env=None, clock=time.monotonic_ns):
    if not 0<timeout_seconds<=MAX_QUERY_SECONDS:raise ValueError('Query deadline must be positive and at most 3 seconds')
    start=clock();deadline=start+int(timeout_seconds*1e9)
    child_env=dict(os.environ if env is None else env);child_env.pop('LD_PRELOAD',None)
    child=None
    try:
        child=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                               env=child_env,start_new_session=True)
        remaining=(deadline-clock())/1e9
        if remaining<=0:raise subprocess.TimeoutExpired(argv,timeout_seconds)
        stdout,stderr=child.communicate(timeout=remaining)
        end=clock()
        if end>deadline:raise ProbeError('query_total_deadline_exceeded',dict(parent_start_ns=start,parent_end_ns=end))
        if len(stdout)>65536 or len(stderr)>65536:raise ProbeError('oversized_probe_output')
        return dict(argv=argv,parent_start_ns=start,parent_end_ns=end,parent_duration_ns=end-start,
                    timeout_seconds=timeout_seconds,returncode=child.returncode,stdout=stdout,stderr=stderr)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError('query_timeout',dict(parent_start_ns=start,parent_end_ns=clock(),timeout_seconds=timeout_seconds)) from exc
    except OSError as exc:
        raise ProbeError('probe_spawn_failed',dict(error=str(exc))) from exc
    finally:
        if child is not None and child.poll() is None:
            try:child.kill()
            except ProcessLookupError:pass
            try:child.communicate(timeout=.25)
            except subprocess.TimeoutExpired:
                # Unknown remains failure; cleanup delay cannot authorize work.
                pass


def validate_response(receipt,nonce):
    if receipt.get('returncode')!=0:raise ProbeError('probe_nonzero_exit',receipt)
    try:
        decoder=json.JSONDecoder();sample,end=decoder.raw_decode(receipt['stdout'].strip())
        if receipt['stdout'].strip()[end:].strip() or not isinstance(sample,dict):raise ValueError('not one JSON object')
    except (ValueError,KeyError,TypeError) as exc:raise ProbeError('invalid_probe_json',receipt) from exc
    if sample.get('schema')!=SCHEMA or sample.get('nonce')!=nonce or sample.get('source')!='ctypes_nvml_isolated':
        raise ProbeError('probe_identity_mismatch',dict(receipt=receipt,sample=sample))
    if sample.get('status')!='OK' or sample.get('errors')!=[]:raise ProbeError('probe_reported_error',dict(receipt=receipt,sample=sample))
    if sample.get('gpu_index')!=0 or type(sample.get('gpu_index')) is not int:
        raise ProbeError('wrong_gpu_index',sample)
    if (sample.get('library_path')!=LIBRARY or not isinstance(sample.get('gpu_uuid'),str)
            or not sample['gpu_uuid'].startswith('GPU-') or len(sample['gpu_uuid'])<8
            or type(sample.get('device_count')) is not int or sample['device_count']<1
            or type(sample.get('probe_pid')) is not int or sample['probe_pid']<1):
        raise ProbeError('invalid_gpu_identity',sample)
    times=[receipt.get('parent_start_ns'),sample.get('query_start_ns'),sample.get('memory_query_start_ns'),
           sample.get('memory_query_end_ns'),sample.get('query_end_ns'),receipt.get('parent_end_ns')]
    if any(type(t) is not int or t<0 for t in times) or times!=sorted(times) or times[-1]-times[0]>3_000_000_000:
        raise ProbeError('stale_or_invalid_probe_timestamps',sample)
    expected=['nvmlInit_v2','nvmlDeviceGetCount_v2','nvmlDeviceGetHandleByIndex_v2',
              'nvmlDeviceGetUUID','nvmlDeviceGetMemoryInfo','nvmlShutdown']
    calls=sample.get('calls')
    if not isinstance(calls,list) or any(not isinstance(c,dict) for c in calls) or [c.get('stage') for c in calls]!=expected or any(type(c.get('nvml_result')) is not int or c['nvml_result']!=0 for c in calls):
        raise ProbeError('incomplete_nvml_success_chain',sample)
    if not valid_memory(sample.get('total_bytes'),sample.get('free_bytes'),sample.get('used_bytes')):
        raise ProbeError('invalid_memory_accounting',sample)
    return dict(sample,parent_start_ns=receipt['parent_start_ns'],parent_end_ns=receipt['parent_end_ns'],
                parent_duration_ns=receipt['parent_duration_ns'],timeout_seconds=receipt['timeout_seconds'])


def query_isolated(*,env=None):
    nonce=secrets.token_hex(16)
    argv=[sys.executable,'-I','-S',str(Path(__file__).resolve()),'--child','--nonce',nonce]
    return validate_response(_run_bounded(argv,env=env),nonce)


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


def resources(*,env=None):
    ram_start=time.monotonic_ns()
    memory=parse_meminfo(Path('/proc/meminfo').read_text())
    ram_end=time.monotonic_ns()
    sample=query_isolated(env=env)
    if time.monotonic_ns()-ram_start>3_000_000_000:raise ProbeError('combined_resource_query_stale',sample)
    observation=dict(mem_available_bytes=memory['MemAvailable'],swap_free_bytes=memory['SwapFree'],
        gpu_free_bytes=sample['free_bytes'],monitor=dict(sample,ram_query_start_ns=ram_start,ram_query_end_ns=ram_end,
            gpu_floor_bytes=GPU_FLOOR_BYTES,ram_floor_bytes=RAM_FLOOR_BYTES))
    if observation['gpu_free_bytes']<GPU_FLOOR_BYTES:raise ProbeError('gpu_safety_floor',observation)
    if observation['mem_available_bytes']<RAM_FLOOR_BYTES:raise ProbeError('ram_safety_floor',observation)
    return observation


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--child',action='store_true');parser.add_argument('--nonce')
    args=parser.parse_args()
    if args.child:
        if not args.nonce:parser.error('--child requires --nonce')
        result=probe_nvml(args.nonce);print(json.dumps(result),flush=True);return 0 if result['status']=='OK' else 1
    try:print(json.dumps(resources()),flush=True);return 0
    except ProbeError as exc:print(json.dumps(dict(status='ERROR',reason=exc.reason,receipt=exc.receipt)),flush=True);return 1


if __name__=='__main__':raise SystemExit(main())
