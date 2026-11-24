"""Three-role artificial group-stop calibration; no training or formal E2 claim."""
import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bounded_e1_v3 as guard
import overlap_probe as probe

MIB = 1024**2
ITERATIONS = 1024
SOURCE = r'''
extern "C" __global__ void device_samples(unsigned long long* out,
    unsigned count_limit, unsigned long long iterations_limit, unsigned long long tag) {
  if (threadIdx.x != 0 || blockIdx.x != 0) return;
  unsigned long long first, now, x=tag+1;
  unsigned sm, n=0;
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(first));
  for (unsigned long long iteration=1; iteration<=iterations_limit; ++iteration) {
    for (unsigned j=0; j<128; ++j)
      asm volatile("mad.lo.u64 %0, %0, 2862933555777941757, 3037000493;" : "+l"(x));
    if (iteration%16==0 || iteration==iterations_limit) {
      asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(now));
      asm volatile("mov.u32 %0, %%smid;" : "=r"(sm));
      if (n<count_limit) {
        out[4+n*4]=now; out[5+n*4]=sm; out[6+n*4]=x; out[7+n*4]=iteration;
        ++n;
      }
    }
  }
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(now));
  out[0]=first; out[1]=now; out[2]=n; out[3]=tag;
}
'''


def run(args):
    root = args.root
    folder = root / args.role
    folder.mkdir()
    deadline = time.monotonic() + 120
    def emit(event, **fields):
        row = dict(event=event, role=args.role, pid=os.getpid(),
                   monotonic_ns=time.monotonic_ns(), wall_ns=time.time_ns(), **fields)
        print(json.dumps(row), flush=True)
        return row
    def save(name, data):
        probe.save(folder / name, data)
    def wait(path):
        while not path.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError(str(path))
            time.sleep(.001)
        return json.loads(path.read_text())

    # Every CUDA operation stays on this one Python thread. No driver allocation.
    runtime = C.CDLL(str(probe.VENV/'cuda_runtime/lib/libcudart.so.12'), mode=C.RTLD_GLOBAL)
    process = C.CDLL(None)
    p = C.c_void_p
    pp = C.POINTER(p)
    spec = {'cudaSetDevice':[C.c_int], 'cudaMalloc':[pp,C.c_size_t],
        'cudaFree':[p], 'cudaMemcpy':[p,p,C.c_size_t,C.c_int],
        'cudaDeviceSynchronize':[], 'cudaLaunchKernel':[p,probe.Dim3,probe.Dim3,pp,C.c_size_t,p],
        'cudaLibraryLoadData':[pp,p,p,p,C.c_uint,p,p,C.c_uint],
        'cudaLibraryGetKernel':[pp,p,C.c_char_p], 'cudaLibraryUnload':[p]}
    calls = {name:probe.api(process,name,types) for name,types in spec.items()}
    bindings = {name:probe.binding(call) for name,call in calls.items()}
    for name in ('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize'):
        if Path(bindings[name]['path']).name != 'libnixiesidecar.so':
            raise RuntimeError(f'Bypassed sidecar: {name}: {bindings[name]}')
    def checked(name, *values):
        status = calls[name](*values)
        if status:
            emit('cuda_error', symbol=name, status=status)
            raise RuntimeError(f'{name}: {status}')
    checked('cudaSetDevice',0)
    checked('cudaFree',None)
    allocations = []
    def allocate(size):
        pointer = p()
        begun = time.monotonic_ns()
        emit('allocation_requested', bytes=size)
        checked('cudaMalloc',C.byref(pointer),size)
        if not pointer.value:
            raise RuntimeError('Null allocation')
        allocations.append((pointer,size))
        emit('allocation_returned', pointer=pointer.value, bytes=size, request_ns=begun)
        return pointer

    result = dict(status='FAIL',role=args.role,bindings=bindings)
    if args.role == 'B':
        host = bytearray(MIB)
        view = (C.c_ubyte*MIB).from_buffer(host)
        expected = [];initial = []
        for index in range(2):
            pointer = allocate(128*MIB)
            # Distinct repeated 256-byte patterns give full bytewise checks.
            pattern = bytes((i+37*index+11)&255 for i in range(256))*(MIB//256)
            host[:] = pattern
            digest = hashlib.sha256()
            for offset in range(0,128*MIB,MIB):
                checked('cudaMemcpy',p(pointer.value+offset),C.cast(view,p),MIB,1)
                digest.update(host)
            checked('cudaDeviceSynchronize')
            source_sha=digest.hexdigest();readback=hashlib.sha256()
            for offset in range(0,128*MIB,MIB):
                checked('cudaMemcpy',C.cast(view,p),p(pointer.value+offset),MIB,2)
                if host != pattern:
                    raise RuntimeError(f'B initial GPU byte mismatch: buffer {index}, offset {offset}')
                readback.update(host)
            if readback.hexdigest()!=source_sha:
                raise RuntimeError('B initial readback SHA mismatch')
            expected.append(source_sha);initial.append(readback.hexdigest())
        save('ready.json',emit('ready',allocations=[dict(pointer=q.value,bytes=n) for q,n in allocations],
             managed_bytes=256*MIB,expected_state_sha256=expected,initial_state_sha256=initial))
        wait(root/'release-B.json')
        actual = []
        for index,(pointer,size) in enumerate(allocations):
            digest = hashlib.sha256()
            pattern = bytes((i+37*index+11)&255 for i in range(256))*(MIB//256)
            for offset in range(0,size,MIB):
                checked('cudaMemcpy',C.cast(view,p),p(pointer.value+offset),MIB,2)
                if host != pattern:
                    raise RuntimeError(f'B state byte mismatch: buffer {index}, offset {offset}')
                digest.update(host)
            actual.append(digest.hexdigest())
        if actual != expected:
            raise RuntimeError('B full-state SHA mismatch')
        result.update(status='PASS',verified_bytes=256*MIB,expected_state_sha256=expected,
            initial_state_sha256=initial,final_state_sha256=actual)
    elif args.role == 'C':
        save('ready.json',emit('ready',managed_bytes=0))
        trigger = wait(root/'trigger.json')
        emit('trigger_observed',trigger=trigger)
        allocate(256*MIB)
        save('allocated.json',emit('pressure_acquired',managed_bytes=256*MIB))
        wait(root/'release-C.json')
        result.update(status='PASS',trigger=trigger,managed_bytes=256*MIB)
    else:
        # Reuse the compiler utility only; the historical source file is untouched.
        probe.SOURCE=SOURCE
        binary,compiler = probe.compile_cubin(folder)
        library=p();kernel=p()
        checked('cudaLibraryLoadData',C.byref(library),C.cast(binary,p),None,None,0,None,None,0)
        checked('cudaLibraryGetKernel',C.byref(kernel),library,b'device_samples')
        pointer=allocate(8*MIB)
        count_limit=8192;elements=4+4*count_limit
        host=(C.c_ulonglong*elements)()
        save('ready.json',emit('ready',managed_bytes=8*MIB,pointer=pointer.value,compiler=compiler,
            iterations=ITERATIONS,mad_operations=ITERATIONS*128))
        records=[]
        for number in range(100):
            arrival=wait(root/'arrivals'/f'{number:03d}.json')
            visible=time.monotonic_ns()
            limit=C.c_uint(count_limit);iterations=C.c_ulonglong(ITERATIONS);tag=C.c_ulonglong(number+1000)
            params=(p*4)(C.cast(C.byref(pointer),p),C.cast(C.byref(limit),p),
                         C.cast(C.byref(iterations),p),C.cast(C.byref(tag),p))
            start=time.monotonic_ns()
            emit('request_start',request_id=number,scheduled_ns=arrival['scheduled_ns'],visible_ns=visible,service_start_ns=start)
            checked('cudaLaunchKernel',kernel,probe.Dim3(1,1,1),probe.Dim3(32,1,1),params,0,None)
            launch_return=time.monotonic_ns()
            checked('cudaDeviceSynchronize');sync_end=time.monotonic_ns()
            checked('cudaMemcpy',C.cast(host,p),pointer,C.sizeof(host),2)
            count=int(host[2])
            if not 1<count<count_limit or host[3]!=tag.value or not host[0]<host[1]:
                raise RuntimeError('Malformed or truncated A kernel output')
            samples=[[int(host[4+i*4+j]) for j in range(4)] for i in range(count)]
            probe.verify_checksums(samples,tag.value)
            if samples[-1][3]!=ITERATIONS or count!=ITERATIONS//16:
                raise RuntimeError('Incomplete fixed arithmetic workload')
            if any(left[0]>right[0] for left,right in zip(samples,samples[1:])):
                raise RuntimeError('Device timer reversed')
            row=emit('request_complete',request_id=number,scheduled_ns=arrival['scheduled_ns'],
                emitted_ns=arrival['emitted_ns'],visible_ns=visible,service_start_ns=start,
                launch_return_ns=launch_return,sync_end_ns=sync_end,verified_ns=time.monotonic_ns(),
                device_begin_ns=int(host[0]),device_end_ns=int(host[1]),checksum_validated=True,
                iterations=ITERATIONS,mad_operations=ITERATIONS*128,final_checksum=samples[-1][2])
            records.append(row)
        save('measurement-done.json',emit('measurement_done',requests=len(records)))
        # Keep A registered until C has released its pressure; no extra allocation.
        wait(root/'release-A.json')
        checked('cudaLibraryUnload',library)
        result.update(status='PASS',requests=records,completed=len(records))
    for pointer,size in reversed(allocations):
        checked('cudaFree',pointer)
        emit('allocation_freed',pointer=pointer.value,bytes=size)
    result.update(completed_ns=time.monotonic_ns(),freed_bytes=sum(n for _,n in allocations))
    save('result.json',result)
    emit('complete',status='PASS')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--role',choices=['A','B','C'],required=True)
    args=parser.parse_args()
    try:
        run(args)
    except BaseException:
        traceback.print_exc()
        raise
