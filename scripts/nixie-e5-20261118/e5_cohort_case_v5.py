"""E5 v5: common pilot/formal controller with fixed-arrival B restoration.

Formal entry additionally requires externally frozen six-pilot gates and the
original 18-cell manifest. Quotas alone never prove ABC pressure. Application,
core, resource floors and ownership cleanup are preserved from v4c.
"""
import argparse
import hashlib
import ctypes
import mmap
import stat
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE));sys.path.insert(0,str(HERE.parent/'nixie-e0-20261118'))
import bounded_e1_v3 as g
import e2_pressure_pilot_v3 as stable
from run_capacity_hostfix_gates import start_bounded
from run_cublas import APPS,PY,environment
from monitor_cohort_v2 import installed,identity
from e5_role_audit_v3 import audit_role_numerics
import e5_formal_admission_v1 as formal
import e5_restore_schedule_v1 as restore
h=g.h
MIB=1024**2
SCOPE='torch-primary-single-submit-cooperative-v1'
WORKER_SHA='890bf7eb8fd03fed0ac261ee742bd20bf3c36a005f45dbf91b6f94b88ee89d72'
GPU_UUID='GPU-0f63e836-56e0-8291-5916-408b84e513b7'
RESTORE_POLICY=dict(schema='e5-next-fixed-A-arrival-v1',selection='earliest_scheduled_strictly_after_selection_ns',
    tie_break='minimum_request_id',selection_after=['C_exit0_registry_drained','C_independent_numerical_PASS','c_released_terminal'],
    dispatch='once_on_selected_original_marker',no_future='immediate_restore_force_scene_NOT_COVERED',
    resource_max_age_ns=3_000_000_000,strict_restore_gpu_extra_bytes=1024**3,no_followup_selection=True)
SCENE_POLICY=dict(required_pending_windows=dict(wait=['wait_to_C_admission'],global_=['arrival','restore_b'],local=['arrival','restore_b']),max_C_emission_lateness_ns=10_000_000)
SCENE_POLICY['required_pending_windows']['global']=SCENE_POLICY['required_pending_windows'].pop('global_')


def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
DIRECT_HASH_PATHS=frozenset((
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublas.so.12',
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublasLt.so.12'))
DIRECT_HASH_RECEIPTS=[]

def file_identity(info):
    return dict(device=info.st_dev,inode=info.st_ino,size=info.st_size,
                mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns)

def direct_sha256(path,chunk_bytes=4*1024*1024,alignment=4096):
    """Return digest and actual I/O receipt; require stable regular-file identity."""
    if not hasattr(os,'O_DIRECT') or not hasattr(os,'preadv'):
        raise RuntimeError('Linux O_DIRECT and preadv are required; no cached fallback')
    if chunk_bytes<=0 or alignment<=0 or chunk_bytes%alignment:
        raise ValueError('Positive aligned chunk size required')
    path=Path(path).resolve(strict=True)
    if not path.is_absolute():raise ValueError('Absolute existing path required')
    begin=time.monotonic_ns();fd=os.open(path,os.O_RDONLY|os.O_DIRECT|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):raise ValueError('Regular file required')
        digest=hashlib.sha256();offset=0;calls=0;short_reads=[]
        with mmap.mmap(-1,chunk_bytes,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,
                       prot=mmap.PROT_READ|mmap.PROT_WRITE) as storage:
            address=ctypes.addressof(ctypes.c_char.from_buffer(storage))
            if address%alignment:raise RuntimeError('Anonymous buffer is not sufficiently aligned')
            view=memoryview(storage)
            try:
                while offset<before.st_size:
                    if offset%alignment:raise RuntimeError('Unaligned nonfinal short read; no fallback')
                    while True:
                        try:count=os.preadv(fd,[view],offset);break
                        except InterruptedError:continue
                    calls+=1
                    if count<=0 or count>before.st_size-offset:
                        raise RuntimeError('Unexpected EOF or size change during direct read')
                    part=view[:count]
                    try:digest.update(part)
                    finally:part.release()
                    if count<chunk_bytes:short_reads.append(dict(offset=offset,bytes=count,ends_at_expected_EOF=offset+count==before.st_size))
                    offset+=count
            finally:view.release()
        after=os.fstat(fd);pathname=os.stat(path)
        if file_identity(before)!=file_identity(after) or file_identity(after)!=file_identity(pathname):
            raise RuntimeError('File generation/size/timestamps changed during direct verification')
        return digest.hexdigest(),dict(path=str(path),io_mode='O_RDONLY|O_DIRECT|O_CLOEXEC + preadv',
            cached_read_fallback=False,chunk_bytes=chunk_bytes,alignment_bytes=alignment,buffer_address_mod_alignment=address%alignment,
            bytes_read=offset,preadv_calls=calls,short_reads=short_reads,identity_before=file_identity(before),identity_after=file_identity(after),
            begin_ns=begin,end_ns=time.monotonic_ns())
    finally:os.close(fd)

def sha(path):
    canonical=str(Path(path).resolve(strict=True))
    if canonical in DIRECT_HASH_PATHS:
        digest,receipt=direct_sha256(canonical)
        DIRECT_HASH_RECEIPTS.append(dict(receipt,sha256=digest))
        return digest
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024**2),b''):value.update(block)
    return value.hexdigest()
def canonical_sha(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def save(path,value):
    path=Path(path);temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value,indent=2)+'\n');os.replace(temporary,path)
def process_identity(pid):
    raw=(Path('/proc')/str(pid)/'stat').read_text();head,tail=raw.rsplit(')',1);fields=tail.split()
    if int(head.split('(',1)[0])!=pid:raise RuntimeError('PID identity differs')
    return dict(pid=pid,starttime_ticks=int(fields[19]),pgid=int(fields[2]))


def native_approval_path(reference):
    name=reference['audit_file']
    if name not in ('independent-native-audit-v1.json','independent-native-audit-v3.json'):
        raise ValueError('Explicit safe Native approval basename required')
    return Path(reference['root'])/name


def validate_native_identity(role,ref,design,training,seeds,repeat,arrival,equivalence,numerical_profile_sha256,old_worker,new_worker):
    if design['seeds'][role]!=seeds[role] or design['repeat']!=repeat:
        raise ValueError('Native seed/repeat differs')
    if role in ('B','C') and (training['width']!=1024 or design['training']['width']!=1024):raise ValueError('New B/C reference requires the W1024 cohort')
    same_work=design['training']=={**design['training'],**training}
    same_worker=design['script_sha256']['worker']==WORKER_SHA
    if role=='A' and design['A']['arrival']!=arrival:raise ValueError('A reference arrival pattern differs')
    if same_worker and same_work:
        if ref['audit_file']!='independent-native-audit-v3.json':raise ValueError('New-worker reference requires Native v3 approval')
        return
    if role!='A' or not equivalence:raise ValueError('Native training/worker differs without role-A equivalence')
    if equivalence.get('schema')!='e5-native-A-worker-equivalence-gate-v2' or equivalence.get('status')!='PASS' or equivalence.get('errors') or equivalence.get('role')!='A':
        raise ValueError('Role-A equivalence approval invalid')
    if equivalence['candidate_worker_sha256']!=WORKER_SHA or equivalence['reference_worker_sha256']!=design['script_sha256']['worker']:
        raise ValueError('Role-A equivalence worker pair differs')
    if training['width']!=1024 or design['training']['width']!=4096 or design['training']!={**design['training'],**training,'width':4096}:
        raise ValueError('Role-A equivalence limited to the approved width guard change')
    before=b'width not in (4096,6144,8192)';after=b'width not in (1024,2048,4096,6144,8192)'
    if hashlib.sha256(old_worker).hexdigest()!=equivalence['reference_worker_sha256'] or hashlib.sha256(new_worker).hexdigest()!=WORKER_SHA or old_worker.count(before)!=1 or old_worker.replace(before,after)!=new_worker:
        raise ValueError('Role-A current complete worker bytes are not the approved one-line revision')
    selected=dict(root=Path(ref['root']).name,repeat=repeat,arrival=arrival,seed=seeds['A'],
        audit_file=ref['audit_file'],audit_sha256=ref['audit_sha256'],numerical_profile_sha256=numerical_profile_sha256)
    if equivalence['approved_references'].count(selected)!=1:raise ValueError('Exact Native A approval/profile not in equivalence gate')


def proc_memory_diagnostics(owned_workers,owned_daemons,proc_root=Path('/proc'),identity_reader=None):
    """Best-effort local observations, never a substitute for the resource guards.

    RSS includes shared pages and cannot be summed as unique physical memory.
    Missing/exited/reused identities are recorded without attributing their RSS.
    """
    identity_reader=identity_reader or process_identity
    result=dict(schema='e5-linux-memory-diagnostics-v1',diagnostic_only=True,
        begin_ns=time.monotonic_ns(),processes={},system={},
        scope='Per-process RSS and Linux meminfo are non-atomic diagnostics. RSS may double-count shared pages; Locked/Mlocked do not establish CUDA driver pinning.')
    def fields(raw):
        values={};byte_values={}
        for line in raw.splitlines():
            if ':' not in line:continue
            name,value=line.split(':',1);parts=value.split()
            if not parts:continue
            values[name]=value.strip()
            if len(parts)==2 and parts[1]=='kB':byte_values[name]=int(parts[0])*1024
        return values,byte_values
    try:
        raw=(proc_root/'meminfo').read_text();values,byte_values=fields(raw)
        result['system']=dict(status='OBSERVED',path=str(proc_root/'meminfo'),raw=raw,
            values=values,bytes=byte_values,observed_ns=time.monotonic_ns())
    except (OSError,ValueError) as exc:
        result['system']=dict(status='UNAVAILABLE',error=repr(exc),observed_ns=time.monotonic_ns())
    entries=[('role:'+role,dict(ident)) for role,ident in list(owned_workers.items())]
    entries.extend(('daemon:'+str(pid),dict(ident)) for pid,ident in list(owned_daemons.items()))
    for name,expected in entries:
        row=dict(expected_identity=expected,begin_ns=time.monotonic_ns())
        try:
            before=identity_reader(expected['pid']);row['identity_before']=before
            if before!=expected:raise ValueError('Owned identity changed before diagnostic read')
            path=proc_root/str(expected['pid'])/'status';raw=path.read_text()
            after=identity_reader(expected['pid']);row['identity_after']=after
            if after!=expected:raise ValueError('Owned identity changed during diagnostic read')
            values,byte_values=fields(raw)
            if int(values['Pid'])!=expected['pid']:raise ValueError('Status PID differs from owned identity')
            row.update(status='OBSERVED_STABLE_IDENTITY',path=str(path),raw=raw,values=values,
                memory_bytes=byte_values,rss_bytes=byte_values.get('VmRSS'),
                rss_anon_bytes=byte_values.get('RssAnon'),rss_file_bytes=byte_values.get('RssFile'),
                rss_shmem_bytes=byte_values.get('RssShmem'))
        except (OSError,ValueError,KeyError) as exc:row.update(status='UNAVAILABLE_OR_IDENTITY_CHANGED',error=repr(exc))
        row['end_ns']=time.monotonic_ns();result['processes'][name]=row
    result['end_ns']=time.monotonic_ns()
    return result


