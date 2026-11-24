"""Independent CUPTI collector around frozen CUDA12.8 runtime probe.

No torch import, no replacement of libcupti SONAME, no system installation.
--layout-only compiles/executes a CPU offsetof helper and never initializes CUDA.
"""
import argparse
import ctypes as C
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import traceback


class KernelPrefix(C.Structure):
    _fields_=[('kind',C.c_uint),('cacheConfig',C.c_ubyte),('sharedMemoryConfig',C.c_ubyte),
        ('registersPerThread',C.c_ushort),('partitionedGlobalCacheRequested',C.c_uint),
        ('partitionedGlobalCacheExecuted',C.c_uint),('start',C.c_ulonglong),('end',C.c_ulonglong),
        ('completed',C.c_ulonglong),('deviceId',C.c_uint),('contextId',C.c_uint),('streamId',C.c_uint),
        ('gridX',C.c_int),('gridY',C.c_int),('gridZ',C.c_int),('blockX',C.c_int),('blockY',C.c_int),('blockZ',C.c_int),
        ('staticSharedMemory',C.c_int),('dynamicSharedMemory',C.c_int),('localMemoryPerThread',C.c_uint),
        ('localMemoryTotal',C.c_uint),('correlationId',C.c_uint),('gridId',C.c_longlong),('name',C.c_void_p)]


