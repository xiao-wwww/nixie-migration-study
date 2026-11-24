"""E4 candidate: bounded wide-grid A, external arrivals, B checks after the window."""
from array import array
import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import time
import traceback

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'nixie-wsl-completion-20261024/scripts'))
import overlap_probe as probe
MIB=1024**2
A_BYTES=32*MIB
SOURCE=r'''
extern "C" __global__ void a_compute(unsigned long long* out,
    unsigned count_limit, unsigned long long iterations_limit, unsigned long long tag) {
  unsigned gid=blockIdx.x*blockDim.x+threadIdx.x;
  if (gid>=count_limit) return;
  unsigned long long first, now, x=tag+gid+1; unsigned sm;
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(first));
  for (unsigned long long iteration=1;iteration<=iterations_limit;++iteration) {
    for (unsigned j=0;j<128;++j)
      asm volatile("mad.lo.u64 %0, %0, 2862933555777941757, 3037000493;" : "+l"(x));
  }
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(now));
  out[gid]=x;
  if (threadIdx.x==0) {
    asm volatile("mov.u32 %0, %%smid;" : "=r"(sm));
    out[count_limit+3*blockIdx.x]=first;out[count_limit+3*blockIdx.x+1]=now;out[count_limit+3*blockIdx.x+2]=sm;
  }
}
extern "C" __global__ void a_memory(unsigned char* state,unsigned long long* out,unsigned long long size,unsigned passes) {
  unsigned gid=blockIdx.x*blockDim.x+threadIdx.x,total=gridDim.x*blockDim.x,sm;
  unsigned long long first,now;
  asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(first));
  volatile unsigned char* input=state;
  unsigned long long sum=0;
  for (unsigned pass=0;pass<passes;++pass)
    for (unsigned long long i=gid;i<size;i+=total) sum+=input[i];
  out[gid]=sum;
  if (threadIdx.x==0) {
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(now));
    asm volatile("mov.u32 %0, %%smid;" : "=r"(sm));
    out[total+3*blockIdx.x]=first;out[total+3*blockIdx.x+1]=now;out[total+3*blockIdx.x+2]=sm;
  }
}
extern "C" __global__ void b_update(unsigned char* state,unsigned long long size,
    unsigned long long compute_index,unsigned long long delay_iterations,unsigned long long tag) {
  for (unsigned long long i=32+threadIdx.x;i<size;i+=blockDim.x)
    state[i]=(unsigned char)(state[i]+compute_index);
  if (threadIdx.x==0) {
    unsigned long long x=tag+1;
    for (unsigned long long iteration=0;iteration<delay_iterations;++iteration)
      for (unsigned j=0;j<128;++j)
        asm volatile("mad.lo.u64 %0, %0, 2862933555777941757, 3037000493;" : "+l"(x));
    unsigned long long* out=(unsigned long long*)state;
    out[0]=compute_index;out[1]=x;out[2]=delay_iterations;out[3]=tag;
  }
}
extern "C" __global__ void b_marker(unsigned char* state,unsigned long long compute_index,
    unsigned long long delay_iterations,unsigned long long tag) {
  if (threadIdx.x!=0 || blockIdx.x!=0) return;
  unsigned long long x=tag+1;
  for (unsigned long long iteration=0;iteration<delay_iterations;++iteration)
    for (unsigned j=0;j<128;++j)
      asm volatile("mad.lo.u64 %0, %0, 2862933555777941757, 3037000493;" : "+l"(x));
  unsigned long long* out=(unsigned long long*)state;
  out[0]=compute_index;out[1]=x;out[2]=delay_iterations;out[3]=tag;
}
'''


def starttime():
    return int(Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19])