def complete_trace_prefix(raw):
    """Read only complete emitted lines while a worker may still be writing."""
    end=raw.rfind(b'\n')+1;prefix=raw[:end];events=[]
    for number,line in enumerate(prefix.decode('utf-8').splitlines(),1):
        if 'NIXIE_EVENT ' in line:line=line.split('NIXIE_EVENT ',1)[1]
        elif not line.lstrip().startswith('{'):continue
        row=json.loads(line)
        if isinstance(row,dict) and ('event_type' in row or 'event' in row):events.append(dict(row,_line=number))
    return events,dict(prefix_bytes=len(prefix),prefix_sha256=hashlib.sha256(prefix).hexdigest(),ignored_incomplete_tail_bytes=len(raw)-len(prefix))


def covered_compute_prefix(events,role,identity,session,forward_libraries,allow_inflight=False,canonical_path=None):
    """CPU-only prefix predicate; full-case independent audit checks all calls."""
    canonical_path=canonical_path or (lambda path:str(Path(path).resolve(strict=True)))
    allowed={'cublasSgemm_v2','cublasSgemmEx','cublasSgemmStridedBatched','cublasGemmEx','cublasGemmStridedBatchedEx','cublasLtMatmul'}
    def address(value):
        if type(value) is int:return value
        if isinstance(value,str):return int(value,0)
        raise ValueError('Invalid raw CUDA address')
    def route(row):
        path=canonical_path(row['forward_path'])
        if path not in forward_libraries or address(row['forward_address'])<=0:raise ValueError('Unfrozen forward DSO or null address')
        return path,address(row['forward_address'])
    primary=[e for e in events if e.get('event_type')=='e5_credit' and e.get('phase')=='primary_context_verified']
    if len(primary)!=1:raise ValueError('Exactly one role primary-context receipt required')
    receipt=primary[0];extra=receipt['extra']
    if any(receipt.get(k)!=v for k,v in dict(role=role,pid=identity['pid'],starttime_ticks=identity['starttime_ticks'],session_id=session).items()) or extra.get('device')!=0 or extra.get('checked_on_each_covered_submission') is not True or not 0<extra['current']==extra['primary']:
        raise ValueError('Role primary-context receipt differs')
    resolves=[];entered={};closed=set();pairs=[];symbols={};active=None
    for row in events:
        kind=row.get('event_type')
        if kind not in ('cublas_resolve','cublas_enter','cublas_exit','cublas_reject'):continue
        if row.get('pid')!=identity['pid'] or row.get('tid')!=identity['pid'] or row.get('hybrid') is not True:
            raise ValueError('Compute owner/thread/cohort differs')
        if kind=='cublas_reject':raise ValueError('Actual compute wrapper rejected: '+str(row.get('reason')))
        if row.get('status')!=0 or row.get('context_query_success') is not True:raise ValueError('Compute/resolve returned failure')
        path,forward=route(row)
        if row.get('symbol')!=row.get('api'):raise ValueError('Compute symbol/API mismatch')
        if kind=='cublas_resolve':
            if row.get('reason')!='versioned_DSO_RTLD_NOLOAD':raise ValueError('Unverified NVIDIA symbol resolution')
            resolves.append(row);continue
        api=row['api'];call=row['call_id']
        if api not in allowed or type(call) is not int or call<=0 or address(row['context'])!=extra['primary'] or address(row['primary_context'])!=extra['primary'] or row.get('primary_context_verified') is not True:
            raise ValueError('Actual compute lacks covered API or verified primary context')
        if row['monotonic_ns']<receipt['monotonic_ns']:raise ValueError('Compute predates role primary receipt')
        if kind=='cublas_enter':
            if row.get('reason')!='lease_held' or call in entered or active is not None:raise ValueError('Compute lease, call identity or single-submit order differs')
            matches=[e for e in resolves if e['symbol']==api and e['monotonic_ns']<=row['monotonic_ns'] and route(e)==(path,forward)]
            if len(matches)!=1:raise ValueError('Compute did not resolve exactly to frozen NVIDIA DSO')
            getters=('cublasLtMatmulDescGetAttribute','cublasLtMatrixLayoutGetAttribute') if api=='cublasLtMatmul' else ('cublasGetStream_v2','cublasGetPointerMode_v2')
            for getter in getters:
                if not any(e['symbol']==getter and e['monotonic_ns']<=row['monotonic_ns'] and route(e)[0]==path for e in resolves):raise ValueError('Frozen preflight getter resolution missing: '+getter)
            entered[call]=row;active=call
        else:
            if row.get('reason')!='returned' or call not in entered or call in closed or active!=call:raise ValueError('Compute exit lacks unique matching active entry')
            entry=entered[call]
            fields=('pid','tid','api','symbol','context','primary_context','forward_address','forward_path')
            if any(entry[k]!=row[k] for k in fields) or row['monotonic_ns']<entry['monotonic_ns']:raise ValueError('Compute enter/exit identity or time differs')
            closed.add(call);active=None;symbols[api]=symbols.get(api,0)+1
            pairs.append(dict(call_id=call,api=api,entry_line=entry['_line'],exit_line=row['_line'],enter_ns=entry['monotonic_ns'],exit_ns=row['monotonic_ns'],forward_path=path,forward_sha256=forward_libraries[path]))
    if not pairs:raise ValueError('No complete successful covered compute call')
    pending=sorted(set(entered)-closed)
    if pending and not allow_inflight:raise ValueError('Unexpected incomplete compute call at held readiness')
    return dict(status='PASS',role=role,completed_pairs=len(pairs),symbols=symbols,pairs=pairs,inflight_call_ids=pending,
        primary_context=extra['primary'],owner_tid=identity['pid'],forward_libraries=forward_libraries,
        scope='Covered complete CPU submission wrappers in this log prefix. lease_held/primary fields and actual owner TID match frozen wrapper path; no setter hook claim or device-completion/DMA inference.',
        stream_preflight_scope='Getter resolution is raw evidence. Per-call stream/capture checks and lease retention are enforced by frozen intercept_cublas.rs; they are not separate getter-call events.')


def required_symbol_bindings(bindings,sidecar_path,sidecar_sha256):
    required=('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize','cublasSgemm_v2','cublasGemmEx')
    for name in required:
        binding=bindings.get(name,{})
        if binding.get('path')!=sidecar_path or binding.get('file_sha256')!=sidecar_sha256:raise ValueError('Required submit/memory hook missing or wrong: '+name)
    return dict(required=list(required),setter_observation=bindings.get('cublasSetStream_v2'),
        setter_scope='Non-submitting setter is not interposed; CDLL(None) visibility is preserved as observed, not used as evidence of a hook.')


