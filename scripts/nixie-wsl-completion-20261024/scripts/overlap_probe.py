"""Small native-sm_120 device-timestamp probe; no scheduler/daemon changes.

Runtime cudaLibrary* handles feed the *interposed* cudaLaunchKernel, cudaMalloc,
cudaMemcpy, cudaFree APIs. CUDA12.8 headers explicitly allow cudaKernel_t here.
Kernel intervals include preemption. They cannot prove simultaneous SM issue.
"""
import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import time
import traceback

VENV = Path('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia')
SOURCE = r'''
extern "C" __global__ void device_samples(unsigned long long* out,
    unsigned count_limit, unsigned long long duration_ns, unsigned long long tag) {
  if (threadIdx.x != 0 || blockIdx.x != 0) return;
  unsigned long long first, now, last, x=tag+1;
  unsigned sm;
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(first));
  last=first;
  unsigned n=0; unsigned long long iterations=0;
  do {
    for (unsigned j=0;j<128;++j)
      asm volatile("mad.lo.u64 %0, %0, 2862933555777941757, 3037000493;" : "+l"(x));
    ++iterations;
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(now));
    if (now-last >= 2000 || n==0) {
      asm volatile("mov.u32 %0, %%smid;" : "=r"(sm));
      out[4+n*4]=now; out[5+n*4]=sm; out[6+n*4]=x; out[7+n*4]=iterations;
      ++n; last=now;
    }
  } while (n<count_limit && now-first<duration_ns);
  out[0]=first; out[1]=now; out[2]=n; out[3]=tag;
}
'''


def emit(event, **values):
    row = dict(values)
    row.update(event=event, pid=os.getpid(), wall_ns=time.time_ns(),
               monotonic_ns=time.monotonic_ns())
    print(json.dumps(row, sort_keys=True), flush=True)
    return row


def save(path, value):
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value, indent=2)+'\n')
    os.replace(tmp, path)


def advance_checksum(value, steps):
    """Apply the kernel's affine recurrence exactly modulo 2**64."""
    mask=(1<<64)-1;multiplier=2862933555777941757;increment=3037000493
    while steps:
        if steps&1:value=(multiplier*value+increment)&mask
        increment=(increment*(multiplier+1))&mask
        multiplier=(multiplier*multiplier)&mask
        steps>>=1
    return value


def verify_checksums(samples,tag):
    value=tag+1;previous=0
    for sample in samples:
        iterations=sample[3]
        if iterations<=previous:raise RuntimeError('Nonmonotonic arithmetic iteration count')
        value=advance_checksum(value,(iterations-previous)*128)
        if value!=sample[2]:raise RuntimeError('Device arithmetic checksum mismatch')
        previous=iterations


def api(lib, name, args):
    call = getattr(lib, name); call.argtypes = args; call.restype = C.c_int
    return call


class DlInfo(C.Structure):
    _fields_ = [('fname', C.c_char_p), ('base', C.c_void_p),
                ('sname', C.c_char_p), ('saddr', C.c_void_p)]


def binding(call):
    info = DlInfo(); dl = C.CDLL(None)
    dl.dladdr.argtypes = [C.c_void_p, C.POINTER(DlInfo)]
    if not dl.dladdr(C.cast(call, C.c_void_p), C.byref(info)):
        raise RuntimeError('dladdr failed')
    return dict(address=hex(C.cast(call, C.c_void_p).value), path=info.fname.decode())