def run(args):
    root=args.root;folder=root/args.role;folder.mkdir()
    design=json.loads((root/'design.json').read_text())
    deadline=time.monotonic()+args.max_seconds
    def emit(event,**fields):
        row=dict(event=event,role=args.role,pid=os.getpid(),seed=args.seed,
            monotonic_ns=time.monotonic_ns(),wall_ns=time.time_ns(),**fields)
        os.write(1,(json.dumps(row)+'\n').encode())
        return row
    def save(path,value):probe.save(path,value)
    def wait(path):
        while not path.exists():
            if time.monotonic()>deadline:raise TimeoutError(str(path))
            time.sleep(.001)
        return json.loads(path.read_text())
    required={'NIXIE_BOUNDED_EVICTION':'1','NIXIE_BOUNDED_SESSION':design['session_id'],
        'NIXIE_BOUNDED_SCOPE':'independent-default-stream-single-submit-v1'}
    if any(os.environ.get(k)!=v for k,v in required.items()):raise RuntimeError('Sealed bounded-transfer scope is absent')
    # All CUDA calls, including checkpoint reads, use this sole submitting thread.
    runtime=C.CDLL(str(probe.VENV/'cuda_runtime/lib/libcudart.so.12'),mode=C.RTLD_GLOBAL)
    process=C.CDLL(None);p=C.c_void_p;pp=C.POINTER(p)
    spec={'cudaSetDevice':[C.c_int],'cudaMalloc':[pp,C.c_size_t],'cudaFree':[p],
        'cudaMemcpy':[p,p,C.c_size_t,C.c_int],'cudaDeviceSynchronize':[],
        'cudaLaunchKernel':[p,probe.Dim3,probe.Dim3,pp,C.c_size_t,p],
        'cudaLibraryLoadData':[pp,p,p,p,C.c_uint,p,p,C.c_uint],
        'cudaLibraryGetKernel':[pp,p,C.c_char_p],'cudaLibraryUnload':[p]}
    calls={name:probe.api(process,name,types) for name,types in spec.items()}
    bindings={name:probe.binding(call) for name,call in calls.items()}
    expected=Path(design['expected_sidecar_path']).resolve()
    if hashlib.sha256(expected.read_bytes()).hexdigest()!=design['binary_sha256']['libnixiesidecar.so']:
        raise RuntimeError('Wrong isolated sidecar hash')
    for name in ('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize'):
        bound=Path(bindings[name]['path']).resolve()
        if bound!=expected:
            raise RuntimeError('Wrong isolated sidecar binding/hash: '+name)
    def checked(name,*values):
        status=calls[name](*values)
        if status:raise RuntimeError(f'{name}: {status}')
    checked('cudaSetDevice',0);checked('cudaFree',None)
    probe.SOURCE=SOURCE;binary,compiler=probe.compile_cubin(folder)
    library=p();checked('cudaLibraryLoadData',C.byref(library),C.cast(binary,p),None,None,0,None,None,0)
    kernels={}
    for name in ('a_compute','a_memory','b_update','b_marker'):
        kernel=p();checked('cudaLibraryGetKernel',C.byref(kernel),library,name.encode());kernels[name]=kernel
    def launch(name,values,threads,blocks=1):
        params=(p*len(values))(*(C.cast(C.byref(value),p) for value in values))
        checked('cudaLaunchKernel',kernels[name],probe.Dim3(blocks,1,1),probe.Dim3(threads,1,1),params,0,None)
    allocations=[]
    def allocate(size):
        pointer=p();checked('cudaMalloc',C.byref(pointer),size)
        if not pointer.value:raise RuntimeError('Null allocation')
        allocations.append((pointer,size));return pointer
    host=bytearray(MIB);view=(C.c_ubyte*MIB).from_buffer(host)
    def fill(pointer,size,index):
        pattern=bytes((i+37*index+args.seed)&255 for i in range(256))*(MIB//256)
        for offset in range(0,size,MIB):
            host[:]=pattern
            if args.role=='B' and offset==0:host[:32]=bytes(32)
            checked('cudaMemcpy',p(pointer.value+offset),C.cast(view,p),MIB,1)
        checked('cudaDeviceSynchronize')
    sizes=[A_BYTES,A_BYTES] if args.role=='A' else [args.size_mib*MIB//2]*2
    for index,size in enumerate(sizes):fill(allocate(size),size,index)
    info=emit('ready',starttime_ticks=starttime(),allocations=[dict(pointer=q.value,bytes=n) for q,n in allocations],
        size_mib=args.size_mib,session_id=design['session_id'],sealed_scope=required['NIXIE_BOUNDED_SCOPE'],
        compiler=compiler,bindings=bindings,default_stream=True,submitting_threads=1)
    save(folder/'ready.json',info)
    if args.role=='A':
        wait(root/'A-go.json');pointer=allocations[0][0];result_storage=allocations[1][0]
        iterations=design['A']['iterations'];tag_base=design['A']['tag_base'];kind=design['A']['kind']
        grid=design['A']['grid'];threads=design['A']['threads'];total=grid*threads
        slot_bytes=(total+3*grid)*8;output_bytes=slot_bytes*design['A']['requests']
        if total>65536 or output_bytes>A_BYTES or grid>256 or threads>256:raise RuntimeError('Frozen E4 output bound exceeded')
        mask=(1<<64)-1;beta=probe.advance_checksum(0,iterations*128)
        alpha=(probe.advance_checksum(1,iterations*128)-beta)&mask
        passes=design['A']['memory_passes'];tail=A_BYTES
        memory_reference=array('Q',[((i+args.seed)&255)*((tail-1-i)//total+1)*passes for i in range(total)]).tobytes()
        completed=0;pending=[]
        for number in range(design['A']['requests']):
            arrival=wait(root/'arrivals'/f'{number:04d}.json');visible=time.monotonic_ns()
            tag=tag_base+number*total;slot=p(result_storage.value+number*slot_bytes);start=time.monotonic_ns()
            if kind=='memory':launch('a_memory',[pointer,slot,C.c_ulonglong(A_BYTES),C.c_uint(passes)],threads,grid)
            else:launch('a_compute',[slot,C.c_uint(total),C.c_ulonglong(iterations),C.c_ulonglong(tag)],threads,grid)
            launch_return=time.monotonic_ns();checked('cudaDeviceSynchronize');sync_end=time.monotonic_ns()
            pending.append(dict(request_id=number,tag=tag,scheduled_ns=arrival['scheduled_ns'],
                emitted_ns=arrival['emitted_ns'],visible_ns=visible,launch_start_ns=start,
                launch_return_ns=launch_return,sync_end_ns=sync_end,output_slot_offset=number*slot_bytes))
            emit('request_kernel_complete',**pending[-1]);completed+=1
        save(folder/'measurement-done.json',emit('measurement_done',completed=completed,sync_end_ns=sync_end,
            output_validation='DEFERRED_UNTIL_FIXED_OBSERVATION_END'))
        observation=wait(root/'observation-end.json')
        verification_start=time.monotonic_ns()
        deferred=bytearray(output_bytes);deferred_view=(C.c_ubyte*output_bytes).from_buffer(deferred)
        checked('cudaMemcpy',C.cast(deferred_view,p),result_storage,output_bytes,2)
        readback_end=time.monotonic_ns()
        raw_output_file='A.raw-output-slots.bin'
        (root/raw_output_file).write_bytes(deferred)
        raw_output_sha256=hashlib.sha256(deferred).hexdigest()
        with (root/'A.requests.jsonl').open('x',buffering=1) as log:
            for record in pending:
                number=record['request_id'];tag=record['tag'];offset=record['output_slot_offset']
                expected=memory_reference if kind=='memory' else array('Q',[(alpha*(tag+i+1)+beta)&mask for i in range(total)]).tobytes()
                raw=bytes(deferred[offset:offset+total*8])
                diagnostics=struct.unpack_from('<'+'Q'*(grid*3),deferred,offset+total*8)
                if raw!=expected:raise RuntimeError('E4 full per-thread output mismatch')
                if any(diagnostics[3*i]>=diagnostics[3*i+1] for i in range(grid)):raise RuntimeError('Malformed diagnostic block envelope')
                actual_digest=hashlib.sha256(raw).hexdigest();expected_digest=hashlib.sha256(expected).hexdigest();verified=time.monotonic_ns()
                row=emit('request_complete',**record,iterations=iterations,
                    verification_start_ns=verification_start,readback_end_ns=readback_end,verified_ns=verified,verification_end_ns=verified,
                    checksum_validated=True,full_output_verified=True,output_elements=total,
                    output_sha256=actual_digest,expected_output_sha256=expected_digest,
                    workload=kind,grid=grid,threads=threads,memory_passes=passes,
                    mad_operations=iterations*128*total if kind!='memory' else 0,
                    memory_read_bytes=tail*passes if kind=='memory' else 0,
                    diagnostic_smid_set=sorted({int(diagnostics[3*i+2]) for i in range(grid)}),
                    diagnostic_device_begin_ns=min(int(diagnostics[3*i]) for i in range(grid)),
                    diagnostic_device_end_ns=max(int(diagnostics[3*i+1]) for i in range(grid)))
                log.write(json.dumps(row)+'\n')
        save(folder/'output-verification.json',emit('output_verification',status='PASS',verified_requests=completed,
            verification_start_ns=verification_start,readback_end_ns=readback_end,verified_bytes=output_bytes,
            verification_end_ns=time.monotonic_ns(),raw_output_file=raw_output_file,raw_output_sha256=raw_output_sha256,
            slot_bytes=slot_bytes,output_elements=total,grid=grid,threads=threads,
            observation_end_scheduled_ns=observation['scheduled_ns'],last_sync_end_ns=sync_end))
        result=dict(status='PASS',completed=completed,iterations=iterations,tag_base=tag_base,
            request_log='A.requests.jsonl',kind=kind,seed=args.seed,pid=os.getpid(),grid=grid,threads=threads)
    else:
        pre_iterations=design['B']['pre_pause_iterations'];post_iterations=design['B']['post_compute_iterations']
        def checkpoint(round_id,phase,index,marker=False,**extra):
            verification_start=time.monotonic_ns()
            states=[];outputs=[]
            for buffer_index,(pointer,size) in enumerate(allocations):
                shift=37*buffer_index+args.seed+index*(index+1)//2
                pattern=bytes((i+shift)&255 for i in range(256))*(MIB//256)
                tag=args.seed*100000+index*10+buffer_index
                delay=pre_iterations if marker else post_iterations
                expected_header=struct.pack('<QQQQ',index,probe.advance_checksum(tag+1,delay*128),delay,tag) if index or marker else bytes(32)
                digest=hashlib.sha256();output_digest=None
                for offset in range(0,size,MIB):
                    checked('cudaMemcpy',C.cast(view,p),p(pointer.value+offset),MIB,2)
                    expected=bytearray(pattern) if offset==0 else pattern
                    if offset==0:expected[:32]=expected_header;output_digest=hashlib.sha256(host[:32]).hexdigest()
                    if host!=expected:raise RuntimeError(f'B state mismatch round={round_id} phase={phase} buffer={buffer_index} offset={offset}')
                    digest.update(host)
                states.append(digest.hexdigest());outputs.append(output_digest)
            row=emit('checkpoint',round_id=round_id,phase=phase,compute_index=index,
                state_sha256=states,output_sha256=outputs,state_bytes=sizes,verified_bytes=sum(sizes),
                full_state_verified=True,full_output_verified=True,verification_start_ns=verification_start,
                verification_end_ns=time.monotonic_ns(),**extra)
            with (folder/('restored-state.jsonl' if marker else 'checkpoints.jsonl')).open('a') as stream:stream.write(json.dumps(row)+'\n')
            return row
        for event in design['events']:
            round_id=event['round_id'];round_dir=root/'rounds'/f'{round_id:03d}'
            wait(round_dir/'begin.json')
            checkpoint(round_id,'before_evict',round_id)
            index=round_id+1;begin=time.monotonic_ns()
            for buffer_index,(pointer,size) in enumerate(allocations):
                tag=args.seed*100000+round_id*10+buffer_index
                launch('b_marker',[pointer,C.c_ulonglong(round_id),C.c_ulonglong(pre_iterations),C.c_ulonglong(tag)],32)
            enqueue_return=time.monotonic_ns()
            if event['planned_pause']=='idle':checked('cudaDeviceSynchronize')
            save(round_dir/'B.armed.json',emit('round_armed',round_id=round_id,planned_pause=event['planned_pause'],
                marker_begin_ns=begin,enqueue_return_ns=enqueue_return,compute_index=round_id,
                pending_interpretation='Only daemon default-stream query establishes actual idle/inflight coverage'))
            wait(round_dir/'restore-done.json')
            # Restore may make B resident earlier; foreground measurements must
            # finish their fixed window before any B readback or resumed compute.
            wait(root/'B-resume-compute.json')
            checked('cudaDeviceSynchronize')
            checkpoint(round_id,'after_restore_before_compute',round_id,marker=True)
            post_launch=time.monotonic_ns()
            for buffer_index,(pointer,size) in enumerate(allocations):
                tag=args.seed*100000+index*10+buffer_index
                launch('b_update',[pointer,C.c_ulonglong(size),C.c_ulonglong(index),C.c_ulonglong(post_iterations),C.c_ulonglong(tag)],256)
            checked('cudaDeviceSynchronize');post_sync=time.monotonic_ns()
            value=checkpoint(round_id,'after_restore_compute',index,
                post_restore_launch_ns=post_launch,post_restore_sync_ns=post_sync)
            save(round_dir/'B.completed.json',value)
        result=dict(status='PASS',completed_roundtrips=len(design['events']),seed=args.seed,pid=os.getpid(),
            verified_bytes_each=sum(sizes),checkpoint_log='B/checkpoints.jsonl')
    # Keep the actual registered worker alive while its wrapper still owns it.
    # The controller verifies both identities before allowing any client exit.
    finish=emit('finish_ready',status='PASS',starttime_ticks=starttime(),
        allocations=[dict(pointer=q.value,bytes=n) for q,n in allocations],allocated_bytes=sum(sizes),
        result_summary=result,allocation_release_authorized=False)
    save(folder/'finish-ready.json',finish)
    release=wait(root/'release-workers.json')
    if release.get('session_id')!=design['session_id'] or release.get('roles')!=['A','B']:
        raise RuntimeError('Invalid joint worker release')
    emit('exit_release_observed',release=release)
    for pointer,size in reversed(allocations):checked('cudaFree',pointer)
    checked('cudaLibraryUnload',library)
    result.update(completed_ns=time.monotonic_ns(),freed_bytes=sum(sizes),starttime_ticks=starttime())
    save(folder/'result.json',result);emit('complete',status='PASS')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--role',choices=['A','B'],required=True)
    parser.add_argument('--size-mib',type=int,choices=[16,256,1024],required=True)
    parser.add_argument('--seed',type=int,required=True)
    parser.add_argument('--max-seconds',type=int,default=600)
    args=parser.parse_args()
    try:run(args)
    except BaseException:
        traceback.print_exc();raise