def validate_startup_order(receipt,cpu_ready):
    """Check the concrete recorded order before any application GPU permit."""
    events=receipt['events'];names=[x['stage'] for x in events]
    if receipt['phase']=='cpu_preload':
        if names!=['cpu_probe_all_ready'] or events[0]['manifest_exists'] or events[0]['daemon_identities']:
            raise ValueError('CPU probe must remain daemon/config absent')
        return
    expected=['before_daemon','daemon_unopened','all_cpu_ready_unopened','manifest_published','open_complete_zero_registry']
    if names!=expected:raise ValueError('Daemon/CPU/config/Open startup order differs')
    before,after,ready,published,opened=events;start=receipt['daemon_start']
    if start.get('status')!='PASS' or start.get('manifest_absent_at_begin') is not True or str(start['daemon_pid']) not in after['daemon_identities']:
        raise ValueError('Actual closed-daemon startup receipt failed')
    times=[before['sample']['end_ns'],start['begin_ns'],start['end_ns'],after['sample']['start_ns'],after['monotonic_ns'],
        min(x['monotonic_ns'] for x in cpu_ready.values()),max(x['monotonic_ns'] for x in cpu_ready.values()),ready['monotonic_ns'],
        published['monotonic_ns'],opened['open_completed_monotonic_ns'],opened['inventory_completed_monotonic_ns'],opened['monotonic_ns']]
    if times!=sorted(times):raise ValueError('Actual daemon/CPU/config/Open timestamps violate the frozen order')
    if before['daemon_identities'] or before['manifest_exists'] or len(after['daemon_identities'])!=1 or after['daemon_identities']!=ready['daemon_identities']:
        raise ValueError('Daemon identity or pre-start state differs')
    for row,minimum in ((before,4*1024**3),(after,1024**3),(ready,1024**3)):
        if row['manifest_exists'] or row['sample']['windows_minimum_bytes']!=minimum or row['sample']['windows_available_bytes']<minimum:
            raise ValueError('Startup/runtime memory floor or unpublished config differs')
    if after['registry_observed'] or ready['registry_observed'] or opened['registry_observed']:
        raise ValueError('GPU client registered before application permit')
    if not published['manifest_exists'] or not opened['manifest_exists'] or published['manifest_sha256']!=opened['manifest_sha256']:
        raise ValueError('Immutable manifest publication/Open binding differs')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','repo','build-manifest','source-manifest','host-guard-dir','profile','input-freeze'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--phase',choices=('cpu_preload','calibration','pilot','formal'),required=True)
    p.add_argument('--strategy',choices=('wait','global','local'),required=True)
    p.add_argument('--arrival',choices=('steady','burst'),required=True)
    p.add_argument('--repeat',type=int,choices=(1,2,3),default=1)
    p.add_argument('--preload-gate',type=Path)
    p.add_argument('--formal-manifest',type=Path);p.add_argument('--formal-case-id')
    p.add_argument('--formal-gates',type=Path);p.add_argument('--execution-ledger',type=Path)
    args=p.parse_args()
    formal_args=(args.formal_manifest,args.formal_case_id,args.formal_gates,args.execution_ledger)
    if (args.phase=='formal' and not all(formal_args)) or (args.phase!='formal' and any(formal_args)):
        p.error('Only formal requires all four explicit manifest/case/gates/ledger arguments')
    if (args.phase!='cpu_preload')!=(args.preload_gate is not None):p.error('GPU calibration/pilot require an explicit CPU-preload gate')
    root=args.root.resolve();mirror=HERE/root.name;repo=args.repo.resolve();worker=HERE/'e5_app_worker_v3.py'
    if root.parent!=Path('/home/biubiu/nixie-experiments') or not root.name.startswith('e5-cohort-') or root.exists() or mirror.exists():
        raise RuntimeError('Fresh explicitly named E5 cohort root and mirror required')
    if h.daemons() or Path('/dev/shm/nixie_shm_buffer').exists():raise RuntimeError('Existing daemon or SHM name left untouched')
    h.ROOT=root;h.MIRROR=mirror;h.REPO=repo;h.NIXIE=str(repo/'target/release/nixie')
    g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ('requests','responses')) or (g.HOST_GUARD_DIR/'stop').exists():
        raise RuntimeError('Live nonce host monitor required')
    profile=load(args.profile);frozen=load(args.input_freeze);build=load(args.build_manifest);source=load(args.source_manifest)
    restore_policy=profile.get('restore_policy',dict(schema='e5-immediate-after-C-gates-calibration-v1'))
    if restore_policy!=RESTORE_POLICY and (args.phase in ('pilot','formal') or restore_policy!={'schema':'e5-immediate-after-C-gates-calibration-v1'}):
        raise RuntimeError('Pilot/formal require the exact frozen next-original-arrival restore rule')
    if restore_policy==RESTORE_POLICY and (profile.get('arrival_pattern')!=args.arrival or profile.get('scene_policy')!=SCENE_POLICY):
        raise RuntimeError('Same-arrival profile and frozen scene timing policy required')
    if build.get('status')!='PASS':raise RuntimeError('New isolated build and regression gate must PASS')
    training=profile['training'];cap=profile['managed_mib']*MIB;quotas={r:profile['quota_mib'][r]*MIB for r in ('A','B','C')}
    shm=profile['shmem_mib']*MIB;offset=profile['c_arrival_offset_ns']
    if profile.get('schema')!='e5-cohort-profile-v1' or training!={**training,'batch':128,'steps':64,'B_warmup_steps':1,'hash_chunk_mib':8,'evaluation_samples':2048}:
        raise RuntimeError('Profile schema or frozen application work differs')
    if training['width'] not in (1024,2048,4096,6144,8192) or any(type(v) is not int or v<=0 for v in [cap,shm,offset,*quotas.values()]):
        raise RuntimeError('Invalid positive profile budget, quota or fixed arrival')
    if max(quotas['A']+quotas['B'],quotas['A']+quotas['C'])>cap:raise RuntimeError('Reserved pair quotas exceed managed cap')
    if not 0<offset<44_000_000_000:raise RuntimeError('C arrival must lie inside the frozen foreground schedule')
    seeds=dict(A=19+args.repeat,B=19+args.repeat,C=119+args.repeat)
    references=profile['native_references'][str(args.repeat)]
    equivalence_binding=profile.get('native_A_equivalence')
    equivalence=load(equivalence_binding['path']) if equivalence_binding else None
    scripts=dict(worker=worker,controller=Path(__file__),role_checker=HERE/'e5_role_audit_v3.py',native_checker=HERE/'e5_native_audit_v3.py',
        formal_admission=Path(formal.__file__),restore_scheduler=Path(restore.__file__))
    helpers={path.name:path for path in h.SCRIPTS.glob('*.py')}
    helpers.update({Path(g.__file__).name:Path(g.__file__),Path(stable.__file__).name:Path(stable.__file__)})
    profile_sha=sha(args.profile)
    forward_libraries=frozen.get('forward_library_sha256',{})
    if len(forward_libraries)!=2 or not any(Path(x).name.startswith('libcublas.so.12') for x in forward_libraries) or not any(Path(x).name.startswith('libcublasLt.so.12') for x in forward_libraries):
        raise RuntimeError('Two exact canonical NVIDIA forward DSOs must be externally frozen')
    if set(forward_libraries)!=set(DIRECT_HASH_PATHS):raise RuntimeError('Exact direct-I/O library whitelist differs from external freeze')
    admission=None;claim=None
    def assert_inputs():
        if frozen.get('schema')!='e5-cohort-input-freeze-v1' or frozen.get('profile_sha256')!=profile_sha or sha(args.profile)!=profile_sha:
            raise RuntimeError('External frozen profile changed')
        if frozen.get('script_sha256')!={k:sha(v) for k,v in scripts.items()} or sha(worker)!=WORKER_SHA:
            raise RuntimeError('External application/controller/checker freeze mismatch')
        if frozen.get('helper_sha256')!={k:sha(v) for k,v in helpers.items()}:raise RuntimeError('External helper freeze mismatch')
        if admission and (sha(args.formal_manifest)!=admission['manifest_sha256'] or sha(args.formal_gates)!=admission['gates_sha256'] or
                sha(admission['audit']['raw_validation_receipt_path'])!=admission['audit']['raw_validation_receipt_sha256'] or
                (claim and sha(claim['path'])!=claim['sha256'])):
            raise RuntimeError('Immutable formal plan/gate/raw-validation/attempt claim changed')
        if equivalence_binding:
            if sha(equivalence_binding['path'])!=equivalence_binding['sha256'] or frozen.get('native_A_equivalence_sha256')!=equivalence_binding['sha256']:
                raise RuntimeError('Native A equivalence gate lacks matching external SHA binding')
        elif frozen.get('native_A_equivalence_sha256') is not None:raise RuntimeError('Unexpected unbound Native A equivalence approval')
        for path,digest in forward_libraries.items():
            if not Path(path).is_absolute() or str(Path(path).resolve(strict=True))!=path or sha(path)!=digest:raise RuntimeError('Frozen canonical NVIDIA DSO identity differs')
        if frozen.get('build_manifest_sha256')!=sha(args.build_manifest) or frozen.get('source_manifest_sha256')!=sha(args.source_manifest):
            raise RuntimeError('External build/source freeze mismatch')
        if build.get('source_manifest_sha256')!=sha(args.source_manifest) or Path(source['source_root']).resolve()!=repo:
            raise RuntimeError('New isolated build/source identity differs')
        for name in ('nixie','libnixiesidecar.so'):
            if sha(repo/'target/release'/name)!=build['binary_sha256'][name]:raise RuntimeError('Binary identity differs: '+name)
        for name,record in source['files'].items():
            if sha(repo/name)!=record['sha256']:raise RuntimeError('Frozen source changed: '+name)
        for role,ref in references.items():
            directory=Path(ref['root']);approval=native_approval_path(ref)
            if sha(approval)!=ref['audit_sha256']:raise RuntimeError('Native approval changed: '+role)
            report=load(approval);design=load(directory/'design.json')
            if report.get('status')!='PASS' or not report.get('reference_eligible') or report.get('errors') or report.get('missing') or report.get('role')!=role:
                raise RuntimeError('Native reference ineligible: '+role)
            expected_schema='e5-native-independent-audit-v3' if ref['audit_file'].endswith('-v3.json') else 'e5-native-independent-audit-v1'
            if report.get('schema')!=expected_schema:raise RuntimeError('Native approval schema/file differs: '+role)
            validate_native_identity(role,ref,design,training,seeds,args.repeat,args.arrival,equivalence,
                sha(directory/role/'numerical-profile.json'),
                (directory/'scripts-snapshot/e5_app_worker.py').read_bytes() if design['script_sha256']['worker']!=WORKER_SHA else b'',worker.read_bytes())
            for relative,digest in report['inputs_sha256'].items():
                target=(directory/relative).resolve()
                if not target.is_relative_to(directory.resolve()) or sha(target)!=digest:raise RuntimeError('Frozen Native raw input changed: '+role+'/'+relative)
    if set(references)!={'A','B','C'}:raise RuntimeError('Three explicit Native references required')
    assert_inputs();freeze_sha=sha(args.input_freeze)
    if args.preload_gate:
        gate=load(args.preload_gate)
        if frozen.get('preload_gate_sha256')!=sha(args.preload_gate):raise RuntimeError('Preload approval lacks external SHA binding')
        if gate.get('schema')!='e5-cpu-preload-gate-v1' or gate.get('status')!='PASS' or gate.get('worker_sha256')!=WORKER_SHA or gate.get('controller_sha256')!=sha(__file__) or gate.get('profile_sha256')!=profile_sha or gate.get('binary_sha256')!=build['binary_sha256'] or gate.get('source_manifest_sha256')!=sha(args.source_manifest) or gate.get('build_manifest_sha256')!=sha(args.build_manifest) or gate.get('cleanup',{}).get('status')!='PASS':
            raise RuntimeError('Matching new-core CPU-only preload gate required')
    if args.phase=='formal':
        admission=formal.prepare_formal_entry(manifest_path=args.formal_manifest,gates_path=args.formal_gates,case_id=args.formal_case_id,
            ledger_path=args.execution_ledger,profile_path=args.profile,input_freeze_path=args.input_freeze,root=root,mirror=mirror,artifact_dir=HERE,
            repeat=args.repeat,arrival=args.arrival,strategy=args.strategy,training=training,references=references,scripts=scripts,build=build,
            source_sha=sha(args.source_manifest),sha=sha)
        claim=formal.claim_formal_case(admission,sys.argv)
    root.mkdir();[(root/name).mkdir() for name in ('arrivals','operations','inventories','exits','numerical-audits','scripts-snapshot')]
    for path in list(scripts.values())+list(helpers.values()):(root/'scripts-snapshot'/path.name).write_bytes(path.read_bytes())
    for name,path in [('profile.json',args.profile),('input-freeze.json',args.input_freeze),('build-manifest.json',args.build_manifest),('source-manifest.json',args.source_manifest)]:
        (root/name).write_bytes(path.read_bytes())
    if args.preload_gate:(root/'cpu-preload-gate.json').write_bytes(args.preload_gate.read_bytes())
    if equivalence_binding:(root/'native-A-equivalence-gate.json').write_bytes(Path(equivalence_binding['path']).read_bytes())
    if admission:
        for name,path in [('formal-manifest.json',args.formal_manifest),('preformal-gates.json',args.formal_gates),
                          ('raw-validation-receipt.json',Path(admission['audit']['raw_validation_receipt_path']))]:
            (root/name).write_bytes(Path(path).read_bytes())
        save(root/'formal-admission.json',admission);save(root/'formal-attempt-claim.json',claim)
        for name,expected in [('formal-manifest.json',admission['manifest_sha256']),('preformal-gates.json',admission['gates_sha256']),
                              ('raw-validation-receipt.json',admission['audit']['raw_validation_receipt_sha256'])]:
            if sha(root/name)!=expected:raise RuntimeError('Formal metadata changed while copying raw bytes')
    session=admission['session_id'] if admission else uuid.uuid4().hex;manifest_path=root/'cohort-config.json'
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_') and k!='LD_PRELOAD'}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_EXPERIMENT_ROOT=str(root),NIXIE_HOSTMEM_BURST_MIB='0',
        NIXIE_E5_COHORT='1',NIXIE_E5_MANIFEST=str(manifest_path),NIXIE_CFG='auto_idle:false/auto_dup:false',
        NIXIE_EVENT_TRACE='1',NIXIE_CUBLAS_COVERAGE='1',NIXIE_RESIDENCY_BUDGET_MIB=str(profile['managed_mib']),
        NIXIE_RESEARCH_SCHEDULER='fifo',NIXIE_HYBRID_MAX_ACTIVE='2',NIXIE_RESEARCH_QUANTUM_MS='250')
    design=dict(schema='e5-cohort-case-v1',cohort='correctness_instrumented_v1',phase=args.phase,strategy=args.strategy,
        session_id=session,seeds=seeds,repeat=args.repeat,A=dict(requests=48,tokens_per_request=16,arrival=args.arrival,
            arrival_offsets_ns=[i*1_000_000_000 if args.arrival=='steady' else (i//4)*4_000_000_000 for i in range(48)]),training=training,
        c_arrival_offset_ns=offset,managed_mib=profile['managed_mib'],quota_mib=profile['quota_mib'],shmem_mib=profile['shmem_mib'],
        hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,sealed_scope=SCOPE,formal_cases=1 if admission else 0,
        restore_policy=restore_policy,scene_policy=profile.get('scene_policy'),
        formal_case_id=args.formal_case_id,case_id=args.formal_case_id,
        formal_manifest_sha256=admission['manifest_sha256'] if admission else None,
        formal_gates_sha256=admission['gates_sha256'] if admission else None,
        formal_raw_adapter_sha256=admission['audit']['checker_sha256'] if admission else None,
        raw_validation_receipt_sha256=admission['audit']['raw_validation_receipt_sha256'] if admission else None,
        script_sha256={k:sha(v) for k,v in scripts.items()},script_files={k:v.name for k,v in scripts.items()},
        helper_sha256={k:sha(v) for k,v in helpers.items()},forward_library_sha256=forward_libraries,
        forward_hash_io_receipts=list(DIRECT_HASH_RECEIPTS),
        profile_sha256=profile_sha,input_freeze_sha256=freeze_sha,build_manifest_sha256=sha(args.build_manifest),source_manifest_sha256=sha(args.source_manifest),
        binary_sha256=build['binary_sha256'],isolated_repo=str(repo),expected_sidecar_path=str(repo/'target/release/libnixiesidecar.so'),
        monitor_identity=identity(),host_guard_dir=str(g.HOST_GUARD_DIR),references=references,
        native_A_equivalence=dict(file='native-A-equivalence-gate.json',sha256=equivalence_binding['sha256']) if equivalence_binding else None,
        floors=dict(windows_start=4*1024**3,windows_runtime=1024**3,wsl=1536*MIB,gpu=1024**3),
        assets=dict(root=str(APPS),model_manifest_sha256=sha(APPS/'model-manifest.json'),data_manifest_sha256=sha(APPS/'data-manifest.json')),
        pressure_claim='NOT_ESTABLISHED: quotas only safety ceilings. Preserve actual credit/handle/inventory timelines for independently frozen AB, AC, AB-restore and conservative ABC calibration.',
        timing_scope='Instrumented application completion includes raw logit/state validation; C exit, independent numerical comparison and core admission are separate observed delays. No E6 performance claim.',
        startup_order=dict(version=3,gpu_case='fresh4GiB actual daemon start while manifest absent; CPUpreload with runtime floors; zero registry then immutable config/Open then GPUpermits',
            cpu_probe='Daemon and manifest absent throughout',post_daemon_windows_floor_bytes=1024**3,
            limitation='Startup order does not reduce total peak memory and may still fail runtime guards. No claim of4GiB remaining at GPU admission.'),
        linux_memory_diagnostics=dict(schema='e5-linux-memory-diagnostics-v1',diagnostic_only=True,
            every_resource_sample=True,owned_identity_checked_before_and_after=True,
            sources=['/proc/meminfo','/proc/<owned-role-or-daemon>/status'],
            unavailable_values_are_not_zero=True,guard_thresholds_unchanged=True),
        B_pause_scope='Constructed complete step1 cooperative host checkpoint, not arbitrary in-flight preemption.')
    save(root/'design.json',design)
    children={};owned_workers={};cpu={};outputs=[];cache={};owned_daemons={};daemon_config=None;sequence=0
    authorized_exit=set();exits={};threads=[];publisher=None;stop_publisher=threading.Event();publisher_errors=[]
    config_sha=None;original_start=h.start_daemon;inventory_number=0;sample_number=0;probe=False
    sample_lock=threading.Lock();launch_lock=threading.Lock();latest_sample=None;latest_publication=None;monitor_session=None;controller_failed=threading.Event();stop_restore=threading.Event()
    result=dict(schema='e5-cohort-completion-v1',status='FAIL',phase=args.phase,strategy=args.strategy,formal_cases=1 if admission else 0,
        resource_status='FAIL',workload_status='NOT_COMPLETED',protocol_status='PENDING_INDEPENDENT_AUDIT',cleanup=dict(status='NOT_STARTED'))
    startup_order=dict(schema='e5-startup-order-v3',phase=args.phase,policy=design['startup_order'],events=[],daemon_start=None)
    def startup_event(stage,sample_row=None,**extra):
        row=dict(stage=stage,monotonic_ns=time.monotonic_ns(),manifest_exists=manifest_path.exists(),
            manifest_sha256=sha(manifest_path) if manifest_path.exists() else None,
            daemon_identities={str(pid):value for pid,value in owned_daemons.items()},**extra)
        if sample_row is not None:
            row['sample']=dict(number=sample_row['number'],phase=sample_row['phase'],start_ns=sample_row['start_ns'],end_ns=sample_row['end_ns'],
                windows_minimum_bytes=sample_row['windows']['minimum_bytes'],windows_available_bytes=sample_row['windows']['available_bytes'])
            row['registry_observed']=sample_row.get('inventory',[])
            if stage in ('daemon_unopened','all_cpu_ready_unopened'):
                raw=(root/'inventory-latest.log').read_bytes()
                if json.loads(raw)!=sample_row['inventory']:raise RuntimeError('Startup raw registry observation and sample differ')
                name='startup-'+stage+'-registry.log';(root/name).write_bytes(raw)
                row.update(registry_raw_file=name,registry_raw_sha256=sha(root/name))
        startup_order['events'].append(row);save(root/'startup-order-v3.json',startup_order)
        return row
    def marker(name,**values):
        path=root/name
        if path.exists():raise RuntimeError('Single-use marker already exists: '+name)
        row=dict(session_id=session,monotonic_ns=time.monotonic_ns(),**values);save(path,row);return row
    def discover():
        found=set(h.daemons())
        for pid in found:
            proc=Path('/proc')/str(pid)
            if pid in owned_daemons:
                if process_identity(pid)!=owned_daemons[pid]:raise RuntimeError('Owned daemon PID reused')
            else:
                try:
                    if (proc/'fd/1').resolve().is_relative_to(root/'daemons') and (proc/'exe').resolve()==Path(h.NIXIE).resolve():owned_daemons[pid]=process_identity(pid)
                except OSError:pass
        if found-set(owned_daemons):raise RuntimeError('Unknown daemon appeared; left untouched')
        return found
    def safe_start(*values,**options):
        if h.daemons():raise RuntimeError('Existing daemon appeared before startup; left untouched')
        try:return original_start(*values,**options)
        finally:discover()
    h.start_daemon=safe_start
    def live_children():
        for role,child in children.items():
            code=child.poll()
            if code is not None:
                if role not in authorized_exit or code!=0:raise RuntimeError(role+' exited outside successful authorized barrier')
            elif role not in authorized_exit and process_identity(child.pid)!=owned_workers[role]:
                raise RuntimeError(role+' live identity changed')
    def sample(phase,floor=1024**3,inventory=True):
        nonlocal sample_number,latest_sample,latest_publication,monitor_session
        sample_number+=1;row=dict(number=sample_number,phase=phase,start_ns=time.monotonic_ns())
        try:
            row['windows']=g.host_observation(floor,root/'host-memory-checks.jsonl');row['resources']=h.resources()
            if row['resources']['mem_available_bytes']<1536*MIB or row['resources']['gpu_free_bytes']<1024**3:raise RuntimeError('Resource floor')
            if row['resources']['monitor']['gpu_uuid']!=GPU_UUID:raise RuntimeError('Wrong GPU identity')
            current_monitor_session=row['resources']['monitor']['session']
            if monitor_session is None:monitor_session=current_monitor_session
            elif current_monitor_session!=monitor_session:raise RuntimeError('Persistent resource monitor session changed')
            live_children();live=discover()
            row['ownership_scope']='strict_live_and_registry' if inventory else 'certified_role_exit_resource_only'
            row['authorized_exit_roles']=sorted(authorized_exit)
            if live and daemon_config and inventory:
                rc,text=h.command(root,'inventory-latest',[h.NIXIE,'status','process','--json'],timeout=2)
                clients=json.loads(text);ownership=[stable.client_ownership(x['pid'],children,root,cache) for x in clients]
                if any(x['status']=='unowned' for x in ownership):raise RuntimeError('Unknown or reused client in registry')
                resident=sum(a['on_gpu_size'] for x in clients for a in x['allocations'])
                if resident>cap:raise RuntimeError('Actual managed residency exceeds cap')
                row.update(inventory=clients,client_ownership=ownership,resident_managed_bytes=resident,
                    per_role_managed={r:sum(a['on_gpu_size'] for x in clients if x['pid']==owned_workers[r]['pid'] for a in x['allocations']) for r in children})
            row['status']='PASS'
        except BaseException as exc:controller_failed.set();row.update(status='FAIL',error=repr(exc));raise
        finally:
            row['linux_memory_diagnostics']=proc_memory_diagnostics(owned_workers,owned_daemons)
            row['end_ns']=time.monotonic_ns()
            with (root/'resource-samples.jsonl').open('a') as log:log.write(json.dumps(row)+'\n')
        with sample_lock:
            if not controller_failed.is_set():
                detached=json.loads(json.dumps(row));encoded=json.dumps(detached,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
                publication=dict(sample_number=row['number'],sample_canonical_sha256=hashlib.sha256(encoded).hexdigest(),published_ns=time.monotonic_ns())
                with (root/'sample-publications.jsonl').open('a') as log:log.write(json.dumps(publication)+'\n')
                latest_sample=detached;latest_publication=publication
        return row
    def wait_for(predicate,phase,seconds=90,inventory=True):
        deadline=time.monotonic()+seconds
        while not predicate():
            sample(phase,inventory=inventory)
            if publisher_errors:raise RuntimeError('Independent arrival publisher failed: '+repr(publisher_errors))
            if time.monotonic()>deadline:raise TimeoutError(phase)
            time.sleep(.025)
        live_children()
    def background(function,phase,seconds=35,inventory=True):
        done=threading.Event();out={}
        def work():
            try:out['value']=function()
            except BaseException:out['error']=traceback.format_exc()
            finally:done.set()
        thread=threading.Thread(target=work,daemon=True);threads.append(thread);thread.start()
        wait_for(done.is_set,phase,seconds,inventory=inventory);thread.join()
        if 'error' in out:raise RuntimeError(out['error'])
        return out['value']
    def raw_command(folder,argv,timeout=30,launch_guard=None):
        folder.mkdir();permit=launch_guard() if launch_guard else None
        begin=time.monotonic_ns()
        try:
            if permit is not None:
                with launch_lock:
                    begin=time.monotonic_ns()
                    if controller_failed.is_set() or stop_restore.is_set() or begin>permit['valid_through_monotonic_ns']:
                        raise RuntimeError('Restore dispatch lost current guard authority before actual CLI launch')
                    permit['actual_command_start_ns']=begin
                    command=subprocess.Popen(argv,cwd=repo,env=h.ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                    permit.update(spawn_pid=command.pid,spawn_returned_ns=time.monotonic_ns())
                try:stdout,stderr=command.communicate(timeout=timeout);code=command.returncode
                except subprocess.TimeoutExpired:
                    command.kill();stdout,stderr=command.communicate();code=124;stderr+=b'\nCOMMAND_TIMEOUT\n'
            else:
                command=subprocess.run(argv,cwd=repo,env=h.ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
                code=command.returncode;stdout=command.stdout;stderr=command.stderr
        except subprocess.TimeoutExpired as exc:code=124;stdout=exc.stdout or b'';stderr=(exc.stderr or b'')+b'\nCOMMAND_TIMEOUT\n'
        end=time.monotonic_ns();(folder/'stdout.log').write_bytes(stdout);(folder/'stderr.log').write_bytes(stderr)
        save(folder/'command.json',dict(argv=argv,start_ns=begin,end_ns=end,exit_code=code,stdout_file='stdout.log',stderr_file='stderr.log'))
        if code:raise RuntimeError('Core command failed '+str(folder)+' exit '+str(code))
        value=json.loads(stdout.decode());save(folder/'response.json',value)
        if value.get('status')!='PASS' or value.get('session_id')!=session:raise RuntimeError('Core response status/session mismatch')
        return value
    def detailed_inventory(label):
        nonlocal inventory_number
        inventory_number+=1;folder=root/'inventories'/f'{inventory_number:03d}-{label}'
        value=background(lambda:raw_command(folder,[h.NIXIE,'experiment-cohort-inventory','--session-id',session],10),'core_inventory_'+label,15)
        registered=value['registered_pids']
        if set(registered)-{x['pid'] for x in owned_workers.values()}:raise RuntimeError('Unknown detailed registry client')
        for observation in value['observations']:
            role=observation['role']
            if role not in owned_workers or observation['pid']!=owned_workers[role]['pid'] or observation['starttime_ticks']!=owned_workers[role]['starttime_ticks']:
                raise RuntimeError('Detailed role generation differs')
            if observation.get('managed_inventory_complete') is not True or observation.get('device')!=0 or observation.get('session_id')!=session or observation.get('sealed_scope')!=SCOPE:
                raise RuntimeError('Incomplete or wrong-scope managed inventory')
            credit=observation['credit'];all_handles=observation['on_gpu_handles']+observation['off_gpu_handles']
            keys=[(x['idx'],x['generation']) for x in all_handles]
            if len(set(keys))!=len(keys) or credit['cap_bytes']!=quotas[role] or credit['pending_bytes']+credit['logical_committed_bytes']>quotas[role] or sum(x['bytes'] for x in all_handles)!=credit['logical_committed_bytes']:
                raise RuntimeError('Actual managed handles and credit disagree')
        if sorted(x['pid'] for x in value['observations'])!=sorted(registered):raise RuntimeError('Detailed registry/observation denominator differs')
        return value
    def prepare_restore_record():
        if (root/'restore-schedule.json').exists():raise RuntimeError('Restore selection may occur only once')
        paths=list((root/'operations').glob('*-c_released/command.json'))
        if len(paths)!=1:raise RuntimeError('Unique completed c_released operation required')
        command_path=paths[0];response_path=command_path.parent/'response.json'
        files=dict(C_exit=root/'exits/C.json',C_registry_drain=root/'exits/C-registry-drain.json',
            C_numerical=root/'numerical-audits/C.json',C_numerical_timing=root/'numerical-audits/C.timing.json',
            c_released_command=command_path,c_released_response=response_path)
        rows={k:load(v) for k,v in files.items()}
        if rows['C_exit']['exit_code']!=0 or rows['C_registry_drain']['status']!='PASS' or rows['C_numerical']['status']!='PASS' or rows['C_numerical'].get('scope')!='NUMERICAL_ROLE_ONLY' or rows['c_released_command']['exit_code']!=0 or rows['c_released_response']['status']!='PASS' or rows['c_released_response']['action']!='c_released':
            raise RuntimeError('Restore eligibility requires all real C completion gates')
        milestones=dict(C_exit_reaped_ns=rows['C_exit']['child_reaped_observed_ns'],C_drain_completed_ns=rows['C_registry_drain']['polls'][-1]['monotonic_ns'],
            C_numerical_end_ns=rows['C_numerical_timing']['end_ns'],c_released_command_end_ns=rows['c_released_command']['end_ns'],
            c_released_core_terminal_ns=rows['c_released_response']['completed_monotonic_ns'])
        bindings={k:dict(file=str(v.relative_to(root)),sha256=sha(v)) for k,v in files.items()}
        epoch_row=load(root/'measure-go.json');offsets=design['A']['arrival_offsets_ns']
        eligible_observed=time.monotonic_ns()
        if any(type(t) is not int or t>eligible_observed for t in milestones.values()):raise RuntimeError('Restore eligibility timestamps are invalid or future')
        selection_ns=time.monotonic_ns();selected=restore.select_restore_arrival(epoch_row['epoch_ns'],offsets,eligible_observed,selection_ns)
        record=dict(schema='e5-restore-schedule-v1',status='WAITING_FOR_SELECTED_ORIGINAL_MARKER',policy=restore_policy,
            session_id=session,selection_count=1,dispatch_count=0,eligibility_evidence=bindings,eligibility_milestones=milestones,
            eligible_milestone_max_ns=max(milestones.values()),eligible_observed_ns=eligible_observed,
            schedule=dict(epoch_ns=epoch_row['epoch_ns'],arrival=args.arrival,offsets_ns=offsets,offsets_canonical_sha256=canonical_sha(offsets),
                measure_go_sha256=sha(root/'measure-go.json')),
            selection=selected,forced_scene_not_covered=selected['forced_scene_not_covered'],marker=None,marker_observed_ns=None,
            dispatch_ns=None,dispatch_sample=None,query_owner='Only controller main thread calls resource sampler; dispatch thread only validates its latest immutable completed PASS row.',
            timing_scope='Additional B hold is retained. No A/C arrival modification, request-state-based selection, second selection, or retry.')
        save(root/'restore-schedule.json',record);return record
    def operation(action,checkpoint=None,arrival=None,exit_receipt=None,restore_bytes=0):
        nonlocal sequence
        if config_sha is None or sha(manifest_path)!=config_sha:raise RuntimeError('Immutable cohort config changed')
        preflight=sample('before_'+action)
        if restore_bytes and preflight['resources']['gpu_free_bytes']<=restore_bytes+1024**3:raise RuntimeError('Restore needs strictly more than complete B payload plus 1GiB physical free')
        sequence+=1;request=dict(session_id=session,operation_id=session+'-'+str(sequence),sequence=sequence,action=action,
            checkpoint=checkpoint,external_arrival_ns=arrival,exit_receipt=exit_receipt)
        request_path=root/'operations'/f'{sequence:03d}-{action}.request.json';save(request_path,request)
        folder=root/'operations'/f'{sequence:03d}-{action}'
        schedule=prepare_restore_record() if action=='restore_b' and restore_policy==RESTORE_POLICY else None
        dispatch_state={}
        def dispatch():
            if schedule is None:return raw_command(folder,[h.NIXIE,'experiment-cohort','--request',str(request_path)])
            chosen=schedule['selection'];request_id=chosen['request_id']
            if request_id is not None:
                marker_path=root/'arrivals'/f'{request_id:04d}.json'
                deadline=chosen['scheduled_ns']+5_000_000_000
                while not marker_path.exists():
                    if controller_failed.is_set() or stop_restore.is_set() or publisher_errors:raise RuntimeError('Restore marker wait cancelled by controller/publisher failure')
                    if time.monotonic_ns()>deadline:raise TimeoutError('Selected original arrival marker missing; no reselection')
                    stop_restore.wait(.001)
                observed=time.monotonic_ns();value=load(marker_path)
                if value.get('session_id')!=session or value.get('request_id')!=request_id or value.get('scheduled_ns')!=chosen['scheduled_ns'] or not chosen['scheduled_ns']<=value.get('emitted_ns',-1)<=observed:
                    raise RuntimeError('Selected original marker identity/timestamp differs')
                schedule.update(marker=dict(file=str(marker_path.relative_to(root)),sha256=sha(marker_path),value=value),marker_observed_ns=observed)
            def launch_guard():
                if controller_failed.is_set() or stop_restore.is_set() or publisher_errors:raise RuntimeError('Restore dispatch cancelled by an earlier failure')
                live_children()
                with sample_lock:
                    snapshot=latest_sample;publication=latest_publication;snapshot_observed_ns=time.monotonic_ns()
                if snapshot is None or snapshot.get('ownership_scope')!='strict_live_and_registry':raise RuntimeError('No complete strict ownership/resource sample at restore dispatch')
                checked=time.monotonic_ns()
                gate=restore.validate_restore_dispatch_sample(snapshot,checked,restore_bytes,monitor_session,GPU_UUID)
                if gate['status']!='PASS':raise RuntimeError('Latest immutable restore sample failed: '+repr(gate['errors']))
                if publication is None or publication['sample_number']!=snapshot['number'] or publication['sample_canonical_sha256']!=gate['sample_canonical_sha256'] or publication['published_ns']>snapshot_observed_ns:
                    raise RuntimeError('Atomic latest-sample publication identity differs')
                if controller_failed.is_set() or stop_restore.is_set():raise RuntimeError('Resource failure superseded the restore sample')
                dispatch_state.update(gate,validated_ns=checked,sample=snapshot,snapshot_observed_ns=snapshot_observed_ns,sample_publication=publication)
                return dispatch_state
            return raw_command(folder,[h.NIXIE,'experiment-cohort','--request',str(request_path)],launch_guard=launch_guard)
        try:
            response=background(dispatch,'core_'+action,40 if schedule else 35)
            save(folder/'preflight.json',dispatch_state['sample'] if schedule else preflight)
            if schedule:save(folder/'initial-preflight.json',preflight)
        finally:
            if schedule:
                started=dispatch_state.get('actual_command_start_ns')
                schedule.update(status='DISPATCHED_ONCE_AWAITING_INDEPENDENT_SCENE_AUDIT' if started else 'FAILED_BEFORE_DISPATCH',
                    dispatch_count=1 if started else 0,dispatch_ns=started,
                    dispatch_sample={k:v for k,v in dispatch_state.items() if k!='sample'},
                    operation_request_file=str(request_path.relative_to(root)),operation_request_sha256=sha(request_path),
                    operation_command_file=str((folder/'command.json').relative_to(root)))
                if started:
                    schedule['additional_hold_spans_ns']=dict(eligible_to_selection=schedule['selection']['selection_ns']-schedule['eligible_observed_ns'],
                        selection_to_scheduled=chosen_ns-schedule['selection']['selection_ns'] if (chosen_ns:=schedule['selection']['scheduled_ns']) is not None else 0,
                        scheduled_to_marker_emitted=schedule['marker']['value']['emitted_ns']-chosen_ns if schedule['marker'] else None,
                        marker_emitted_to_observed=schedule['marker_observed_ns']-schedule['marker']['value']['emitted_ns'] if schedule['marker'] else None,
                        marker_observed_to_dispatch=started-schedule['marker_observed_ns'] if schedule['marker'] else None,
                        eligible_to_dispatch=started-schedule['eligible_observed_ns'])
                save(root/'restore-schedule.json',schedule)
        for key in ('session_id','operation_id','sequence','action'):
            if response.get(key)!=request[key]:raise RuntimeError('Core operation identity mismatch: '+key)
        if response.get('strategy')!=args.strategy:raise RuntimeError('Core strategy response mismatch')
        expected_state=dict(open='loading_ab',seal_b='ab_sealed',arrival='waiting_for_b_exit' if args.strategy=='wait' else 'b_held',
            admit_c='ac_running',c_released='c_released',restore_b='ab_resumed',finish='finished')[action]
        expected_held=args.strategy!='wait' and action in ('arrival','admit_c','c_released')
        if response.get('state')!=expected_state or response.get('b_held')!=expected_held:raise RuntimeError('Core transition or B quarantine response differs')
        if checkpoint and response.get('expected_handles')!=checkpoint['expected_handles']:raise RuntimeError('Seal acknowledgment changed complete B handles')
        return response
    def check_cpu(role):
        row=load(root/role/'cpu-ready.json');ident=owned_workers[role]
        if any(row.get(k)!=v for k,v in dict(role=role,pid=ident['pid'],starttime_ticks=ident['starttime_ticks'],session_id=session,seed=seeds[role]).items()) or row.get('cuda_initialized') is not False or row.get('application_cuda_api_calls')!=0:
            raise RuntimeError('CPU readiness identity or CUDA state differs: '+role)
        if (root/role/'first-cuda.json').exists():raise RuntimeError('CUDA ran before GPU permission')
        numerical_profile=load(root/role/'numerical-profile.json')
        if numerical_profile!=load(Path(references[role]['root'])/role/'numerical-profile.json') or row['numerical_profile_sha256']!=sha(root/role/'numerical-profile.json'):
            raise RuntimeError('CPU numerical profile differs from frozen same-role Native')
        maps=(Path('/proc')/str(ident['pid'])/'maps').read_text();(root/role/'cpu-preload.maps.txt').write_text(maps)
        library=(repo/'target/release/libnixiesidecar.so').resolve()
        paths=[line.split(maxsplit=5)[5] for line in maps.splitlines() if len(line.split(maxsplit=5))==6 and 'libnixiesidecar.so' in line]
        if not paths or any(path!=str(library) for path in paths) or sha(library)!=build['binary_sha256']['libnixiesidecar.so']:
            raise RuntimeError('CPU preload mapped wrong sidecar')
        cpu[role]=row;cache[ident['pid']]=dict(pid=ident['pid'],role=role,child_pid=ident['pid'],starttime_ticks=ident['starttime_ticks'],pgid=ident['pgid'])
        save(root/role/'preload-sidecar-identity.json',dict(path=str(library),sha256=sha(library),maps_sha256=sha(root/role/'cpu-preload.maps.txt')))
    def check_gpu_identity(role):
        row=load(root/role/'cuda-identity.json');expected=str((repo/'target/release/libnixiesidecar.so').resolve())
        ready=load(root/role/'ready.json');ident=owned_workers[role]
        for value in (row,ready):
            if any(value.get(k)!=v for k,v in dict(role=role,pid=ident['pid'],starttime_ticks=ident['starttime_ticks'],session_id=session,seed=seeds[role]).items()):
                raise RuntimeError('GPU-ready role identity differs')
        if role=='B' and (ready.get('completed_steps')!=1 or ready.get('optimizer_materialized') is not True or ready.get('checkpoint_sha256')!=sha(root/'B/pre-epoch.checkpoint.json')):
            raise RuntimeError('B must be held at its bound complete step1 checkpoint')
        if role=='C' and (ready.get('completed_steps')!=0 or ready.get('optimizer_materialized') is not False):raise RuntimeError('C model readiness must not claim complete Adam state')
        binding_gate=required_symbol_bindings(row['bindings'],expected,build['binary_sha256']['libnixiesidecar.so'])
        save(root/role/'required-bindings-v2.json',dict(status='PASS',role=role,monotonic_ns=time.monotonic_ns(),**binding_gate))
        if row.get('cohort_config_sha256')!=config_sha or row.get('current_stream')!=row.get('default_stream'):raise RuntimeError('CUDA config/application stream mismatch')
    def compute_proof(role,stage,allow_inflight=False):
        def check():
            started=time.monotonic_ns();raw=(root/(role+'.log')).read_bytes();events,prefix=complete_trace_prefix(raw)
            relative=role+'/compute-prefix-'+stage+'.log';(root/relative).write_bytes(raw[:prefix['prefix_bytes']])
            report=dict(status='FAIL',role=role,stage=stage,check_start_ns=started,log_prefix_file=relative,**prefix)
            try:
                report.update(covered_compute_prefix(events,role,owned_workers[role],session,forward_libraries,allow_inflight=allow_inflight))
                return report
            except BaseException as exc:report['error']=repr(exc);raise
            finally:
                report['check_end_ns']=time.monotonic_ns();save(root/role/('compute-proof-'+stage+'-v2.json'),report)
        return background(check,'compute_proof_'+role+'_'+stage,45)
    def finish_ready(role):
        wait_for(lambda:(root/role/'finish-ready.json').exists(),'finish_ready_'+role,180)
        row=load(root/role/'finish-ready.json');ident=owned_workers[role]
        if children[role].poll() is not None or process_identity(ident['pid'])!=ident or any(row.get(k)!=v for k,v in dict(role=role,pid=ident['pid'],starttime_ticks=ident['starttime_ticks'],session_id=session,seed=seeds[role],status='PASS').items()):
            raise RuntimeError('Finish barrier role/identity differs')
        value=load(root/role/'computation-result.json')
        if row['result']!=value or value['status']!='PASS':raise RuntimeError('Finish computation binding differs')
        if role=='A' and (value['completed_requests']!=48 or value['tokens_per_request']!=16):raise RuntimeError('A work count differs')
        if role!='A' and (value['steps']!=64 or value['effective_samples']!=8192):raise RuntimeError('Training total work differs')
        sample('certified_finish_'+role);return row
    def release(role):
        finish_ready(role);marker(role+'.exit-allow.json',role=role,allow=True);authorized_exit.add(role)
        wait_for(lambda:children[role].poll() is not None,'authorized_exit_'+role,30,inventory=False)
        observed=time.monotonic_ns();code=children[role].wait();reaped=time.monotonic_ns()
        if code:raise RuntimeError(role+' nonzero real exit')
        if (Path('/proc')/str(owned_workers[role]['pid'])).exists():raise RuntimeError('Exited PID remains or was reused')
        receipt=dict(session_id=session,role=role,identity={k:owned_workers[role][k] for k in ('pid','starttime_ticks')},
            wrapper_identity=owned_workers[role],exit_code=code,child_exit_observed_ns=observed,child_reaped_observed_ns=reaped,
            worker_result_sha256=sha(root/role/'result.json'),scope='Host observation after actual poll/wait; not exact kernel exit timestamp')
        save(root/'exits'/f'{role}.json',receipt);exits[role]=receipt
        def drain_role():
            begin=time.monotonic();deadline=begin+3;report=dict(role=role,status='FAIL',polls=[],timeout_seconds=3)
            try:
                while True:
                    remaining=deadline-time.monotonic()
                    if remaining<=0:raise TimeoutError(role+' registry did not drain within3s')
                    rc,text=h.command(root,'drain-'+role+'-'+str(len(report['polls'])),[h.NIXIE,'status','process','--json'],timeout=min(1,remaining),required=False)
                    row=dict(monotonic_ns=time.monotonic_ns(),exit_code=rc,output=text);report['polls'].append(row)
                    if rc:raise RuntimeError('Cannot certify role registry drain')
                    clients=json.loads(text);row['inventory']=clients
                    ownership=[stable.client_ownership(x['pid'],children,root,cache) for x in clients];row['ownership']=ownership
                    if any(x['status']=='unowned' for x in ownership):raise RuntimeError('Unknown registry client during owned exit drain')
                    if time.monotonic()>=deadline:raise TimeoutError('Role drain query exceeded3s budget')
                    if all(x['pid']!=owned_workers[role]['pid'] for x in clients):report['status']='PASS';return report
                    time.sleep(min(.025,max(0,deadline-time.monotonic())))
            finally:
                report['elapsed_seconds']=time.monotonic()-begin;save(root/'exits'/f'{role}-registry-drain.json',report)
        background(drain_role,'drain_'+role,8,inventory=False)
        return dict(role=role,pid=owned_workers[role]['pid'],starttime_ticks=owned_workers[role]['starttime_ticks'],wrapper_exit_code=0,worker_result_sha256=receipt['worker_result_sha256'])
    def numerical(role):
        started=time.monotonic_ns();ref=references[role]
        value=background(lambda:audit_role_numerics(root,role,Path(ref['root']),expected_reference_audit_sha256=ref['audit_sha256']),'independent_numerical_'+role,90)
        ended=time.monotonic_ns();save(root/'numerical-audits'/f'{role}.json',value)
        save(root/'numerical-audits'/f'{role}.timing.json',dict(role=role,start_ns=started,end_ns=ended,scope='Controller-side validation delay retained in lifecycle'))
        if value.get('status')!='PASS' or value.get('scope')!='NUMERICAL_ROLE_ONLY':raise RuntimeError(role+' failed exact Native numerical comparison')
        return value
    try:
        with installed(root/'monitor'):
            sample('fresh_start',4*1024**3)
            gpu_begin=time.monotonic_ns()
            gpu_identity=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=h.ENV,timeout=3)
            gpu_end=time.monotonic_ns();gpu_text=gpu_identity.stdout.decode()
            save(root/'gpu-driver-identity.json',dict(start_ns=gpu_begin,end_ns=gpu_end,exit_code=gpu_identity.returncode,
                stdout=gpu_text,stderr=gpu_identity.stderr.decode(),expected_uuid=GPU_UUID,expected_driver=profile['driver_version']))
            if gpu_identity.returncode or gpu_end-gpu_begin>3_000_000_000 or [x.strip() for x in gpu_text.strip().split(',')]!=[GPU_UUID,profile['driver_version']]:
                raise RuntimeError('Frozen GPU/driver identity differs or query stale')
            if args.phase!='cpu_preload':
                if manifest_path.exists():raise RuntimeError('Manifest must remain unpublished during closed daemon startup')
                pre_start=sample('before_daemon',4*1024**3);startup_event('before_daemon',pre_start)
                def start_closed_daemon():
                    stamp=dict(begin_ns=time.monotonic_ns(),end_ns=None,status='FAIL',manifest_absent_at_begin=not manifest_path.exists())
                    try:
                        value=start_bounded(profile['managed_mib'],2,250,str(profile['shmem_mib'])+'m')
                        stamp.update(status='PASS',daemon_pid=value['daemon_pid']);return value
                    finally:
                        stamp['end_ns']=time.monotonic_ns();stamp['daemon_identities']={str(pid):value for pid,value in owned_daemons.items()}
                        startup_order['daemon_start']=stamp;save(root/'daemon-start-call-v3.json',stamp)
                daemon_config=background(start_closed_daemon,'daemon_start',35)
                post_start=sample('daemon_unopened')
                if manifest_path.exists() or post_start.get('inventory')!=[]:raise RuntimeError('Closed daemon startup must leave manifest absent and actual registry empty')
                startup_event('daemon_unopened',post_start,state_expected_from_frozen_source='Unopened',state_observed_via_cohort_rpc=False)
            for role in ('A','B','C'):
                env=environment('nixie');env.update(LD_PRELOAD=str(repo/'target/release/libnixiesidecar.so'),NIXIE_E5_ROLE=role)
                argv=[PY,'-B','-u',str(worker),'--root',str(root),'--assets',str(APPS),'--role',role,'--backend','nixie','--max-seconds','300']
                output=(root/(role+'.log')).open('x');outputs.append(output)
                child=subprocess.Popen(argv,cwd=repo,env=env,stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
                children[role]=child;owned_workers[role]=process_identity(child.pid)
                with (root/'launch-commands.jsonl').open('a') as log:log.write(json.dumps(dict(role=role,argv=argv,identity=owned_workers[role],
                    environment={k:v for k,v in env.items() if k.startswith('NIXIE_') or k in ('LD_PRELOAD','LD_LIBRARY_PATH','CUBLAS_WORKSPACE_CONFIG','OMP_NUM_THREADS','OPENBLAS_NUM_THREADS')}))+'\n')
                wait_for(lambda:(root/role/'cpu-ready.json').exists(),'cpu_preload_'+role,90);check_cpu(role)
            save(root/'cpu-ready-identities.json',cpu)
            if manifest_path.exists() or (args.phase=='cpu_preload' and h.daemons()):raise RuntimeError('CPU preload unexpectedly published config or probe daemon')
            all_ready=sample('all_cpu_ready')
            if args.phase=='cpu_preload':
                startup_event('cpu_probe_all_ready',all_ready);validate_startup_order(startup_order,cpu)
                begin=time.monotonic_ns();gpu=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits'],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=3,env=h.ENV);end=time.monotonic_ns()
                text=gpu.stdout.decode();lines=[x.strip() for x in text.splitlines() if x.strip()]
                (root/'cpu-preload-gpu-processes.stdout.log').write_bytes(gpu.stdout);(root/'cpu-preload-gpu-processes.stderr.log').write_bytes(gpu.stderr)
                if gpu.returncode or end-begin>3_000_000_000 or any(not x.isdigit() for x in lines):raise RuntimeError('Cannot certify fresh GPU process inventory')
                pids=[int(x) for x in lines]
                gpu_receipt=dict(start_ns=begin,end_ns=end,exit_code=gpu.returncode,compute_pids=pids,owned_pids=[x['pid'] for x in owned_workers.values()],
                    pid_namespace_positive_control_bound=False,scope='Fresh reported compute-PID list only. WSL PID namespace/visibility needs a separate known-live positive control; absence alone is not universal proof of no GPU context.')
                save(root/'cpu-preload-gpu-processes.json',gpu_receipt)
                if set(pids)&set(gpu_receipt['owned_pids']):raise RuntimeError('CPU-preloaded role appears in GPU process inventory')
                for role in children:
                    text=(root/(role+'.log')).read_text(errors='replace')
                    if any(token in text for token in ('allocation_map','e5_credit','e5_sidecar','e5_initialization','hybrid_api_')):raise RuntimeError('GPU/backend activity during CPU-only preload')
                assert_inputs()
                if sha(args.input_freeze)!=freeze_sha:raise RuntimeError('External input-freeze changed during CPU preload')
                probe=True;result.update(status='PASS_CPU_PRELOAD_PROBE',resource_status='PASS',workload_status='NOT_STARTED_EXPECTED',
                    preload_evidence=dict(cpu_ready_all=True,manifest_absent=True,daemon_absent=True,owned_pid_numbers_absent_from_reported_compute_list=True,
                        sidecar_mapping_exact=True,sidecar_initialization_events_absent=True,claim_scope='Exact frozen worker CPU path and covered sidecar initialization only; no hidden-library or universal driver-path claim.'))
            else:
                if all_ready.get('inventory')!=[]:raise RuntimeError('CPU-preloaded role registered before Open')
                for role in children:
                    text=(root/(role+'.log')).read_text(errors='replace')
                    if (root/role/'first-cuda.json').exists() or any(token in text for token in ('allocation_map','e5_credit','e5_sidecar','e5_initialization','hybrid_api_')):
                        raise RuntimeError('CPU-only role initialized backend before immutable config/Open')
                startup_event('all_cpu_ready_unopened',all_ready,state_expected_from_frozen_source='Unopened',state_observed_via_cohort_rpc=False)
                config=dict(schema=1,session_id=session,strategy=args.strategy,device=0,sealed_scope=SCOPE,managed_budget_bytes=cap,
                    profile_sha256=profile_sha,roles={r:dict(pid=owned_workers[r]['pid'],starttime_ticks=owned_workers[r]['starttime_ticks'],quota_bytes=quotas[r]) for r in children})
                save(manifest_path,config);config_sha=sha(manifest_path);os.chmod(manifest_path,0o444)
                startup_event('manifest_published')
                before_open=sample('before_open')
                if before_open.get('inventory'):raise RuntimeError('Client registered before cohort open/GPU admission')
                open_response=operation('open');opened=detailed_inventory('opened_zero_gpu')
                if opened['registered_pids'] or opened['observations']:raise RuntimeError('GPU client appeared before application CUDA permission')
                startup_event('open_complete_zero_registry',registry_observed=opened['registered_pids'],
                    open_completed_monotonic_ns=open_response['completed_monotonic_ns'],inventory_completed_monotonic_ns=opened['completed_monotonic_ns'])
                validate_startup_order(startup_order,cpu)
                for role in ('A','B'):
                    marker(role+'.gpu-allow.json',role=role,allow=True)
                    wait_for(lambda:(root/role/'ready.json').exists(),'gpu_ready_'+role,90);check_gpu_identity(role);compute_proof(role,'warm-ready')
                full=detailed_inventory('AB_complete_before_seal')
                b=next(x for x in full['observations'] if x['role']=='B');handles=b['on_gpu_handles']
                if b['off_gpu_handles'] or b['credit']['pending_bytes'] or not handles:raise RuntimeError('B must have full stable on-GPU inventory')
                payload=sum(x['bytes'] for x in handles)
                if payload!=b['credit']['logical_committed_bytes'] or payload+256*MIB>=shm:raise RuntimeError('Whole B inventory violates strict SHM staging headroom; no in-place resize')
                storages=load(root/'B/warm-ready.storages.json');coverage=[]
                for tensor in storages['storages']:
                    matches=[a for a in b['credit']['allocations'] if a['pointer']<=tensor['pointer'] and tensor['pointer']+tensor['bytes']<=a['pointer']+a['bytes']]
                    if len(matches)!=1:raise RuntimeError('Complete B GPU tensor storage is not covered by one managed credit allocation: '+tensor['name'])
                    coverage.append(dict(name=tensor['name'],pointer=tensor['pointer'],bytes=tensor['bytes'],credit_allocation=matches[0]))
                if not coverage:raise RuntimeError('No complete GPU training-state storage inventory')
                save(root/'B-sealed-inventory.json',dict(handles=handles,payload_bytes=payload,credit=b['credit'],tensor_storage_coverage=coverage,
                    strict_required_pool_greater_than=payload+256*MIB,scope='Whole live managed handle set includes allocator cache; separate tensor containment verifies complete GPU model/gradient/Adam storage coverage. CPU scalar/RNG state stays in checkpoint manifests.'))
                operation('seal_b',checkpoint=dict(step=1,state_manifest_sha256=sha(root/'B/pre-epoch.checkpoint.json'),expected_handles=handles))
                epoch=time.monotonic_ns()+1_000_000_000;marker('measure-go.json',epoch_ns=epoch)
                publication=[(epoch+(i*1_000_000_000 if args.arrival=='steady' else (i//4)*4_000_000_000),'A',i) for i in range(48)]
                publication.append((epoch+offset,'C',None))
                def publish():
                    try:
                        for scheduled,role,index in sorted(publication,key=lambda x:(x[0],x[1])):
                            while time.monotonic_ns()<scheduled:
                                if stop_publisher.wait(min(.001,max(0,(scheduled-time.monotonic_ns())/1e9))):return
                            if stop_publisher.is_set():return
                            if role=='A':marker(f'arrivals/{index:04d}.json',request_id=index,prompt_id=index%4,scheduled_ns=scheduled,emitted_ns=time.monotonic_ns())
                            else:marker('C-arrival.json',scheduled_ns=scheduled,emitted_ns=time.monotonic_ns())
                    except BaseException:publisher_errors.append(traceback.format_exc())
                publisher=threading.Thread(target=publish,daemon=True);publisher.start()
                wait_for(lambda:(root/'C-arrival.json').exists(),'AB_before_fixed_C_arrival',60)
                arrival=load(root/'C-arrival.json');operation('arrival',arrival=arrival['emitted_ns'])
                if args.strategy=='wait':
                    marker('B.work-allow.json',role='B',allow=True,reason='C fixed arrival; wait strategy finishes B without migration')
                    b_exit=release('B');numerical('B');operation('admit_c',exit_receipt=b_exit)
                else:
                    detailed_inventory('B_held_after_evict');operation('admit_c')
                marker('C.gpu-allow.json',role='C',allow=True)
                wait_for(lambda:(root/'C/ready.json').exists(),'C_initialization',90);check_gpu_identity('C')
                wait_for(lambda:(root/'C/first-step-ready.json').exists(),'C_complete_Adam_state',90)
                compute_proof('C','first-step-ready',allow_inflight=True);detailed_inventory('AC_complete_state')
                c_exit=release('C');numerical('C');operation('c_released',exit_receipt=c_exit);detailed_inventory('C_released_before_restore')
                if args.strategy!='wait':
                    operation('restore_b',restore_bytes=payload);detailed_inventory('AB_after_restore')
                    marker('B.work-allow.json',role='B',allow=True,reason='C real exit and independent numeric PASS; complete B restore acknowledged')
                    release('B');numerical('B')
                elif restore_policy==RESTORE_POLICY:
                    save(root/'restore-schedule.json',dict(schema='e5-restore-schedule-v1',status='NOT_APPLICABLE_WAIT',policy=restore_policy,
                        session_id=session,selection_count=0,dispatch_count=0,forced_scene_not_covered=False,
                        scope='Wait completed B before C admission; it has no B migration or restore.'))
                release('A');numerical('A')
                publisher.join(timeout=2)
                if publisher.is_alive() or publisher_errors:raise RuntimeError('Fixed publisher did not finish normally')
                detailed_inventory('all_roles_exited');operation('finish')
                assert_inputs()
                if sha(args.input_freeze)!=freeze_sha:raise RuntimeError('External input-freeze changed')
                result.update(status='PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT',resource_status='PASS',workload_status='PASS',
                    epoch_ns=epoch,C_scheduled_ns=epoch+offset,B_payload_bytes=payload,exit_codes={r:c.returncode for r,c in children.items()},
                    numerical_status={r:load(root/'numerical-audits'/f'{r}.json')['status'] for r in children})
    except BaseException as exc:
        controller_failed.set();stop_restore.set()
        result.update(status='FAIL',error=repr(exc));(root/'error.log').write_text(traceback.format_exc())
    finally:
        stop_restore.set()
        with launch_lock:cleanup_spawn_barrier_ns=time.monotonic_ns()
        stop_publisher.set()
        if publisher:publisher.join(timeout=2)
        cleanup=dict(status='FAIL',owned_worker_identities=owned_workers,owned_daemon_identities=owned_daemons,probe_expected_termination=probe,
            restore_spawn_barrier_ns=cleanup_spawn_barrier_ns,restore_spawn_barrier_before_worker_signals=True)
        try:
            for role,child in children.items():
                if child.poll() is None:
                    if process_identity(child.pid)!=owned_workers[role]:raise RuntimeError('Cleanup worker identity changed; left untouched')
                    try:os.killpg(child.pid,signal.SIGTERM)
                    except ProcessLookupError:pass
            for role,child in children.items():
                try:child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if process_identity(child.pid)!=owned_workers[role]:raise RuntimeError('Cleanup ownership changed before KILL')
                    try:os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    child.wait(timeout=5)
            for output in outputs:output.close()
            for thread in threads:
                if thread.is_alive():thread.join(timeout=35)
                if thread.is_alive():raise RuntimeError('Owned core/start/audit operation still running')
            live=discover()
            if live:
                for pid in live:
                    trace=h.trace_path(pid)
                    if trace:(root/'daemon.trace.log').write_bytes(trace.read_bytes())
                cleanup['client_drain']=stable.drain_registered_clients(root)
                if cleanup['client_drain']['status']!='PASS':raise RuntimeError('Final registered clients did not drain')
                for pid in live:
                    if process_identity(pid)!=owned_daemons[pid]:raise RuntimeError('Daemon cleanup identity changed')
                    trace=h.trace_path(pid)
                    if trace:(root/'daemon.trace.log').write_bytes(trace.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons())&set(owned_daemons):
                    if time.monotonic()>deadline:raise TimeoutError('Owned daemon did not stop')
                    time.sleep(.05)
            if h.daemons() or Path('/dev/shm/nixie_shm_buffer').exists():raise RuntimeError('Daemon/SHM remains; left untouched')
            cleanup.update(status='PASS',exit_codes={r:c.returncode for r,c in children.items()},registered_clients_empty=True,shm_name_exists=False)
            if probe and result['status']=='PASS_CPU_PRELOAD_PROBE':
                if any(c.returncode!=-signal.SIGTERM for c in children.values()):raise RuntimeError('CPU-only probe did not end by expected owned TERM')
                gate=dict(schema='e5-cpu-preload-gate-v1',status='PASS',worker_sha256=WORKER_SHA,controller_sha256=sha(__file__),
                    profile_sha256=profile_sha,binary_sha256=build['binary_sha256'],input_freeze_sha256=freeze_sha,source_manifest_sha256=sha(args.source_manifest),build_manifest_sha256=sha(args.build_manifest),
                    root=str(root),session_id=session,evidence=result['preload_evidence'],cleanup=cleanup,formal_cases=0,
                    scope='Exact CPU preload paths only; no application CUDA work, model comparison or migration claim')
                save(root/'cpu-preload-gate.json',gate)
            elif result['status'].startswith('PASS') and any(c.returncode!=0 for c in children.values()):raise RuntimeError('Successful workload requires every real exit0')
        except BaseException as exc:cleanup.update(status='FAIL',error=repr(exc));result['status']='FAIL'
        h.start_daemon=original_start;result['cleanup']=cleanup;result['exit_codes']={r:c.returncode for r,c in children.items()}
        result['design_sha256']=sha(root/'design.json');result['completed_monotonic_ns']=time.monotonic_ns()
        save(root/'startup-order-v3.json',startup_order);save(root/'completion.json',result);h.mirror(root)
        if admission:formal.record_formal_result(admission,claim,root/'completion.json',sha)
    print(json.dumps(result,indent=2),flush=True)
    return 0 if result['status'].startswith('PASS') else 2


if __name__=='__main__':raise SystemExit(main())
