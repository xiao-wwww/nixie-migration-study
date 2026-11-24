"""E4 timing v2: early guarded preflight, fast trigger polling, fixed 20 ms coverage."""
import argparse
import gc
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
from e4_independent_checker_v2 import audit_case,workload_profile
h=g.h
SCOPE='independent-default-stream-single-submit-v1'
TIMING_POLICY=dict(schema='e4-trigger20ms-v2',target_lateness_ns=10_000_000,
    request_lateness_limit_ns=20_000_000,preflight_lead_ns=350_000_000,
    fast_poll_guard_ns=150_000_000,resource_max_age_ns=3_000_000_000,
    intermittent_pair_policy='same_arrival_emission_phase_in_both_actions',
    intermittent_pairing='Per direction all three modes must occupy the same actual daemon request phase bin: [0,10ms) or [10,20ms].')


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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--repo',type=Path,required=True)
    parser.add_argument('--build-manifest',type=Path,required=True)
    parser.add_argument('--e3-gate',type=Path,required=True)
    parser.add_argument('--e3-manifest',type=Path,required=True)
    parser.add_argument('--source-manifest',type=Path,default=HERE/'core-bounded-source-review/source-manifest.json')
    parser.add_argument('--host-guard-dir',type=Path,required=True)
    parser.add_argument('--phase',choices=['calibration','formal'],required=True)
    parser.add_argument('--mode',choices=['control','global','local'],required=True)
    parser.add_argument('--size-mib',type=int,choices=[16,256,1024],required=True)
    parser.add_argument('--repeat',type=int,choices=range(1,6),default=1)
    parser.add_argument('--a-kind',choices=['compute','memory','intermittent'],required=True)
    parser.add_argument('--shmem',choices=['768m','1536m'],default='1536m')
    parser.add_argument('--grid',type=int,choices=[64,128],default=128)
    parser.add_argument('--threads',type=int,choices=[128,256],default=128)
    parser.add_argument('--iterations',type=int,choices=[64,128,256],default=128)
    parser.add_argument('--memory-passes',type=int,choices=[8,16,32],default=16)
    parser.add_argument('--reference-root',type=Path)
    parser.add_argument('--calibration-root',type=Path)
    parser.add_argument('--calibration-gate',type=Path)
    parser.add_argument('--calibration-manifest',type=Path)
    args=parser.parse_args()
    if (args.mode!='control')!=(args.reference_root is not None):parser.error('Global/local require an explicit passed matching control reference')
    if args.size_mib==1024 and args.shmem!='1536m':parser.error('A 1 GiB victim requires the separately calibrated 1536 MiB pool')
    if (args.grid*args.threads+3*args.grid)*8*200>32*1024**2:parser.error('All 200 output+diagnostic slots must fit the fixed 32 MiB results buffer')
    if (args.phase=='formal')!=(args.calibration_root is not None):parser.error('Formal requires an explicit matching successful calibration root; calibration cannot reuse one')
    if (args.phase=='formal')!=(args.calibration_gate is not None and args.calibration_manifest is not None):parser.error('Formal requires the independently checked size calibration gate and its frozen manifest')
    if args.phase=='calibration' and args.repeat!=1:parser.error('Calibration is one fixed independent pass, repeat 1')
    if args.shmem!='1536m':parser.error('This fixed E4 cohort uses the common 1536 MiB pool for every size')
    args.seed=19+args.repeat
    h.ROOT=args.root.resolve();h.MIRROR=g.BASE/'nixie-e2e4-20261118'/h.ROOT.name
    if h.ROOT.parent!=Path('/home/biubiu/nixie-experiments') or h.ROOT.exists() or h.MIRROR.exists():raise RuntimeError('New run root/mirror required')
    h.REPO=args.repo.resolve();h.NIXIE=str(h.REPO/'target/release/nixie')
    g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ['requests','responses']):raise RuntimeError('Fresh nonce host monitor required')
    h.ROOT.mkdir();(h.ROOT/'rounds').mkdir();(h.ROOT/'arrivals').mkdir()
    session=uuid.uuid4().hex
    count=1;events=[dict(round_id=0,planned_pause='idle')]
    arrival_offsets=[((i//10)*100_000_000+(i%10)*1_000_000) if args.a_kind=='intermittent' else i*10_000_000 for i in range(200)]
    for event in events:(h.ROOT/'rounds'/f"{event['round_id']:03d}").mkdir()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_EXPERIMENT_ROOT=str(h.ROOT),NIXIE_HOSTMEM_BURST_MIB='0',
        NIXIE_BOUNDED_EVICTION='1',NIXIE_BOUNDED_SESSION=session,NIXIE_BOUNDED_SCOPE=SCOPE)
    children={};outputs=[];cache={};owned=set();ready={};workers={};starter=None;operation_thread=None;exit_released=False
    publisher=None;stop_publisher=threading.Event();publisher_outcome={}
    start_done=threading.Event();startup={};original_start=h.start_daemon
    result=dict(status='FAIL',phase=args.phase,cohort='E4_FIXED_WINDOW_WIDE_GRID_CANDIDATE',mode=args.mode,
        size_mib=args.size_mib,seed=args.seed,repeat=args.repeat,a_kind=args.a_kind,roundtrips=count,formal_repetitions=int(args.phase=='formal'),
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
        return record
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
        try:startup['config']=start_bounded(4096,2,250,args.shmem)
        except BaseException:startup['error']=traceback.format_exc()
        finally:discover();start_done.set()
    def command_operation(folder,action,request,scheduled):
        nonlocal operation_thread
        timing=dict(action=action,scheduled_ns=scheduled,preflight_start_ns=None,
            preflight_end_ns=None,fast_poll_begin_ns=None,trigger_observed_ns=None)
        preflight_done=threading.Event();preflight_stop=threading.Event();preflight_outcome={}
        request_path=folder/(action+'.request.json');h.save_json(request_path,request)
        argv=[h.NIXIE,'experiment-transfer','--request',str(request_path)]
        def early_preflight():
            try:
                target=scheduled-TIMING_POLICY['preflight_lead_ns']
                while time.monotonic_ns()<target:
                    if preflight_stop.wait(min(.001,max(0,(target-time.monotonic_ns())/1e9))):return
                if preflight_stop.is_set():return
                timing['preflight_start_ns']=time.monotonic_ns()
                preflight=sample('before_'+action)
                preflight.update(action=action,expected_bytes=request['expected_bytes'],
                    required_gpu_free_bytes=request['expected_bytes']+1024*h.MIB if action=='restore' else 1024*h.MIB,
                    strict_gpu_free_comparison=action=='restore')
                h.save_json(folder/(action+'.preflight.json'),preflight)
                if action=='restore' and preflight['resources']['gpu_free_bytes']<=preflight['required_gpu_free_bytes']:
                    raise RuntimeError('Restore preflight requires GPU free strictly greater than victim payload plus 1 GiB')
                preflight_outcome['record']=preflight
            except BaseException:preflight_outcome['error']=traceback.format_exc()
            finally:
                timing['preflight_end_ns']=time.monotonic_ns();preflight_done.set()
        preflight_thread=threading.Thread(target=early_preflight,daemon=True)
        preflight_thread.start()
        timing['fast_poll_begin_ns']=time.monotonic_ns()
        prepared=False
        try:
            # The single persistent NVML channel belongs only to preflight here.
            # Main performs no slow resource/inventory/nonce query in this loop.
            trigger=h.ROOT/(action+'-trigger.json');deadline=scheduled+8_000_000_000
            while True:
                now=time.monotonic_ns()
                for role,child in children.items():
                    if child.poll() is not None:raise RuntimeError(role+' exited before the scheduled operation')
                if timing['trigger_observed_ns'] is None and trigger.exists():timing['trigger_observed_ns']=time.monotonic_ns()
                if preflight_done.is_set() and preflight_outcome.get('error'):raise RuntimeError('Early resource preflight failed: '+preflight_outcome['error'])
                if now>=scheduled and timing['trigger_observed_ns'] is not None and preflight_done.is_set():break
                if now>deadline:raise TimeoutError('Scheduled trigger/preflight '+action)
                time.sleep(.001)
            preflight_thread.join()
            if 'record' not in preflight_outcome:raise RuntimeError('Preflight did not produce an owned resource receipt')
            prepared=True
        finally:
            preflight_stop.set();preflight_thread.join(timeout=8)
            if not prepared:h.save_json(folder/(action+'.timing.json'),timing)
            if preflight_thread.is_alive():raise RuntimeError('Owned preflight thread did not drain')
        preflight=preflight_outcome['record']
        resource_times=dict(windows_start_ns=preflight['windows']['start_monotonic_ns'],
            windows_response_ns=preflight['windows']['response_received_monotonic_ns'],
            wsl_query_start_ns=preflight['resources']['monitor']['ram_query_start_ns'],
            gpu_query_start_ns=preflight['resources']['monitor']['memory_query_start_ns'])
        done=threading.Event();dispatch_started=threading.Event();outcome={}
        def execute():
            begun=time.monotonic_ns()
            resource_ages={name:begun-value for name,value in resource_times.items()}
            try:
                if any(age<0 or age>TIMING_POLICY['resource_max_age_ns'] for age in resource_ages.values()):
                    raise RuntimeError('Preflight resource receipt is older than 3 seconds at command dispatch')
                dispatch_started.set()
                command=subprocess.run(argv,cwd=h.REPO,env=h.ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
                rc=command.returncode;stdout=command.stdout;stderr=command.stderr
            except subprocess.TimeoutExpired as exc:
                rc=124;stdout=exc.stdout or b'';stderr=(exc.stderr or b'')+b'\nCOMMAND_TIMEOUT\n'
            except BaseException:
                rc=125;stdout=b'';stderr=traceback.format_exc().encode()
            finally:dispatch_started.set()
            try:
                h.save_json(folder/(action+'.timing.json'),timing)
                (folder/(action+'.stdout.log')).write_bytes(stdout);(folder/(action+'.stderr.log')).write_bytes(stderr)
                h.save_json(folder/(action+'.command.json'),dict(argv=argv,exit_code=rc,
                    stdout_file=action+'.stdout.log',stderr_file=action+'.stderr.log',start_ns=begun,end_ns=time.monotonic_ns(),
                    scheduled_ns=scheduled,preflight_end_to_command_ns=begun-timing['preflight_end_ns'],
                    resource_timestamps=resource_times,resource_age_ns_at_command=resource_ages))
                outcome.update(exit_code=rc,stdout=stdout.decode())
            except BaseException:outcome['error']=traceback.format_exc()
            finally:done.set()
        operation_thread=threading.Thread(target=execute,daemon=True);operation_thread.start()
        dispatch_deadline=time.monotonic()+3
        while not dispatch_started.wait(.001):
            for role,child in children.items():
                if child.poll() is not None:raise RuntimeError(role+' exited before command dispatch')
            if time.monotonic()>dispatch_deadline:raise TimeoutError('Command thread did not reach dispatch')
        wait_for(done.is_set,folder.name+'-'+action,35);operation_thread.join()
        if outcome.get('error') or outcome.get('exit_code')!=0:raise RuntimeError('Diagnostic command failed: '+repr(outcome))
        response=json.loads(outcome['stdout']);h.save_json(folder/(action+'.response.json'),response)
        for field in ['session_id','operation_id','sequence','action','pause_mode']:
            if response.get(field)!=request[field]:raise RuntimeError('Diagnostic response identity mismatch: '+field)
        if response.get('status')!='PASS' or response.get('victim_pid')!=ready['B']['pid'] or response.get('observer_pid')!=ready['A']['pid'] or response.get('held')!=(action=='evict'):
            raise RuntimeError('Diagnostic response failed/held/identity mismatch')
        return response
    try:
        e3_gate=load(args.e3_gate)
        if e3_gate.get('schema')!='nixie-e3-independent-batch-v1' or e3_gate.get('status')!='PASS' or e3_gate.get('phase')!='formal' or e3_gate.get('E4_eligible') is not True or e3_gate.get('E3_complete') is not True or e3_gate.get('safety_verified_roundtrips')!=330 or e3_gate.get('manifest_sha256')!=sha(args.e3_manifest) or e3_gate.get('checker_sha256')!='9f3f740654cda29a5b125917574b5e8f8c6ccaf445805eee6662ff0fe4cc11a9':
            raise RuntimeError('Complete independently validated formal E3 is required before any E4 GPU work')
        result['e3_prerequisite_gate_sha256']=sha(args.e3_gate)
        del e3_gate
        gc.collect()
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
        scripts={'worker':sha(HERE/'e4_worker.py'),'controller':sha(__file__),'checker':sha(HERE/'e4_independent_checker_v2.py')}
        if args.reference_root:
            ref=args.reference_root.resolve();rd=load(ref/'design.json');rr=load(ref/'completion.json');rv=load(ref/'validation.json')
            if rr.get('status')!='PASS' or rr.get('cleanup',{}).get('status')!='PASS' or rv.get('status')!='PASS':raise RuntimeError('Reference must independently pass')
            for name,value in dict(mode='control',phase=args.phase,size_mib=args.size_mib,seed=args.seed,repeat=args.repeat,roundtrips=count,events=events).items():
                if rd.get(name)!=value:raise RuntimeError('Reference condition differs: '+name)
            if rd['script_sha256']!=scripts or rd['build_manifest_sha256']!=sha(args.build_manifest):raise RuntimeError('Reference code/build differs')
            reference=dict(root=str(ref),file_sha256={name:sha(ref/name) for name in ['design.json','completion.json','validation.json','B/checkpoints.jsonl','B/restored-state.jsonl','A/result.json','B/result.json']})
        snapshot=h.ROOT/'scripts-snapshot';snapshot.mkdir()
        for path in [Path(__file__),HERE/'e4_worker.py',HERE/'e4_independent_checker_v2.py',HERE/'e3_independent_checker.py',Path(stable.__file__),Path(g.__file__)]+list(h.SCRIPTS.glob('*.py')):
            (snapshot/path.name).write_bytes(path.read_bytes())
        (h.ROOT/'build-manifest.json').write_bytes(args.build_manifest.read_bytes())
        (h.ROOT/'source-manifest.json').write_bytes(args.source_manifest.read_bytes())
        (h.ROOT/'e3-prerequisite-gate.json').write_bytes(args.e3_gate.read_bytes())
        (h.ROOT/'e3-prerequisite-manifest.json').write_bytes(args.e3_manifest.read_bytes())
        design=dict(schema='e4-case-v1',phase=args.phase,mode=args.mode,size_mib=args.size_mib,seed=args.seed,repeat=args.repeat,
            roundtrips=count,events=events,session_id=session,sealed_scope=SCOPE,managed_mib=4096,shmem_mib=int(args.shmem[:-1]),
            measurement_policy='fixed_arrivals_host_sync_completion_postwindow_verification_v1',
            timing_policy=TIMING_POLICY,
            hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,gpu_uuid=gpu.split(',')[0].strip(),driver='621.14',
            A=dict(kind=args.a_kind,iterations=args.iterations,tag_base=100000+args.seed*10000,managed_bytes=64*h.MIB,
                grid=args.grid,threads=args.threads,memory_passes=args.memory_passes,requests=200,arrival_offsets_ns=arrival_offsets,
                arrival='burst10_each100ms_at1ms' if args.a_kind=='intermittent' else 'steady10ms',
                state_bytes=32*h.MIB,result_buffer_bytes=32*h.MIB,memory_payload_bytes=32*h.MIB,
                output_slot_bytes=(args.grid*args.threads+3*args.grid)*8,
                latency='scheduled external arrival to host cudaDeviceSynchronize completion; output delivery/validation occurs after observation window'),
            B=dict(logical_buffers=2,logical_bytes_each=args.size_mib*h.MIB//2,pre_pause_iterations=65536,post_compute_iterations=128),
            fixed_window=dict(evict_offset_ns=500_000_000,restore_offset_ns=1_200_000_000,
                observation_end_offset_ns=2_300_000_000,b_resume_compute_offset_ns=2_500_000_000,
                late_rule='Keep original observation/resume times and report NOT_COVERED if restore or A completion exceeds the common deadline. Never extend the observation window or move baseline B resume earlier.'),
            script_sha256=scripts,build_manifest_sha256=sha(args.build_manifest),source_manifest_sha256=sha(args.source_manifest),
            isolated_repo=str(h.REPO),expected_sidecar_path=str(h.REPO/'target/release/libnixiesidecar.so'),binary_sha256=build['binary_sha256'],
            e3_prerequisite=dict(gate_path=str(args.e3_gate),gate_sha256=sha(args.e3_gate),manifest_path=str(args.e3_manifest),manifest_sha256=sha(args.e3_manifest)),
            core_restore_headroom_note='Every restore has a recorded preflight sample and requires GPU free strictly greater than victim bytes plus 1 GiB; 1 GiB B requires more than 2 GiB free. The base runtime guard remains 1 GiB.',
            reference=reference,monitor=identity(),host_guard_directory=str(g.HOST_GUARD_DIR),
            windows_start_floor_bytes=4096*h.MIB,windows_runtime_floor_bytes=1024*h.MIB,wsl_floor_bytes=1536*h.MIB,gpu_floor_bytes=1024*h.MIB,
            protocol='One session; sequences 2*r+1 evict, 2*r+2 restore. Full fixed victim/observer generation inventories, no changes between operations.',
            controller_version=3,exit_protocol='Both actual workers remain live with allocations at finish-ready. Controller revalidates PID/starttime/session-owned identities before releasing both; only then inventory polling stops while resource guards remain active. Real zero exits and bounded empty-registry drain still required.',
            scope='E4 finite external arrivals and wider-grid controlled probes. The 32 MiB global-memory access probe may be affected by L2 caching; no DRAM-bandwidth/GPU-saturation or production representativeness claim. B readback/continued compute are prohibited before the common post-observation resume marker.',
            pairing_order='Control first; global/local order alternates by repeat. Control comparisons retain an order confound; no fully randomized order claim.',
            stop_rule='First execution/resource/identity/protocol/cleanup failure stops. Missing scene remains NOT_COVERED with no retry.')
        h.save_json(h.ROOT/'design.json',design)
        if reference:
            rd=load(Path(reference['root'])/'design.json')
            for name in ['A','B','fixed_window','shmem_mib','timing_policy']:
                if rd.get(name)!=design[name]:raise RuntimeError('E4 control workload/window differs: '+name)
        if args.calibration_root:
            calibration_root=args.calibration_root.resolve();cd=load(calibration_root/'design.json');cc=load(calibration_root/'completion.json');cv=load(calibration_root/'validation.json')
            if cc.get('status')!='PASS' or cc.get('cleanup',{}).get('status')!='PASS' or cv.get('status')!='PASS' or cd.get('phase')!='calibration':raise RuntimeError('Matching calibration must independently pass all gates')
            for name in ['mode','size_mib','shmem_mib','B','fixed_window','timing_policy','script_sha256','build_manifest_sha256']:
                if cd.get(name)!=design[name]:raise RuntimeError('Calibration identity/condition differs: '+name)
            if {k:v for k,v in cd['A'].items() if k!='tag_base'}!={k:v for k,v in design['A'].items() if k!='tag_base'}:raise RuntimeError('Calibration A work/arrival profile differs')
            design['calibration']=dict(root=str(calibration_root),file_sha256={name:sha(calibration_root/name) for name in ['design.json','completion.json','validation.json']})
            gate=load(args.calibration_gate);cal_manifest=load(args.calibration_manifest)
            cells=gate.get('cases',[])
            expected_cells={(kind,mode) for kind in ['compute','memory','intermittent'] for mode in ['control','global','local']}
            if gate.get('schema')!='nixie-e4-size-calibration-v1' or gate.get('status')!='PASS' or gate.get('size_mib')!=args.size_mib or gate.get('checker_sha256')!=scripts['checker'] or gate.get('source_manifest_sha256')!=sha(args.calibration_manifest) or gate.get('formal_cases_completed')!=0:
                raise RuntimeError('Explicit nine-cell size calibration gate identity/status differs')
            if len(cells)!=9 or {(c.get('a_kind'),c.get('mode')) for c in cells}!=expected_cells or any(c.get('status')!='PASS' or c.get('phase')!='calibration' or c.get('size_mib')!=args.size_mib for c in cells):
                raise RuntimeError('Every one of the nine frozen size calibration cells must pass')
            strict=gate.get('strict_pair_timing',[])
            if gate.get('timing_policy')!=TIMING_POLICY or gate.get('all_three_workloads_strict_pair_timing_passed') is not True or len(strict)!=3 or {p.get('a_kind') for p in strict}!={'compute','memory','intermittent'} or any(p.get('status')!='PASS' for p in strict):
                raise RuntimeError('Every calibration triplet must satisfy the frozen dispatch/arrival-phase timing policy')
            if cal_manifest.get('schema')!='e4-batch-v1' or cal_manifest.get('phase')!='calibration':raise RuntimeError('Calibration manifest schema/phase differs')
            profile_digest=workload_profile(design)[1]
            if gate.get('workload_profiles',{}).get(args.a_kind)!=profile_digest:raise RuntimeError('Formal workload differs from independently checked calibration profile')
            design['calibration_gate']=dict(path=str(args.calibration_gate.resolve()),sha256=sha(args.calibration_gate),
                manifest_path=str(args.calibration_manifest.resolve()),manifest_sha256=sha(args.calibration_manifest),
                gate_file='size-calibration-gate.json',manifest_file='calibration-batch-manifest.json',workload_profile_sha256=profile_digest)
            (h.ROOT/'size-calibration-gate.json').write_bytes(args.calibration_gate.read_bytes())
            (h.ROOT/'calibration-batch-manifest.json').write_bytes(args.calibration_manifest.read_bytes())
            h.save_json(h.ROOT/'design.json',design)
        with installed(h.ROOT/'monitor'):
            sample('idle',4096*h.MIB);starter=threading.Thread(target=start,daemon=True);starter.start()
            wait_for(start_done.is_set,'daemon_start',30);starter.join()
            if 'error' in startup:raise RuntimeError(startup['error'])
            for role in ['B','A']:
                sample('before_'+role)
                argv=[h.NIXIE,'run',h.PYTHON,'-B','-u',str(HERE/'e4_worker.py'),'--root',str(h.ROOT),'--role',role,'--size-mib',str(args.size_mib),'--seed',str(args.seed)]
                output=(h.ROOT/(role+'.log')).open('w');outputs.append(output)
                child=subprocess.Popen(argv,cwd=h.REPO,env=environment('nixie',False),stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,start_new_session=True);children[role]=child
                with (h.ROOT/'launch-commands.jsonl').open('a') as stream:stream.write(json.dumps(dict(role=role,pid=child.pid,argv=argv))+'\n')
                wait_for(lambda:(h.ROOT/role/'ready.json').exists(),'ready_'+role,90);ready[role]=load(h.ROOT/role/'ready.json')
                ownership=stable.client_ownership(ready[role]['pid'],children,h.ROOT,cache)
                if ownership['status']!='owned-live' or ownership['identity']['starttime_ticks']!=ready[role]['starttime_ticks']:raise RuntimeError('Ready identity not certified')
                h.command(h.ROOT,'priority-'+role,[h.NIXIE,'priority','set','--pid',str(ready[role]['pid']),'interactive'])
                ready[role]['handles']=mapped_handles(h.ROOT/(role+'.log'),ready[role])
            if sum(x['bytes'] for x in ready['B']['handles'])!=args.size_mib*h.MIB:raise RuntimeError('Victim generation total differs')
            h.save_json(h.ROOT/'ready-identities.json',ready)
            base_request=dict(session_id=session,pause_mode=args.mode,device=0,
                victim={k:ready['B'][k] for k in ['pid','starttime_ticks']},observer={k:ready['A'][k] for k in ['pid','starttime_ticks']},
                expected_bytes=args.size_mib*h.MIB,expected_handles=ready['B']['handles'],observer_handles=ready['A']['handles'],sealed_scope=SCOPE)
            folder=h.ROOT/'rounds/000'
            marker(folder/'begin.json',round_id=0,planned_pause='idle')
            wait_for(lambda:(folder/'B.armed.json').exists(),'B_idle_before_A_epoch',90)
            armed=load(folder/'B.armed.json')
            if armed['round_id']!=0 or armed['planned_pause']!='idle':raise RuntimeError('B idle preparation differs')
            epoch=time.monotonic_ns()+500_000_000
            marker(h.ROOT/'A-go.json',epoch_ns=epoch)
            publication=[(epoch+offset,'arrival',i) for i,offset in enumerate(arrival_offsets)]
            publication += [(epoch+design['fixed_window']['evict_offset_ns'],'evict-trigger',None),
                (epoch+design['fixed_window']['restore_offset_ns'],'restore-trigger',None),
                (epoch+design['fixed_window']['observation_end_offset_ns'],'observation-end',None),
                (epoch+design['fixed_window']['b_resume_compute_offset_ns'],'B-resume-compute',None)]
            def publish():
                try:
                    for scheduled,kind,number in sorted(publication,key=lambda item:(item[0],item[1])):
                        while time.monotonic_ns()<scheduled:
                            if stop_publisher.wait(min(.001,max(0,(scheduled-time.monotonic_ns())/1e9))):return
                        if stop_publisher.is_set():return
                        path=h.ROOT/(f'arrivals/{number:04d}.json' if kind=='arrival' else kind+'.json')
                        marker(path,scheduled_ns=scheduled,emitted_ns=time.monotonic_ns(),request_id=number,epoch_ns=epoch)
                except BaseException:publisher_outcome['error']=traceback.format_exc()
            publisher=threading.Thread(target=publish,daemon=True);publisher.start()
            for action,sequence in [('evict',1),('restore',2)]:
                request=dict(base_request,action=action,sequence=sequence,operation_id=session+'-'+str(sequence))
                response=command_operation(folder,action,request,epoch+design['fixed_window'][action+'_offset_ns'])
            marker(folder/'restore-done.json',operation_id=response['operation_id'],completed_monotonic_ns=response['completed_monotonic_ns'])
            wait_for(lambda:(folder/'B.completed.json').exists(),'B_validate_after_fixed_window',90)
            wait_for(lambda:(h.ROOT/'A/measurement-done.json').exists(),'A_fixed_request_count',90)
            publisher.join(timeout=5)
            if publisher.is_alive() or publisher_outcome.get('error'):raise RuntimeError('Fixed-window publication failed: '+repr(publisher_outcome))
            result['completed_roundtrips']=1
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
                if role=='A' and (summary.get('completed')!=design['A']['requests'] or summary.get('iterations')!=design['A']['iterations'] or summary.get('tag_base')!=design['A']['tag_base']):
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
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc));(h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        stop_publisher.set()
        if publisher:publisher.join(timeout=2)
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
        if any(code!=0 for code in result['exit_codes'].values()):result['status']='FAIL'
        h.save_json(h.ROOT/'completion.json',result)
        if result.get('workload_status')=='PASS':
            try:
                validation=audit_case(h.ROOT,reference_root=args.reference_root,execution=result)
                h.save_json(h.ROOT/'validation.json',validation);result['validation_status']=validation['status']
                if validation['status']=='FAIL':result['status']='FAIL'
            except BaseException as exc:
                result.update(status='FAIL',validation_error=repr(exc));(h.ROOT/'validation-error.log').write_text(traceback.format_exc())
        h.save_json(h.ROOT/'completion.json',result);h.mirror(h.ROOT)
    print(json.dumps({k:v for k,v in result.items() if k!='workers'}),flush=True)
    return 0 if result['status']=='PASS' else 2


if __name__=='__main__':sys.exit(main())
