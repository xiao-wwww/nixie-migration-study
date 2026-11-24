"""E5 opt-in three-role CPU preload probe and guarded calibration/pilot.

No formal entry exists. Quotas are safety ceilings, never evidence of actual
ABC pressure. The frozen real worker, Native references and new core are not
modified. Each invocation owns one new root and preserves every failed attempt.
"""
import argparse
import hashlib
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
from e5_role_audit import audit_role_numerics
h=g.h
MIB=1024**2
SCOPE='torch-primary-single-submit-cooperative-v1'
WORKER_SHA='0dfb48ac2c423dc00f12896226adae0f225d1f26800a03d3e6ad5867f9e48648'
GPU_UUID='GPU-0f63e836-56e0-8291-5916-408b84e513b7'


def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def canonical_sha(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def save(path,value):
    path=Path(path);temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value,indent=2)+'\n');os.replace(temporary,path)
def process_identity(pid):
    raw=(Path('/proc')/str(pid)/'stat').read_text();head,tail=raw.rsplit(')',1);fields=tail.split()
    if int(head.split('(',1)[0])!=pid:raise RuntimeError('PID identity differs')
    return dict(pid=pid,starttime_ticks=int(fields[19]),pgid=int(fields[2]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','repo','build-manifest','source-manifest','host-guard-dir','profile','input-freeze'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--phase',choices=('cpu_preload','calibration','pilot'),required=True)
    p.add_argument('--strategy',choices=('wait','global','local'),required=True)
    p.add_argument('--arrival',choices=('steady','burst'),required=True)
    p.add_argument('--repeat',type=int,choices=(1,2,3),default=1)
    p.add_argument('--preload-gate',type=Path)
    args=p.parse_args()
    if (args.phase!='cpu_preload')!=(args.preload_gate is not None):p.error('GPU calibration/pilot require an explicit CPU-preload gate')
    root=args.root.resolve();mirror=HERE/root.name;repo=args.repo.resolve();worker=HERE/'e5_app_worker.py'
    if root.parent!=Path('/home/biubiu/nixie-experiments') or not root.name.startswith('e5-cohort-') or root.exists() or mirror.exists():
        raise RuntimeError('Fresh explicitly named E5 cohort root and mirror required')
    if h.daemons() or Path('/dev/shm/nixie_shm_buffer').exists():raise RuntimeError('Existing daemon or SHM name left untouched')
    h.ROOT=root;h.MIRROR=mirror;h.REPO=repo;h.NIXIE=str(repo/'target/release/nixie')
    g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ('requests','responses')) or (g.HOST_GUARD_DIR/'stop').exists():
        raise RuntimeError('Live nonce host monitor required')
    profile=load(args.profile);frozen=load(args.input_freeze);build=load(args.build_manifest);source=load(args.source_manifest)
    if build.get('status')!='PASS':raise RuntimeError('New isolated build and regression gate must PASS')
    training=profile['training'];cap=profile['managed_mib']*MIB;quotas={r:profile['quota_mib'][r]*MIB for r in ('A','B','C')}
    shm=profile['shmem_mib']*MIB;offset=profile['c_arrival_offset_ns']
    if profile.get('schema')!='e5-cohort-profile-v1' or training!={**training,'batch':128,'steps':64,'B_warmup_steps':1,'hash_chunk_mib':8,'evaluation_samples':2048}:
        raise RuntimeError('Profile schema or frozen application work differs')
    if training['width'] not in (4096,6144,8192) or any(type(v) is not int or v<=0 for v in [cap,shm,offset,*quotas.values()]):
        raise RuntimeError('Invalid positive profile budget, quota or fixed arrival')
    if max(quotas['A']+quotas['B'],quotas['A']+quotas['C'])>cap:raise RuntimeError('Reserved pair quotas exceed managed cap')
    if not 0<offset<44_000_000_000:raise RuntimeError('C arrival must lie inside the frozen foreground schedule')
    seeds=dict(A=19+args.repeat,B=19+args.repeat,C=119+args.repeat)
    references=profile['native_references'][str(args.repeat)]
    scripts=dict(worker=worker,controller=Path(__file__),role_checker=HERE/'e5_role_audit.py',native_checker=HERE/'e5_native_audit.py')
    helpers={path.name:path for path in h.SCRIPTS.glob('*.py')}
    helpers.update({Path(g.__file__).name:Path(g.__file__),Path(stable.__file__).name:Path(stable.__file__)})
    profile_sha=sha(args.profile)
    def assert_inputs():
        if frozen.get('schema')!='e5-cohort-input-freeze-v1' or frozen.get('profile_sha256')!=profile_sha or sha(args.profile)!=profile_sha:
            raise RuntimeError('External frozen profile changed')
        if frozen.get('script_sha256')!={k:sha(v) for k,v in scripts.items()} or sha(worker)!=WORKER_SHA:
            raise RuntimeError('External application/controller/checker freeze mismatch')
        if frozen.get('helper_sha256')!={k:sha(v) for k,v in helpers.items()}:raise RuntimeError('External helper freeze mismatch')
        if frozen.get('build_manifest_sha256')!=sha(args.build_manifest) or frozen.get('source_manifest_sha256')!=sha(args.source_manifest):
            raise RuntimeError('External build/source freeze mismatch')
        if build.get('source_manifest_sha256')!=sha(args.source_manifest) or Path(source['source_root']).resolve()!=repo:
            raise RuntimeError('New isolated build/source identity differs')
        for name in ('nixie','libnixiesidecar.so'):
            if sha(repo/'target/release'/name)!=build['binary_sha256'][name]:raise RuntimeError('Binary identity differs: '+name)
        for name,record in source['files'].items():
            if sha(repo/name)!=record['sha256']:raise RuntimeError('Frozen source changed: '+name)
        for role,ref in references.items():
            directory=Path(ref['root']);approval=directory/'independent-native-audit-v1.json'
            if sha(approval)!=ref['audit_sha256']:raise RuntimeError('Native approval changed: '+role)
            report=load(approval);design=load(directory/'design.json')
            if report.get('status')!='PASS' or not report.get('reference_eligible') or report.get('errors') or report.get('missing') or report.get('role')!=role:
                raise RuntimeError('Native reference ineligible: '+role)
            if design['seeds'][role]!=seeds[role] or design['training']!={**design['training'],**training} or design['script_sha256']['worker']!=WORKER_SHA:
                raise RuntimeError('Native seed/work/worker mismatch: '+role)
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
    root.mkdir();[(root/name).mkdir() for name in ('arrivals','operations','inventories','exits','numerical-audits','scripts-snapshot')]
    for path in list(scripts.values())+list(helpers.values()):(root/'scripts-snapshot'/path.name).write_bytes(path.read_bytes())
    for name,path in [('profile.json',args.profile),('input-freeze.json',args.input_freeze),('build-manifest.json',args.build_manifest),('source-manifest.json',args.source_manifest)]:
        (root/name).write_bytes(path.read_bytes())
    if args.preload_gate:(root/'cpu-preload-gate.json').write_bytes(args.preload_gate.read_bytes())
    session=uuid.uuid4().hex;manifest_path=root/'cohort-config.json'
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_') and k!='LD_PRELOAD'}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_EXPERIMENT_ROOT=str(root),NIXIE_HOSTMEM_BURST_MIB='0',
        NIXIE_E5_COHORT='1',NIXIE_E5_MANIFEST=str(manifest_path),NIXIE_CFG='auto_idle:false/auto_dup:false',
        NIXIE_EVENT_TRACE='1',NIXIE_CUBLAS_COVERAGE='1',NIXIE_RESIDENCY_BUDGET_MIB=str(profile['managed_mib']),
        NIXIE_RESEARCH_SCHEDULER='fifo',NIXIE_HYBRID_MAX_ACTIVE='2',NIXIE_RESEARCH_QUANTUM_MS='250')
    design=dict(schema='e5-cohort-case-v1',cohort='correctness_instrumented_v1',phase=args.phase,strategy=args.strategy,
        session_id=session,seeds=seeds,repeat=args.repeat,A=dict(requests=48,tokens_per_request=16,arrival=args.arrival),training=training,
        c_arrival_offset_ns=offset,managed_mib=profile['managed_mib'],quota_mib=profile['quota_mib'],shmem_mib=profile['shmem_mib'],
        hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,sealed_scope=SCOPE,formal_cases=0,
        script_sha256={k:sha(v) for k,v in scripts.items()},helper_sha256={k:sha(v) for k,v in helpers.items()},
        profile_sha256=profile_sha,input_freeze_sha256=freeze_sha,build_manifest_sha256=sha(args.build_manifest),source_manifest_sha256=sha(args.source_manifest),
        binary_sha256=build['binary_sha256'],isolated_repo=str(repo),expected_sidecar_path=str(repo/'target/release/libnixiesidecar.so'),
        monitor_identity=identity(),host_guard_dir=str(g.HOST_GUARD_DIR),references=references,
        floors=dict(windows_start=4*1024**3,windows_runtime=1024**3,wsl=1536*MIB,gpu=1024**3),
        assets=dict(root=str(APPS),model_manifest_sha256=sha(APPS/'model-manifest.json'),data_manifest_sha256=sha(APPS/'data-manifest.json')),
        pressure_claim='NOT_ESTABLISHED: quotas only safety ceilings. Preserve actual credit/handle/inventory timelines for independently frozen AB, AC, AB-restore and conservative ABC calibration.',
        timing_scope='Instrumented application completion includes raw logit/state validation; C exit, independent numerical comparison and core admission are separate observed delays. No E6 performance claim.',
        B_pause_scope='Constructed complete step1 cooperative host checkpoint, not arbitrary in-flight preemption.')
    save(root/'design.json',design)
    children={};owned_workers={};cpu={};outputs=[];cache={};owned_daemons={};daemon_config=None;sequence=0
    authorized_exit=set();exits={};threads=[];publisher=None;stop_publisher=threading.Event();publisher_errors=[]
    config_sha=None;original_start=h.start_daemon;inventory_number=0;sample_number=0;probe=False
    result=dict(schema='e5-cohort-completion-v1',status='FAIL',phase=args.phase,strategy=args.strategy,formal_cases=0,
        resource_status='FAIL',workload_status='NOT_COMPLETED',protocol_status='PENDING_INDEPENDENT_AUDIT',cleanup=dict(status='NOT_STARTED'))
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
        nonlocal sample_number
        sample_number+=1;row=dict(number=sample_number,phase=phase,start_ns=time.monotonic_ns())
        try:
            row['windows']=g.host_observation(floor,root/'host-memory-checks.jsonl');row['resources']=h.resources()
            if row['resources']['mem_available_bytes']<1536*MIB or row['resources']['gpu_free_bytes']<1024**3:raise RuntimeError('Resource floor')
            if row['resources']['monitor']['gpu_uuid']!=GPU_UUID:raise RuntimeError('Wrong GPU identity')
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
        except BaseException as exc:row.update(status='FAIL',error=repr(exc));raise
        finally:
            row['end_ns']=time.monotonic_ns()
            with (root/'resource-samples.jsonl').open('a') as log:log.write(json.dumps(row)+'\n')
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
    def raw_command(folder,argv,timeout=30):
        folder.mkdir();begin=time.monotonic_ns()
        try:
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
    def operation(action,checkpoint=None,arrival=None,exit_receipt=None,restore_bytes=0):
        nonlocal sequence
        if config_sha is None or sha(manifest_path)!=config_sha:raise RuntimeError('Immutable cohort config changed')
        preflight=sample('before_'+action)
        if restore_bytes and preflight['resources']['gpu_free_bytes']<=restore_bytes+1024**3:raise RuntimeError('Restore needs strictly more than complete B payload plus 1GiB physical free')
        sequence+=1;request=dict(session_id=session,operation_id=session+'-'+str(sequence),sequence=sequence,action=action,
            checkpoint=checkpoint,external_arrival_ns=arrival,exit_receipt=exit_receipt)
        request_path=root/'operations'/f'{sequence:03d}-{action}.request.json';save(request_path,request)
        folder=root/'operations'/f'{sequence:03d}-{action}'
        response=background(lambda:raw_command(folder,[h.NIXIE,'experiment-cohort','--request',str(request_path)]),'core_'+action,35)
        save(folder/'preflight.json',preflight)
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
        for name in ('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize','cublasSgemm_v2','cublasGemmEx','cublasSetStream_v2'):
            binding=row['bindings'][name]
            if binding.get('path')!=expected or binding.get('file_sha256')!=build['binary_sha256']['libnixiesidecar.so']:
                raise RuntimeError('Uncovered/wrong CUDA or cuBLAS binding: '+role+'/'+name)
        if row.get('cohort_config_sha256')!=config_sha or row.get('current_stream')!=row.get('default_stream'):raise RuntimeError('CUDA config/application stream mismatch')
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
            if manifest_path.exists() or h.daemons():raise RuntimeError('CPU preload unexpectedly published config or daemon')
            sample('all_cpu_ready')
            if args.phase=='cpu_preload':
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
                config=dict(schema=1,session_id=session,strategy=args.strategy,device=0,sealed_scope=SCOPE,managed_budget_bytes=cap,
                    profile_sha256=profile_sha,roles={r:dict(pid=owned_workers[r]['pid'],starttime_ticks=owned_workers[r]['starttime_ticks'],quota_bytes=quotas[r]) for r in children})
                save(manifest_path,config);config_sha=sha(manifest_path);os.chmod(manifest_path,0o444)
                sample('before_daemon',4*1024**3)
                daemon_config=background(lambda:start_bounded(profile['managed_mib'],2,250,str(profile['shmem_mib'])+'m'),'daemon_start',35)
                before_open=sample('before_open')
                if before_open.get('inventory'):raise RuntimeError('Client registered before cohort open/GPU admission')
                operation('open');opened=detailed_inventory('opened_zero_gpu')
                if opened['registered_pids'] or opened['observations']:raise RuntimeError('GPU client appeared before application CUDA permission')
                for role in ('A','B'):
                    marker(role+'.gpu-allow.json',role=role,allow=True)
                    wait_for(lambda:(root/role/'ready.json').exists(),'gpu_ready_'+role,90);check_gpu_identity(role)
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
                wait_for(lambda:(root/'C/first-step-ready.json').exists(),'C_complete_Adam_state',90);detailed_inventory('AC_complete_state')
                c_exit=release('C');numerical('C');operation('c_released',exit_receipt=c_exit);detailed_inventory('C_released_before_restore')
                if args.strategy!='wait':
                    operation('restore_b',restore_bytes=payload);detailed_inventory('AB_after_restore')
                    marker('B.work-allow.json',role='B',allow=True,reason='C real exit and independent numeric PASS; complete B restore acknowledged')
                    release('B');numerical('B')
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
        result.update(status='FAIL',error=repr(exc));(root/'error.log').write_text(traceback.format_exc())
    finally:
        stop_publisher.set()
        if publisher:publisher.join(timeout=2)
        cleanup=dict(status='FAIL',owned_worker_identities=owned_workers,owned_daemon_identities=owned_daemons,probe_expected_termination=probe)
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
        save(root/'completion.json',result);h.mirror(root)
    print(json.dumps(result,indent=2),flush=True)
    return 0 if result['status'].startswith('PASS') else 2


if __name__=='__main__':raise SystemExit(main())