def compile_cubin(folder):
    libpath = VENV/'cuda_nvrtc/lib/libnvrtc.so.12'
    lib = C.CDLL(str(libpath)); pointer = C.c_void_p
    create = api(lib, 'nvrtcCreateProgram', [C.POINTER(pointer), C.c_char_p,
        C.c_char_p, C.c_int, pointer, pointer])
    compile_ = api(lib, 'nvrtcCompileProgram', [pointer, C.c_int, C.POINTER(C.c_char_p)])
    logsize = api(lib, 'nvrtcGetProgramLogSize', [pointer, C.POINTER(C.c_size_t)])
    getlog = api(lib, 'nvrtcGetProgramLog', [pointer, pointer])
    binsize = api(lib, 'nvrtcGetCUBINSize', [pointer, C.POINTER(C.c_size_t)])
    getbin = api(lib, 'nvrtcGetCUBIN', [pointer, pointer])
    destroy = api(lib, 'nvrtcDestroyProgram', [C.POINTER(pointer)])
    p = pointer()
    status = create(C.byref(p), SOURCE.encode(), b'device_overlap.cu', 0, None, None)
    if status: raise RuntimeError(f'nvrtcCreateProgram {status}')
    opts = (C.c_char_p*2)(b'--gpu-architecture=sm_120', b'--std=c++14')
    status = compile_(p, 2, opts)
    size = C.c_size_t(); logsize(p, C.byref(size)); log = C.create_string_buffer(size.value)
    getlog(p, log); (folder/'nvrtc.log').write_bytes(log.raw)
    if status: raise RuntimeError(f'nvrtcCompileProgram {status}: {log.value!r}')
    if binsize(p, C.byref(size)) or not size.value: raise RuntimeError('No native cubin')
    binary = C.create_string_buffer(size.value)
    if getbin(p, binary): raise RuntimeError('nvrtcGetCUBIN failed')
    destroy(C.byref(p)); (folder/'device_overlap.cubin').write_bytes(binary.raw)
    (folder/'device_overlap.cu').write_text(SOURCE)
    return binary, dict(target='sm_120', jit_ptx=False, source_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
        cubin_sha256=hashlib.sha256(binary.raw).hexdigest(), nvrtc_library=str(libpath),
        nvrtc_sha256=hashlib.sha256(libpath.read_bytes()).hexdigest())


class Dim3(C.Structure):
    _fields_ = [('x', C.c_uint), ('y', C.c_uint), ('z', C.c_uint)]


