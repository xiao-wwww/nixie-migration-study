"""Independent negative fixtures v2; guarded lifecycle copied from frozen E3 v2.
Expected endpoint rejection is handled on the main controller thread.
No negative fixture is a positive E3 result.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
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
from run_cublas import environment
from monitor_cohort_v2 import installed,identity
from validate_backend_order import rows

h=g.h
SCOPE='independent-default-stream-single-submit-v1'


def load(path):return json.loads(Path(path).read_text())
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def mapped_handles(log,ready):
    events,bad=rows(log)
    if bad:raise RuntimeError('Malformed allocation log')
    maps=[e for e in events if e.get('event_type')=='allocation_map' and e.get('pid')==ready['pid']]
    handles={}
    for allocation in ready['allocations']:
        left=allocation['pointer'];right=left+allocation['bytes'];cursor=left
        selected={e['allocation_id']:e for e in maps if left<=e['base'] and e['base']+e['bytes']<=right}
        for event in sorted(selected.values(),key=lambda e:e['base']):
            if event['base']!=cursor:raise RuntimeError('Incomplete or overlapping generation map')
            match=re.fullmatch(r'(\d+)<(\d+)>',event['allocation_id'])
            if not match:raise RuntimeError('Missing generation in allocation identity')
            key=(int(match[1]),int(match[2]));handles[key]=dict(idx=key[0],generation=key[1],bytes=event['bytes'])
            if any(value>=2**32 for value in key):raise RuntimeError('Allocation identity exceeds core u32 schema')
            cursor+=event['bytes']
        if cursor!=right:raise RuntimeError('Logical buffer not completely mapped')
    return [handles[k] for k in sorted(handles)]


class HeldRejectionComplete(Exception):
    pass


def audit_negative(root, fault, execution):
    failures=[]
    def require(ok, reason):
        if not ok: failures.append(reason)
    target=execution.get('expected_rejection')
    require(isinstance(target,dict),'Diagnostic rejection not reached')
    require(execution.get('cleanup',{}).get('status')=='PASS','Cleanup failed')
    if not isinstance(target,dict):
        return dict(status='FAIL',kind='NEGATIVE_PROTOCOL_REGRESSION',fault=fault,failures=failures,positive_E3_completed=False)
    folder=root/'rounds'/'000'; label=target['label']
    command=load(folder/(label+'.command.json')); request=load(folder/(label+'.request.json'))
    stderr=(folder/(label+'.stderr.log')).read_text()
    require(command['exit_code'] not in (0,124,125),'Expected real endpoint nonzero exit')
    events,bad=rows(root/'daemon.trace.log'); require(not bad,'Malformed raw daemon trace')
    during=[e for e in events if isinstance(e.get('monotonic_ns'),int) and command['start_ns']<=e['monotonic_ns']<=command['end_ns']]
    tail=[e for e in events if isinstance(e.get('monotonic_ns'),int) and e['monotonic_ns']>=command['start_ns']]
    bound=[e for e in during if e.get('event_type')=='bounded_transfer' and e.get('session_id')==request['session_id'] and e.get('operation_id')==request['operation_id']]
    errors=[e for e in bound if e.get('phase')=='failure']
    require(not any(e.get('event_type') in ('migration_start','migration_end','bounded_migration_cycle') for e in tail),'Unexpected migration after rejected command')
    require(not any(e.get('event_type')=='bounded_transfer' and e.get('phase')=='victim_resume' for e in tail),'Victim resumed after rejection')
    require(not any(e.get('phase')=='stop_ack' for e in bound),'Rejected pre-stop command acknowledged a stop')
    expected='exact whole-process inventory mismatch' if fault=='wrong-generation' else 'operation sequence is stale or skipped'
    if fault=='default-off':
        require('bounded experiment disabled' in stderr,'Wrong rejection cause')
        require(not any(e.get('event_type')=='bounded_transfer' for e in during),'Default-off entered bounded protocol')
    else:
        require(any(expected in str(e.get('extra',{}).get('error','')) for e in errors),'No same-operation expected rejection reason')
    if fault=='held-replay':
        require(not any(e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable' and e.get('enabled_pid')==request['victim']['pid'] for e in tail),'Ordinary scheduler enabled held victim')
        first=load(folder/'evict.response.json')
        require(first.get('status')=='PASS' and first.get('held') is True,'First control eviction did not hold victim')
        require(not (root/'release-workers.json').exists(),'Held replay must never authorize normal release')
        require(execution.get('workload_status')=='EXPECTED_HELD_TERMINATION','Wrong held fixture termination path')
    else:
        require(execution.get('exit_barrier',{}).get('status')=='PASS','Joint live-worker barrier absent')
        require(all(execution.get('exit_codes',{}).get(role)==0 for role in ['A','B']),'Workers did not actually exit zero')
        for role in ['A','B']:
            require((root/role/'result.json').is_file() and load(root/role/'result.json').get('status')=='PASS','Post-rejection full state/output failed: '+role)
    return dict(status='PASS' if not failures else 'FAIL',kind='NEGATIVE_PROTOCOL_REGRESSION',fault=fault,
                failures=failures,positive_E3_completed=False,request=request,command=command,
                scope='Independent negative protocol fixture; no positive E3 or device-overlap claim')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--repo',type=Path,required=True)
    parser.add_argument('--build-manifest',type=Path,required=True)
    parser.add_argument('--source-manifest',type=Path,default=HERE/'core-bounded-source-review/source-manifest.json')
    parser.add_argument('--host-guard-dir',type=Path,required=True)
    parser.add_argument('--fault',choices=['default-off','wrong-generation','held-replay'],required=True)
    args=parser.parse_args()
    args.phase='negative';args.mode='control';args.size_mib=16;args.seed=20;args.reference_root=None
    if (args.mode=='local')!=(args.reference_root is not None):parser.error('Only local mode requires an explicit passed matching control reference')
    h.ROOT=args.root.resolve();h.MIRROR=g.BASE/'nixie-e2e4-20261118'/h.ROOT.name
    if h.ROOT.parent!=Path('/home/biubiu/nixie-experiments') or h.ROOT.exists() or h.MIRROR.exists():raise RuntimeError('New run root/mirror required')
    h.REPO=args.repo.resolve();h.NIXIE=str(h.REPO/'target/release/nixie')
    g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ['requests','responses']):raise RuntimeError('Fresh nonce host monitor required')
    h.ROOT.mkdir();(h.ROOT/'rounds').mkdir()
    session=uuid.uuid4().hex
    count=1
    events=[dict(round_id=i,planned_pause='idle' if i%2==0 else 'inflight') for i in range(count)]
    for event in events:(h.ROOT/'rounds'/f"{event['round_id']:03d}").mkdir()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_EXPERIMENT_ROOT=str(h.ROOT),NIXIE_HOSTMEM_BURST_MIB='0',
        NIXIE_BOUNDED_EVICTION='1',NIXIE_BOUNDED_SESSION=session,NIXIE_BOUNDED_SCOPE=SCOPE)
    children={};outputs=[];cache={};owned=set();ready={};workers={};starter=None;operation_thread=None;exit_released=False
    start_done=threading.Event();startup={};original_start=h.start_daemon
    result=dict(status='FAIL',phase=args.phase,cohort='NEGATIVE_PROTOCOL_REGRESSION',fault=args.fault,positive_E3_completed=False,mode=args.mode,
        size_mib=args.size_mib,seed=args.seed,roundtrips=count,formal_repetitions=int(args.phase=='formal'),
        completed_roundtrips=0,resource_status='FAIL',workload_status='FAIL')
    reference=None
    def discover():
        for pid in h.daemons():
            proc=Path('/proc')/str(pid)
            try:
                if (proc/'fd/1').resolve().is_relative_to(h.ROOT/'daemons') and (proc/'exe').resolve()==Path(h.NIXIE).resolve():owned.add(pid)
            except OSError:pass
        return owned&set(h.daemons())
    def safe_start(*values,**options):
        if h.daemons():raise RuntimeError('Existing daemon appeared; left untouched')
        try:return original_start(*values,**options)
        finally:discover()
    h.start_daemon=safe_start
    def sample(phase,floor=1024*h.MIB):
        if exit_released and phase!='wrappers_exit_resource_only':raise RuntimeError('Resource-only exit sampling used outside its certified phase')
        windows=g.host_observation(floor,h.ROOT/'host-memory-checks.jsonl');resources=h.resources()
        if resources['mem_available_bytes']<1536*h.MIB or resources['gpu_free_bytes']<1024*h.MIB:raise RuntimeError('Resource floor')
        record=dict(phase=phase,monotonic_ns=time.monotonic_ns(),windows=windows,resources=resources,inventory_error=None,
            inventory_scope='resource_only_after_certified_exit_release' if exit_released else 'strict_live_ownership')
        if discover() and 'config' in startup and not exit_released:
            _,text=h.command(h.ROOT,'inventory-latest',[h.NIXIE,'status','process','--json'],timeout=2)
            inventory=json.loads(text);ownership=[stable.client_ownership(p['pid'],children,h.ROOT,cache) for p in inventory]
            record.update(inventory=inventory,client_ownership=ownership,resident_managed_bytes=sum(a['on_gpu_size'] for p in inventory for a in p['allocations']))
            if any(o['status']=='unowned' for o in ownership):record['inventory_error']='Unknown client; leave untouched'
            if record['resident_managed_bytes']>4096*h.MIB:record['inventory_error']='Managed cap exceeded'
        with (h.ROOT/'resource-samples.jsonl').open('a') as stream:stream.write(json.dumps(record)+'\n')
        if record['inventory_error']:raise RuntimeError(record['inventory_error'])
    def wait_for(predicate,phase,seconds=45):
        deadline=time.monotonic()+seconds
        while not predicate():
            sample(phase)
            for role,child in children.items():
                if child.poll() not in (None,0):raise RuntimeError(role+' exited nonzero')
            if time.monotonic()>deadline:raise TimeoutError(phase)
            time.sleep(.03)
    def marker(path,**fields):
        value=dict(monotonic_ns=time.monotonic_ns(),**fields);temporary=path.with_suffix('.tmp')
        h.save_json(temporary,value);os.replace(temporary,path)
    def start():
        previous=h.ENV.get('NIXIE_BOUNDED_EVICTION')
        if args.fault=='default-off':h.ENV.pop('NIXIE_BOUNDED_EVICTION',None)
        try:startup['config']=start_bounded(4096,2,250,'768m')
        except BaseException:startup['error']=traceback.format_exc()
        finally:
            if previous is not None:h.ENV['NIXIE_BOUNDED_EVICTION']=previous
            discover();start_done.set()
    def command_operation(folder,action,request,expect_rejection=False):
        nonlocal operation_thread
        request_path=folder/(action+'.request.json');h.save_json(request_path,request)
        argv=[h.NIXIE,'experiment-transfer','--request',str(request_path)]
        done=threading.Event();outcome={}
        def execute():
            begun=time.monotonic_ns()
            try:
                command=subprocess.run(argv,cwd=h.REPO,env=h.ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
                rc=command.returncode;stdout=command.stdout;stderr=command.stderr
            except subprocess.TimeoutExpired as exc:
                rc=124;stdout=exc.stdout or b'';stderr=(exc.stderr or b'')+b'\nCOMMAND_TIMEOUT\n'
            except BaseException:
                rc=125;stdout=b'';stderr=traceback.format_exc().encode()
            try:
                (folder/(action+'.stdout.log')).write_bytes(stdout);(folder/(action+'.stderr.log')).write_bytes(stderr)
                h.save_json(folder/(action+'.command.json'),dict(argv=argv,exit_code=rc,
                    stdout_file=action+'.stdout.log',stderr_file=action+'.stderr.log',start_ns=begun,end_ns=time.monotonic_ns()))
                outcome.update(exit_code=rc,stdout=stdout.decode())
            except BaseException:outcome['error']=traceback.format_exc()
            finally:done.set()
        operation_thread=threading.Thread(target=execute,daemon=True);operation_thread.start()
        wait_for(done.is_set,folder.name+'-'+action,35);operation_thread.join()
        if expect_rejection:
            if outcome.get('error') or outcome.get('exit_code') in (None,0,124,125):raise RuntimeError('Expected endpoint rejection was not observed: '+repr(outcome))
            rejection=dict(label=action,request=request,exit_code=outcome['exit_code'])
            h.save_json(folder/(action+'.rejection.json'),rejection)
            return rejection
        if outcome.get('error') or outcome.get('exit_code')!=0:raise RuntimeError('Diagnostic command failed: '+repr(outcome))
        response=json.loads(outcome['stdout']);h.save_json(folder/(action+'.response.json'),response)
        for field in ['session_id','operation_id','sequence','action','pause_mode']:
            if response.get(field)!=request[field]:raise RuntimeError('Diagnostic response identity mismatch: '+field)
        if response.get('status')!='PASS' or response.get('victim_pid')!=ready['B']['pid'] or response.get('observer_pid')!=ready['A']['pid'] or response.get('held')!=(action=='evict'):
            raise RuntimeError('Diagnostic response failed/held/identity mismatch')
        return response
    try:
        if h.daemons():raise RuntimeError('Existing daemon; left untouched')
        build=load(args.build_manifest);source=load(args.source_manifest)
        if build.get('source_manifest_sha256')!=sha(args.source_manifest):raise RuntimeError('Build/source manifest mismatch')
        if Path(source['source_root']).resolve()!=h.REPO:raise RuntimeError('Isolated source path mismatch')
        for name in ['nixie','libnixiesidecar.so']:
            if sha(h.REPO/'target/release'/name)!=build['binary_sha256'][name]:raise RuntimeError('New binary identity mismatch: '+name)
        for name,value in source['files'].items():
            if sha(h.REPO/name)!=value['sha256']:raise RuntimeError('New source identity mismatch: '+name)
        gpu=subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],text=True).strip()
        if [x.strip() for x in gpu.split(',')]!=['GPU-0f63e836-56e0-8291-5916-408b84e513b7','621.14']:raise RuntimeError('GPU/driver identity changed')
        scripts={'worker':sha(HERE/'e3e4_worker_v2.py'),'controller':sha(__file__),'checker':sha(HERE/'e3_independent_checker.py')}
        if scripts['checker']!='9f3f740654cda29a5b125917574b5e8f8c6ccaf445805eee6662ff0fe4cc11a9':raise RuntimeError('Frozen independent checker changed')
        if args.reference_root:
            ref=args.reference_root.resolve();rd=load(ref/'design.json');rr=load(ref/'completion.json');rv=load(ref/'validation.json')
            if rr.get('status')!='PASS' or rr.get('cleanup',{}).get('status')!='PASS' or rv.get('status')!='PASS':raise RuntimeError('Reference must independently pass')
            for name,value in dict(mode='control',phase=args.phase,size_mib=args.size_mib,seed=args.seed,roundtrips=count,events=events).items():
                if rd.get(name)!=value:raise RuntimeError('Reference condition differs: '+name)
            if rd['script_sha256']!=scripts or rd['build_manifest_sha256']!=sha(args.build_manifest):raise RuntimeError('Reference code/build differs')
            reference=dict(root=str(ref),file_sha256={name:sha(ref/name) for name in ['design.json','completion.json','validation.json','B/checkpoints.jsonl','B/restored-state.jsonl','A/result.json','B/result.json']})
        snapshot=h.ROOT/'scripts-snapshot';snapshot.mkdir()
        for path in [Path(__file__),HERE/'e3e4_worker_v2.py',HERE/'e3_independent_checker.py',Path(stable.__file__),Path(g.__file__)]+list(h.SCRIPTS.glob('*.py')):
            (snapshot/path.name).write_bytes(path.read_bytes())
        h.save_json(h.ROOT/'build-manifest.json',build);h.save_json(h.ROOT/'source-manifest.json',source)
        design=dict(schema='e3-negative-case-v2',cohort='NEGATIVE_PROTOCOL_REGRESSION',fault=args.fault,positive_E3_completed=False,guard_controller_source_sha256='87e3d1236c118d62caa02aef83c007cb6011541cdbdb2d4a8f7387df49c6f1f6',phase=args.phase,mode=args.mode,size_mib=args.size_mib,seed=args.seed,
            roundtrips=count,events=events,session_id=session,sealed_scope=SCOPE,managed_mib=4096,shmem_mib=768,
            progress_policy='per_size_seed_pause_direction_at_least_one_v1',
            hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,gpu_uuid=gpu.split(',')[0].strip(),driver='621.14',
            A=dict(kind='compute',iterations=128,tag_base=100000+args.seed*10000,managed_bytes=8*h.MIB,arrival='saturated single-submitter progress fixture; not E4 latency'),
            B=dict(logical_buffers=2,logical_bytes_each=args.size_mib*h.MIB//2,pre_pause_iterations=65536,post_compute_iterations=128),
            script_sha256=scripts,build_manifest_sha256=sha(args.build_manifest),source_manifest_sha256=sha(args.source_manifest),
            reference=reference,monitor=identity(),host_guard_directory=str(g.HOST_GUARD_DIR),
            windows_start_floor_bytes=4096*h.MIB,windows_runtime_floor_bytes=1024*h.MIB,wsl_floor_bytes=1536*h.MIB,gpu_floor_bytes=1024*h.MIB,
            protocol='One session; sequences 2*r+1 evict, 2*r+2 restore. Full fixed victim/observer generation inventories, no changes between operations.',
            controller_version=2,exit_protocol='Both actual workers remain live with allocations at finish-ready. Controller revalidates PID/starttime/session-owned identities before releasing both; only then inventory polling stops while resource guards remain active. Real zero exits and bounded empty-registry drain still required.',
            scope='E3 independent default streams only. Actual stream-query evidence establishes idle/inflight; positive copy RPC containment establishes host-observed A progress, not device DMA overlap.',
            stop_rule='First execution/resource/identity/protocol/cleanup failure stops. Missing scene remains NOT_COVERED with no retry.')
        h.save_json(h.ROOT/'design.json',design)
        with installed(h.ROOT/'monitor'):
            sample('idle',4096*h.MIB);starter=threading.Thread(target=start,daemon=True);starter.start()
            wait_for(start_done.is_set,'daemon_start',30);starter.join()
            if 'error' in startup:raise RuntimeError(startup['error'])
            for role in ['B','A']:
                sample('before_'+role)
                argv=[h.NIXIE,'run',h.PYTHON,'-B','-u',str(HERE/'e3e4_worker_v2.py'),'--root',str(h.ROOT),'--role',role,'--size-mib',str(args.size_mib),'--seed',str(args.seed)]
                output=(h.ROOT/(role+'.log')).open('w');outputs.append(output)
                child=subprocess.Popen(argv,cwd=h.REPO,env=environment('nixie',False),stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,start_new_session=True);children[role]=child
                with (h.ROOT/'launch-commands.jsonl').open('a') as stream:stream.write(json.dumps(dict(role=role,pid=child.pid,argv=argv))+'\n')
                wait_for(lambda:(h.ROOT/role/'ready.json').exists(),'ready_'+role,90);ready[role]=load(h.ROOT/role/'ready.json')
                ownership=stable.client_ownership(ready[role]['pid'],children,h.ROOT,cache)
                if ownership['status']!='owned-live' or ownership['identity']['starttime_ticks']!=ready[role]['starttime_ticks']:raise RuntimeError('Ready identity not certified')
                h.command(h.ROOT,'priority-'+role,[h.NIXIE,'priority','set','--pid',str(ready[role]['pid']),'interactive'])
                ready[role]['handles']=mapped_handles(h.ROOT/(role+'.log'),ready[role])
            if sum(x['bytes'] for x in ready['B']['handles'])!=args.size_mib*h.MIB:raise RuntimeError('Victim generation total differs')
            h.save_json(h.ROOT/'ready-identities.json',ready);marker(h.ROOT/'A-go.json')
            wait_for(lambda:(h.ROOT/'A.requests.jsonl').exists() and (h.ROOT/'A.requests.jsonl').stat().st_size>0,'A_progress')
            base_request=dict(session_id=session,pause_mode=args.mode,device=0,
                victim={k:ready['B'][k] for k in ['pid','starttime_ticks']},observer={k:ready['A'][k] for k in ['pid','starttime_ticks']},
                expected_bytes=args.size_mib*h.MIB,expected_handles=ready['B']['handles'],observer_handles=ready['A']['handles'],sealed_scope=SCOPE)
            event=events[0];folder=h.ROOT/'rounds'/'000'
            marker(folder/'begin.json',round_id=0,planned_pause='idle')
            wait_for(lambda:(folder/'B.armed.json').exists(),'B_armed',45)
            armed=load(folder/'B.armed.json')
            if armed['round_id']!=0 or armed['planned_pause']!='idle':raise RuntimeError('B armed event differs')
            request=dict(base_request,action='evict',sequence=1,operation_id=session+'-1')
            h.save_json(folder/'original.request.json',request)
            if args.fault=='held-replay':
                command_operation(folder,'evict',request)
                sample('held_before_replay')
                result['expected_rejection']=command_operation(folder,'replay',request,expect_rejection=True)
                raise HeldRejectionComplete()
            if args.fault=='wrong-generation':
                request=json.loads(json.dumps(request));request['expected_handles'][0]['generation']+=1
            result['expected_rejection']=command_operation(folder,'evict',request,expect_rejection=True)
            # Main-thread transition: continue full state verification while
            # both clients stay live; then use the unchanged v2 joint barrier.
            marker(folder/'restore-done.json',negative_rejection_continue=True,operation_id=request['operation_id'])
            wait_for(lambda:(folder/'B.completed.json').exists(),'B_post_rejection_state_complete',45)
            result['completed_roundtrips']=0
            marker(h.ROOT/'A-stop.json')
            wait_for(lambda:all((h.ROOT/role/'finish-ready.json').exists() for role in children),'workers_finish_ready',30)
            barrier={}
            for role,child in children.items():
                finish=load(h.ROOT/role/'finish-ready.json')
                ownership=stable.client_ownership(ready[role]['pid'],children,h.ROOT,cache)
                if child.poll() is not None or ownership['status']!='owned-live' or ownership['identity']['role']!=role:
                    raise RuntimeError('Worker exited before the joint live exit barrier')
                if finish.get('status')!='PASS' or finish.get('pid')!=ready[role]['pid'] or finish.get('starttime_ticks')!=ready[role]['starttime_ticks'] or finish.get('allocations')!=ready[role]['allocations'] or finish.get('allocation_release_authorized') is not False or finish.get('result_summary',{}).get('status')!='PASS':
                    raise RuntimeError('Worker finish-ready identity/state mismatch: '+role)
                summary=finish['result_summary']
                if finish.get('role')!=role or finish.get('seed')!=args.seed or summary.get('pid')!=ready[role]['pid'] or summary.get('seed')!=args.seed or finish.get('allocated_bytes')!=sum(a['bytes'] for a in ready[role]['allocations']):
                    raise RuntimeError('Worker finish-ready role/seed/payload mismatch: '+role)
                if role=='B' and (summary.get('completed_roundtrips')!=count or summary.get('verified_bytes_each')!=args.size_mib*h.MIB):
                    raise RuntimeError('B did not finish the frozen round count before exit barrier')
                if role=='A' and (type(summary.get('completed')) is not int or summary['completed']<=0 or summary.get('iterations')!=design['A']['iterations'] or summary.get('tag_base')!=design['A']['tag_base']):
                    raise RuntimeError('A did not finish valid work before exit barrier')
                barrier[role]=dict(ownership=ownership,finish_ready_sha256=sha(h.ROOT/role/'finish-ready.json'),finish_ready_ns=finish['monotonic_ns'])
            sample('before_joint_exit_release')
            result['exit_barrier']=dict(status='PASS',roles=barrier,certified_ns=time.monotonic_ns())
            h.save_json(h.ROOT/'exit-barrier.json',result['exit_barrier'])
            if (h.ROOT/'release-workers.json').exists():raise RuntimeError('Worker exit release already exists')
            marker(h.ROOT/'release-workers.json',session_id=session,roles=['A','B'])
            exit_released=True
            wait_for(lambda:all(p.poll() is not None for p in children.values()),'wrappers_exit_resource_only',30)
            result['exit_codes']={role:child.wait(timeout=2) for role,child in children.items()}
            workers={role:load(h.ROOT/role/'result.json') for role in children}
            if any(code!=0 for code in result['exit_codes'].values()) or any(w['status']!='PASS' for w in workers.values()):raise RuntimeError('Worker result/exit failed')
            if reference:
                for name,digest in reference['file_sha256'].items():
                    if sha(Path(reference['root'])/name)!=digest:raise RuntimeError('Reference changed')
            result.update(status='PASS',workload_status='PASS',resource_status='PASS',workers=workers)
    except HeldRejectionComplete:
        result.update(status='EXPECTED_REJECTION_PENDING_AUDIT',workload_status='EXPECTED_HELD_TERMINATION',resource_status='PASS')
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc));(h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        cleanup=dict(status='FAIL',owned_daemon_pids=sorted(owned))
        try:
            for child in children.values():
                if child.poll() is None:
                    try:os.killpg(child.pid,signal.SIGTERM)
                    except ProcessLookupError:pass
            for child in children.values():
                try:child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    child.wait(timeout=5)
            for output in outputs:output.close()
            for thread in [starter,operation_thread]:
                if thread and thread.is_alive():thread.join(timeout=35)
                if thread and thread.is_alive():raise RuntimeError('Owned startup/diagnostic command still running')
            live=discover()
            if set(h.daemons())-owned:raise RuntimeError('Unowned daemon remains; left untouched')
            for pid in live:
                trace=h.trace_path(pid)
                if trace:(h.ROOT/'daemon.trace.log').write_bytes(trace.read_bytes())
            if live:
                cleanup['client_drain']=stable.drain_registered_clients(h.ROOT)
                if cleanup['client_drain']['status']!='PASS':raise RuntimeError('Client list did not safely drain')
                for pid in live:
                    trace=h.trace_path(pid)
                    if trace:(h.ROOT/'daemon.trace.log').write_bytes(trace.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons())&owned:
                    if time.monotonic()>deadline:raise TimeoutError('Owned daemon shutdown')
                    time.sleep(.1)
            if Path('/dev/shm/nixie_shm_buffer').exists():raise RuntimeError('SHM name remains')
            cleanup.update(status='PASS',remaining_daemons=h.daemons(),shm_name_exists=False)
        except BaseException as exc:cleanup['error']=repr(exc);result['status']='FAIL'
        h.start_daemon=original_start;result['cleanup']=cleanup
        result['exit_codes']={role:child.poll() for role,child in children.items()}
        if args.fault!='held-replay' and any(code!=0 for code in result['exit_codes'].values()):result['status']='FAIL'
        h.save_json(h.ROOT/'completion.json',result)
        result['execution_status']=('EXPECTED_HELD_TERMINATION' if result.get('workload_status')=='EXPECTED_HELD_TERMINATION' else 'COMPLETED_AFTER_EXPECTED_REJECTION' if result.get('workload_status')=='PASS' else 'FAIL')
        try:
            validation=audit_negative(h.ROOT,args.fault,result)
            h.save_json(h.ROOT/'negative-validation.json',validation)
            result['validation_status']=validation['status']
            result['status']=validation['status']
        except BaseException as exc:
            result.update(status='FAIL',validation_error=repr(exc));(h.ROOT/'validation-error.log').write_text(traceback.format_exc())
        h.save_json(h.ROOT/'completion.json',result);h.mirror(h.ROOT)
    print(json.dumps({k:v for k,v in result.items() if k!='workers'}),flush=True)
    return 0 if result['status']=='PASS' else 2


if __name__=='__main__':sys.exit(main())