def layout(root,folder):
    version=root.name.removeprefix('cuda-cupti-')
    headers=root.parent/('cuda-cupti-dev-'+version)/'include-tree'
    cuda=root.parent/'cuda-cudart-dev-13-3/include-tree'
    crt=root.parent/'cuda-crt-13-3/include-tree'
    text=(headers/'cupti_activity.h').read_text()
    number=max(int(x) for x in re.findall(r'} CUpti_ActivityKernel(\d+);',text))
    typ=f'CUpti_ActivityKernel{number}'
    fields=[x[0] for x in KernelPrefix._fields_]
    chunks=['#include <stddef.h>','#include <stdio.h>','#include "cupti_activity.h"',
        '#include "cupti_version.h"','int main(void) {','printf("{\\\"size\\\":%zu,\\\"api_version\\\":%u", sizeof('+typ+'), CUPTI_API_VERSION);']
    for name in fields:chunks.append(f'printf(",\\\"{name}\\\":%zu",offsetof({typ},{name}));')
    chunks+=['puts("}");','return 0;}']
    source=folder/'layout.c';source.write_text('\n'.join(chunks)+'\n');binary=folder/'layout'
    cmd=['cc','-std=c11','-I'+str(headers),'-I'+str(cuda),'-I'+str(crt),str(source),'-o',str(binary)]
    build=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=30)
    (folder/'layout-build.log').write_text(build.stdout)
    if build.returncode:raise RuntimeError('CPU record-layout helper compilation failed')
    execution=subprocess.run([str(binary)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=5)
    (folder/'layout-output.log').write_text(execution.stdout)
    got=json.loads(execution.stdout)
    for name in fields:
        if got[name]!=getattr(KernelPrefix,name).offset:raise RuntimeError(f'ABI layout mismatch: {name}')
    got.update(structure=typ,prefix_size=C.sizeof(KernelPrefix),all_prefix_offsets_match=True,
        header=str(headers/'cupti_activity.h'),header_sha256=hashlib.sha256((headers/'cupti_activity.h').read_bytes()).hexdigest(),
        cuda_header_sha256=hashlib.sha256((cuda/'cuda.h').read_bytes()).hexdigest(),compile_command=cmd)
    (folder/'layout.json').write_text(json.dumps(got,indent=2)+'\n');return got


def run(a):
    folder=a.run_dir;folder.mkdir(parents=True,exist_ok=False)
    record=dict(status='INITIALIZING',pid=os.getpid(),timestamp_ns=time.time_ns(),backend=a.backend,
        mode=a.mode,task=a.task,calls=[],kernels=[],callback_errors=[],clock_brackets=[],dropped_records=[])
    abi=layout(a.cupti_root,folder);record['layout']=abi
    if a.layout_only:
        record['status']='CPU_LAYOUT_VERIFIED_NO_GPU_ACTION';(folder/'result.json').write_text(json.dumps(record,indent=2)+'\n');return record
    snapshot=folder/'scripts-snapshot';snapshot.mkdir()
    for name in ['cupti_activity_probe.py','overlap_probe.py']:
        shutil.copy2(Path(__file__).with_name(name),snapshot/name)
    record['script_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in snapshot.iterdir()}
    libs=[p for p in (a.cupti_root/'lib').glob('libcupti.so*') if p.is_file() and not p.is_symlink()]
    if len(libs)!=1:raise RuntimeError(f'Expected one exact versioned CUPTI library: {libs}')
    libpath=libs[0];record['cupti_library']=str(libpath);record['cupti_sha256']=hashlib.sha256(libpath.read_bytes()).hexdigest()
    if a.backend=='native' and os.environ.get('LD_PRELOAD'):raise RuntimeError('Native collector must not preload another library')
    lib=C.CDLL(str(libpath));driver=C.CDLL('/usr/lib/wsl/lib/libcuda.so.1')
    driver.cuInit.argtypes=[C.c_uint];driver.cuInit.restype=C.c_int
    record['cuInit_status']=int(driver.cuInit(0))
    if record['cuInit_status']:raise RuntimeError('Existing WSL CUDA driver failed initialization')
    def bind(name,args):
        f=getattr(lib,name);f.argtypes=args;f.restype=C.c_int;return f
    message=bind('cuptiGetResultString',[C.c_int,C.POINTER(C.c_char_p)])
    def checked(label,call,*args,required=True):
        code=int(call(*args));txt=C.c_char_p();message(code,C.byref(txt))
        record['calls'].append(dict(api=label,status=code,status_name=txt.value.decode() if txt.value else None))
        if code and required:raise RuntimeError(f'{label}: {code} {txt.value!r}')
        return code
    version=C.c_uint();checked('cuptiGetVersion',bind('cuptiGetVersion',[C.POINTER(C.c_uint)]),C.byref(version))
    record['actual_api_version']=version.value
    if version.value!=abi['api_version']:raise RuntimeError('CUPTI library/header API version mismatch')
    callbacktype=C.CFUNCTYPE(None,C.c_void_p,C.c_int,C.c_uint,C.c_void_p)
    noop=callbacktype(lambda *x:None);subscriber=C.c_void_p()
    subscribe=bind('cuptiSubscribe',[C.POINTER(C.c_void_p),callbacktype,C.c_void_p])
    subscribed=False;enabled=False;buffers={}
    try:
        code=checked('cuptiSubscribe',subscribe,C.byref(subscriber),noop,None,required=False)
        if code:
            record['status']='UNMEASURED_SUBSCRIBE_FAILED';return record
        subscribed=True
        supported=C.c_int();checked('cuptiDeviceSupported',bind('cuptiDeviceSupported',[C.c_int,C.POINTER(C.c_int)]),0,C.byref(supported),required=False)
        record['device_supported']=supported.value
        reqtype=C.CFUNCTYPE(None,C.POINTER(C.c_void_p),C.POINTER(C.c_size_t),C.POINTER(C.c_size_t))
        donetype=C.CFUNCTYPE(None,C.c_void_p,C.c_uint,C.c_void_p,C.c_size_t,C.c_size_t)
        nextrecord=bind('cuptiActivityGetNextRecord',[C.c_void_p,C.c_size_t,C.POINTER(C.c_void_p)])
        dropped=bind('cuptiActivityGetNumDroppedRecords',[C.c_void_p,C.c_uint,C.POINTER(C.c_size_t)])
        (folder/'activity-buffers').mkdir()
        def request(out,size,max_records):
            try:
                if len(buffers)>=32:raise RuntimeError('32 MiB host activity buffer cap')
                blob=C.create_string_buffer(1024*1024+8);address=(C.addressof(blob)+7)&~7
                buffers[address]=blob;out[0]=address;size[0]=1024*1024;max_records[0]=0
            except BaseException as e:
                record['callback_errors'].append(repr(e));out[0]=None;size[0]=0;max_records[0]=0
        def complete(context,stream,buffer,size,valid):
            try:
                payload=C.string_at(buffer,valid)
                index=len(list((folder/'activity-buffers').glob('*.bin')))
                (folder/'activity-buffers'/f'{index:04}.bin').write_bytes(payload)
                pointer=C.c_void_p()
                while True:
                    status=int(nextrecord(buffer,valid,C.byref(pointer)))
                    if status==12:break # CUPTI_ERROR_MAX_LIMIT_REACHED
                    if status:raise RuntimeError(f'GetNextRecord {status}')
                    kind=C.cast(pointer,C.POINTER(C.c_uint)).contents.value
                    if kind in (3,10):
                        item=C.cast(pointer,C.POINTER(KernelPrefix)).contents
                        row={name:int(getattr(item,name)) for name in ['kind','start','end','completed','deviceId','contextId','streamId','correlationId','gridId','gridX','gridY','gridZ','blockX','blockY','blockZ']}
                        row.update(name=C.string_at(item.name).decode(errors='replace') if item.name else None,
                            pid=os.getpid(),task=a.task,buffer_index=index)
                        record['kernels'].append(row)
                lost=C.c_size_t();status=int(dropped(context,stream,C.byref(lost)))
                record['dropped_records'].append(dict(status=status,count=lost.value))
            except BaseException as e:record['callback_errors'].append(repr(e))
        request_cb=reqtype(request);complete_cb=donetype(complete)
        checked('cuptiActivityRegisterCallbacks',bind('cuptiActivityRegisterCallbacks',[reqtype,donetype]),request_cb,complete_cb)
        checked('cuptiActivityEnable(concurrent_kernel)',bind('cuptiActivityEnable',[C.c_int]),10);enabled=True
        timestamp=bind('cuptiGetTimestamp',[C.POINTER(C.c_ulonglong)])
        def brackets(phase):
            for _ in range(32):
                value=C.c_ulonglong();before=time.monotonic_ns();status=int(timestamp(C.byref(value)));after=time.monotonic_ns()
                record['clock_brackets'].append(dict(phase=phase,status=status,cupti_ns=value.value,
                    host_before_ns=before,host_after_ns=after,offset_lower_ns=before-value.value,offset_upper_ns=after-value.value))
        brackets('before')
        spec=importlib.util.spec_from_file_location('frozen_overlap_probe',snapshot/'overlap_probe.py')
        probe=importlib.util.module_from_spec(spec);spec.loader.exec_module(probe)
        probe.run(argparse.Namespace(run_dir=folder/'workload',compile_only=False,backend=a.backend,
            mode=a.mode,task=a.task,rounds=a.rounds,duration_ms=10,go_file=a.go_file))
        brackets('after')
        checked('cuptiActivityFlushAll',bind('cuptiActivityFlushAll',[C.c_uint]),1)
        checked('cuptiActivityDisable',bind('cuptiActivityDisable',[C.c_int]),10);enabled=False
        good=not record['callback_errors'] and all(x['status']==0 and x['count']==0 for x in record['dropped_records'])
        good=good and len(record['kernels'])==a.rounds*(2 if a.mode!='single' else 1)
        good=good and all(0<k['start']<k['end'] and k['name']=='device_samples' for k in record['kernels'])
        record['status']='MEASURED_CUDA_KERNEL_ACTIVITY' if good else 'UNMEASURED_OR_INCOMPLETE_ACTIVITY'
        record['numerical_workload_pass']=True
        record['cross_process_calibration_error_bound_ns']=None
        record['timing_limit']='Host brackets constrain cuptiGetTimestamp-to-host offset only. CUPTI GPU-to-host interpolation error remains independently unbounded; kernel envelope overlap is not simultaneous SM issue proof.'
        return record
    except BaseException as exc:
        traceback.print_exc();record['status']='UNMEASURED_PROBE_ERROR';record['error']=repr(exc);return record
    finally:
        if enabled:checked('cuptiActivityDisable_cleanup',bind('cuptiActivityDisable',[C.c_int]),10,required=False)
        if subscribed:checked('cuptiUnsubscribe',bind('cuptiUnsubscribe',[C.c_void_p]),subscriber,required=False)
        record['end_timestamp_ns']=time.time_ns()
        (folder/'result.json').write_text(json.dumps(record,indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--cupti-root',type=Path,required=True);p.add_argument('--layout-only',action='store_true')
    p.add_argument('--backend',choices=['native','nixie'],default='native')
    p.add_argument('--mode',choices=['single','single-stream-pair','dual-stream'],default='dual-stream')
    p.add_argument('--task',type=int,default=1);p.add_argument('--rounds',type=int,default=4);p.add_argument('--go-file',type=Path)
    a=p.parse_args();result=run(a);print(json.dumps({k:v for k,v in result.items() if k not in ('kernels','clock_brackets','layout')}),flush=True)