def run(args):
    folder = args.run_dir; folder.mkdir(parents=True, exist_ok=False)
    binary, compiler = compile_cubin(folder)
    if args.compile_only:
        save(folder/'compile.json', compiler); print(json.dumps(compiler)); return
    # Load libcudart globally so the sidecar's RTLD_NEXT forwarding is defined.
    runtime = C.CDLL(str(VENV/'cuda_runtime/lib/libcudart.so.12'), mode=C.RTLD_GLOBAL)
    lib = C.CDLL(None); p = C.c_void_p; pp = C.POINTER(p)
    specifications = {
        'cudaSetDevice':[C.c_int], 'cudaFree':[p], 'cudaMalloc':[pp,C.c_size_t],
        'cudaMemcpy':[p,p,C.c_size_t,C.c_int], 'cudaDeviceSynchronize':[],
        'cudaStreamCreateWithFlags':[pp,C.c_uint], 'cudaStreamDestroy':[p],
        'cudaLibraryLoadData':[pp,p,p,p,C.c_uint,p,p,C.c_uint],
        'cudaLibraryGetKernel':[pp,p,C.c_char_p], 'cudaLibraryUnload':[p],
        'cudaLaunchKernel':[p,Dim3,Dim3,pp,C.c_size_t,p]}
    calls={name:api(lib,name,types) for name,types in specifications.items()}
    binds={name:binding(call) for name,call in calls.items()}
    for name in ('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize'):
        sidecar = Path(binds[name]['path']).name == 'libnixiesidecar.so'
        if sidecar != (args.backend=='nixie'): raise RuntimeError(f'{name} unexpected binding {binds[name]}')
    def checked(name, *values):
        status = int(calls[name](*values))
        if status: emit('cuda_error',symbol=name,status=status); raise RuntimeError(f'{name}: {status}')
    checked('cudaSetDevice',0); checked('cudaFree',None)
    # Driver is only queried for device identity, never used for allocation or launch.
    drv=C.CDLL('/usr/lib/wsl/lib/libcuda.so.1'); major=C.c_int(); minor=C.c_int()
    getattr_=api(drv,'cuDeviceGetAttribute',[C.POINTER(C.c_int),C.c_int,C.c_int])
    if getattr_(C.byref(major),75,0) or getattr_(C.byref(minor),76,0): raise RuntimeError('Compute capability query failed')
    if (major.value,minor.value)!=(12,0): raise RuntimeError('This frozen cubin requires sm_120')
    uuid=(C.c_ubyte*16)(); uuidfn=api(drv,'cuDeviceGetUuid_v2',[p,C.c_int])
    if uuidfn(C.byref(uuid),0): raise RuntimeError('UUID query failed')
    library=p(); kernel=p()
    checked('cudaLibraryLoadData',C.byref(library),C.cast(binary,p),None,None,0,None,None,0)
    checked('cudaLibraryGetKernel',C.byref(kernel),library,b'device_samples')
    count_limit=8192; elements=4+4*count_limit; nbytes=elements*8
    buffers=[p(),p()]; streams=[p(),p()]
    for buf in buffers: checked('cudaMalloc',C.byref(buf),nbytes)
    for stream in streams: checked('cudaStreamCreateWithFlags',C.byref(stream),1)
    info=emit('ready',backend=args.backend,mode=args.mode,task=args.task,
        gpu_uuid_bytes=bytes(uuid).hex(),compute_capability=[major.value,minor.value],
        compiler=compiler,api_bindings=binds,buffer_bytes=2*nbytes,rounds=args.rounds,
        requested_kernel_ns=args.duration_ms*1000000,ld_preload=os.environ.get('LD_PRELOAD'))
    save(folder/'ready.json',info)
    if args.go_file:
        deadline=time.monotonic()+45
        while not args.go_file.exists():
            if time.monotonic()>deadline: raise TimeoutError('GO file not delivered')
            time.sleep(.01)
        go=json.loads(args.go_file.read_text()); target=go['start_monotonic_ns']
        while time.monotonic_ns()<target: time.sleep(.0005)
    records=[]
    for round_ in range(args.rounds):
        lanes=2 if args.mode in ('dual-stream','single-stream-pair') else 1
        launch_bounds=[]
        for lane in range(lanes):
            limit=C.c_uint(count_limit); duration=C.c_ulonglong(args.duration_ms*1000000)
            tag=C.c_ulonglong(args.task*100000+round_*10+lane)
            params=(p*4)(C.cast(C.byref(buffers[lane]),p),C.cast(C.byref(limit),p),
                          C.cast(C.byref(duration),p),C.cast(C.byref(tag),p))
            stream=streams[lane] if args.mode=='dual-stream' else streams[0]
            before=time.monotonic_ns()
            checked('cudaLaunchKernel',kernel,Dim3(1,1,1),Dim3(32,1,1),params,0,stream)
            launch_bounds.append([before,time.monotonic_ns()])
        checked('cudaDeviceSynchronize'); sync_end=time.monotonic_ns()
        for lane in range(lanes):
            host=(C.c_ulonglong*elements)()
            checked('cudaMemcpy',C.cast(host,p),buffers[lane],nbytes,2)
            n=int(host[2]); tag=args.task*100000+round_*10+lane
            if not 1<n<=count_limit or host[3]!=tag or not host[0]<host[1]: raise RuntimeError('Malformed kernel output')
            samples=[[int(host[4+i*4]),int(host[5+i*4]),int(host[6+i*4]),int(host[7+i*4])] for i in range(n)]
            if any(a[0]>b[0] for a,b in zip(samples,samples[1:])): raise RuntimeError('Nonmonotonic device timer')
            verify_checksums(samples,tag)
            row=dict(task=args.task,pid=os.getpid(),round=round_,lane=lane,
                begin_device_ns=int(host[0]),end_device_ns=int(host[1]),tag=tag,
                samples=samples,sample_count=n,sample_capacity=count_limit,
                sample_capacity_exhausted=n==count_limit,checksum_validated=True,
                host_launch_ns=launch_bounds[lane],host_sync_end_ns=sync_end)
            records.append(row)
            emit('kernel_complete',**{k:v for k,v in row.items() if k!='samples'})
        time.sleep(.01)
    for stream in streams: checked('cudaStreamDestroy',stream)
    for buf in buffers: checked('cudaFree',buf)
    checked('cudaLibraryUnload',library)
    result=dict(status='PASS',metadata=info,kernels=records,
        limitation='Kernel envelopes include preemption; globaltimer and SMID are target-specific diagnostics, not proof of simultaneous SM residency or full application overlap')
    save(folder/'result.json',result); emit('complete',status='PASS',kernels=len(records),buffers_freed=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--backend',choices=['native','nixie'],default='native')
    p.add_argument('--mode',choices=['single','single-stream-pair','dual-stream'],default='single')
    p.add_argument('--task',type=int,default=1); p.add_argument('--rounds',type=int,default=8)
    p.add_argument('--duration-ms',type=int,default=10)
    p.add_argument('--go-file',type=Path);p.add_argument('--compile-only',action='store_true')
    a=p.parse_args()
    if not 1<=a.duration_ms<=20 or not 1<=a.rounds<=32: p.error('Resource bounds: 1..20 ms and 1..32 rounds')
    try: run(a)
    except BaseException as exc:
        row=emit('failure',error=repr(exc));
        if a.run_dir.exists(): save(a.run_dir/'failure.json',row)
        traceback.print_exc(); raise
