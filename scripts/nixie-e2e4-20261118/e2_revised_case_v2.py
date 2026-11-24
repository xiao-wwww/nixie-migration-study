"""One revised E2 SHM-only calibration/formal case; independent pressure helper."""
import argparse
from collections import defaultdict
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

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
PILOT=HERE.parent/'nixie-e0-20261118'
sys.path.insert(0,str(PILOT))
import bounded_e1_v3 as g
from run_capacity_hostfix_gates import start_bounded
from run_cublas import environment
from monitor_cohort_v2 import installed,identity
from validate_backend_order import rows
from backend_order_gate import run as backend_gate
from e2_formal_audit import audit_case
h=g.h
WORKER=PILOT/'e2_pressure_worker.py'
WORKER_SHA='bcc3f12cb61fc0b51440ba892e217868ae4ed8280ff3f012f15fa1003f3b73b5'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text())


def client_ownership(pid,children,root,cache):
    """Do not confuse a cached, reaped own client with an unknown or reused PID."""
    proc=Path('/proc')/str(pid)
    cached=cache.get(pid)
    def refused(reason,**fields):
        return dict(pid=pid,status='unowned',reason=reason,**fields)
    def exited(reason):
        if cached is None:
            return refused('missing identity without previously verified ownership',detail=reason)
        child=children.get(cached['role'])
        if child is None or child.pid!=cached['child_pid'] or child.poll()!=0:
            return refused('missing identity without matching child exit zero',cached=cached,detail=reason)
        # poll() reaps an exited child. Only ENOENT certifies absence; permission
        # errors, unreadable identities, and any currently present PID fail closed.
        try:
            proc.stat()
        except FileNotFoundError:
            return dict(pid=pid,status='cached-exited',cached=cached,child_exit_code=0,
                proc_absent=True,reason=reason)
        except OSError as exc:
            return refused('cannot certify proc absence',error=repr(exc),cached=cached)
        return refused('proc still present after child exit',cached=cached)
    def identity():
        raw=(proc/'stat').read_text()
        head,tail=raw.rsplit(')',1)
        if int(head.split('(',1)[0])!=pid:
            raise ValueError('stat PID mismatch')
        fields=tail.split()
        return dict(starttime_ticks=int(fields[19]),stat_pgid=int(fields[2]))
    try:
        first=identity()
        first_pgid=os.getpgid(pid)
        if cached is not None and first['starttime_ticks']!=cached['starttime_ticks']:
            return refused('PID reused: starttime differs',cached=cached,observed=first)
        if cached is not None and (first_pgid!=cached['pgid'] or first['stat_pgid']!=cached['pgid']):
            return refused('cached process group changed',cached=cached,observed=first,pgid=first_pgid)
        # Exiting processes can deny environ even while stat identity is stable.
        # Read it only for initial authorization, then pin ownership to generation.
        client_env=(proc/'environ').read_bytes().split(b'\0') if cached is None else None
        pgid=os.getpgid(pid)
        second=identity()
    except (FileNotFoundError,ProcessLookupError) as exc:
        return exited(repr(exc))
    except (OSError,ValueError,IndexError) as exc:
        return refused('unreadable live identity',error=repr(exc))
    if first!=second or first_pgid!=pgid or pgid!=second['stat_pgid']:
        return refused('identity changed while observed',before=first,after=second,first_pgid=first_pgid,pgid=pgid)
    roles=[role for role,child in children.items() if child.pid==pgid]
    if len(roles)!=1 or (cached is None and ('NIXIE_EXPERIMENT_ROOT='+str(root)).encode() not in client_env):
        return exited('process group or experiment-root ownership no longer readable')
    role=roles[0]
    verified=dict(pid=pid,role=role,child_pid=children[role].pid,starttime_ticks=first['starttime_ticks'],pgid=pgid)
    if cached is not None and verified!=cached:
        return refused('cached identity changed',cached=cached,observed=verified)
    cache[pid]=verified
    return dict(pid=pid,status='owned-live',identity=verified)


def drain_registered_clients(root):
    """Wait at most three seconds for asynchronous unregistration; never signal."""
    begin=time.monotonic();deadline=begin+3.0;polls=0
    report=dict(status='FAIL',timeout_seconds=3.0,polls=0)
    while True:
        remaining=deadline-time.monotonic()
        if remaining<=0:
            report['reason']='Registered clients did not drain within three seconds'
            break
        polls+=1
        rc,text=h.command(root,f'final-clients-{polls:03d}',[h.NIXIE,'status','process','--json'],
            timeout=min(1.0,remaining),required=False)
        row=dict(poll=polls,monotonic_ns=time.monotonic_ns(),elapsed_seconds=time.monotonic()-begin,
            exit_code=rc,output=text)
        try:
            clients=json.loads(text) if rc==0 else None
            if rc or not isinstance(clients,list):
                raise ValueError('Status command did not return a successful client list')
            row['clients']=clients
        except ValueError as exc:
            row['error']=repr(exc)
        with (root/'cleanup-client-polls.jsonl').open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        if row.get('error'):
            report.update(reason='Cannot certify client inventory',last_observation=row)
            break
        if time.monotonic()>=deadline:
            report.update(reason='Client observation exceeded the three-second cleanup budget',last_observation=row)
            break
        if not clients:
            (root/'final-clients.log').write_text(text)
            report.update(status='PASS',last_observation=row)
            break
        report['last_observation']=row
        time.sleep(min(.05,max(0,deadline-time.monotonic())))
    report.update(polls=polls,elapsed_seconds=time.monotonic()-begin)
    return report


def scene(root,condition,ready):
    daemon,bad=rows(root/'daemon.trace.log')
    events=[]
    for role in ready:
        observed,malformed=rows(root/(role+'.log'))
        bad.extend((role,line) for line in malformed)
        events.extend(observed)
    trigger=load(root/'trigger.json')['emitted_ns']
    starts=[e for e in daemon if e.get('event_type')=='migration_start']
    ends=[e for e in daemon if e.get('event_type')=='migration_end' and e.get('success') is True]
    directions=defaultdict(lambda:dict(operations=0,bytes=0))
    for event in ends:
        value=directions[event['source']+'->'+event['destination']]
        value['operations']+=1;value['bytes']+=event['bytes']
    a_pid=ready['A']['pid']
    a_out=[e for e in starts if e.get('pid')==a_pid and e.get('source')=='gpu']
    before=[e for e in starts if e.get('monotonic_ns',0)<trigger]
    b_handles={}
    handle_checks=[]
    if 'B' in ready:
        maps=[e for e in events if e.get('event_type')=='allocation_map' and e.get('pid')==ready['B']['pid']]
        for allocation in ready['B']['allocations']:
            left=allocation['pointer'];right=left+allocation['bytes']
            selected={e['allocation_id']:e for e in maps if left<=e['base'] and e['base']+e['bytes']<=right}
            ordered=sorted(selected.values(),key=lambda e:e['base'])
            cursor=left
            for event in ordered:
                if event['base']!=cursor:
                    raise RuntimeError('B map has a gap, overlap, or ambiguous generation')
                cursor+=event['bytes'];b_handles[event['allocation_id']]=event['bytes']
            if cursor!=right:
                raise RuntimeError('B buffer lacks complete allocation-generation mapping')
        for allocation,size in b_handles.items():
            key=lambda e:e.get('pid')==ready['B']['pid'] and e.get('allocation_id')==allocation
            out=[e for e in ends if key(e) and e['source']=='gpu' and e['destination']=='shm' and e['monotonic_ns']>=trigger]
            back=[e for e in ends if key(e) and e['source']=='shm' and e['destination']=='gpu' and e['monotonic_ns']>=load(root/'release-B.json')['monotonic_ns']]
            handle_checks.append(dict(allocation_id=allocation,bytes=size,
                d2h_complete=any(e['bytes']==size for e in out),h2d_complete=any(e['bytes']==size for e in back),
                d2h=out,h2d=back))
    a_requests=load(root/'A/result.json')['requests']
    c_requests=[e for e in events if e.get('event')=='allocation_requested' and e.get('pid')==ready['C']['pid']]
    c_returns=[e for e in events if e.get('event')=='allocation_returned' and e.get('pid')==ready['C']['pid']]
    if len(c_requests)!=1 or len(c_returns)!=1:
        raise RuntimeError('C must make exactly one independent allocation request')
    left=max(trigger,c_requests[0]['monotonic_ns'])
    measurement_end=max(r['sync_end_ns'] for r in a_requests)
    right=min(c_returns[0]['monotonic_ns'],measurement_end)
    targets={a_pid}|({ready['B']['pid']} if 'B' in ready else set())
    stops=[e for e in daemon if e.get('event_type')=='hybrid_stop_start' and left<=e.get('monotonic_ns',0)<=right and targets<=set(e.get('target_pids',[]))]
    intervals=[]
    for stop in stops:
        start=stop['monotonic_ns']
        next_stop=min([e['monotonic_ns'] for e in daemon if e.get('event_type')=='hybrid_stop_start' and e['monotonic_ns']>start]+[measurement_end])
        enables=[e for e in daemon if e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable' and e.get('enabled_pid')==a_pid and start<e['monotonic_ns']<=next_stop]
        if len(enables)==1:
            intervals.append(dict(stop=stop,enable=enables[0],start_ns=start,end_ns=enables[0]['monotonic_ns']))
    blocks=[e for e in events if e.get('event_type')=='launch_block' and e.get('pid')==a_pid and any(i['start_ns']<=e.get('monotonic_ns',0)<=i['end_ns'] for i in intervals)]
    resumes=[e for e in events if e.get('event_type')=='launch_resume' and e.get('pid')==a_pid and any(i['start_ns']<=e.get('monotonic_ns',0)<=i['end_ns'] for i in intervals)]
    at_stop=[r['request_id'] for r in a_requests if any(r['emitted_ns']<=s['monotonic_ns']<r['sync_end_ns'] for s in stops)]
    pending=[r['request_id'] for r in a_requests if any(max(r['emitted_ns'],i['start_ns'])<min(r['sync_end_ns'],i['end_ns']) for i in intervals)]
    during=[r['request_id'] for r in a_requests if any(i['start_ns']<r['emitted_ns']<i['end_ns'] for i in intervals)]
    visible=[r['request_id'] for r in a_requests if any(r['visible_ns']<=s['monotonic_ns']<r['sync_end_ns'] for s in stops)]
    in_service=[r['request_id'] for r in a_requests if any(r['service_start_ns']<=s['monotonic_ns']<r['sync_end_ns'] for s in stops)]
    measured=dict(group_stop_request_events=stops,launch_block_events=blocks,pending_request_ids=sorted(set(pending)),
        launch_resume_events=resumes,uniquely_enabled_intervals=intervals,
        pending_at_stop_start_ids=sorted(set(at_stop)),arrived_during_stop_ids=sorted(set(during)),
        worker_visible_request_ids=sorted(set(visible)),in_service_request_ids=sorted(set(in_service)),
        c_allocation_and_a_service_intersection_ns=[left,right],
        completion_gaps_ns=[right['sync_end_ns']-left['sync_end_ns'] for left,right in zip(a_requests,a_requests[1:])],
        interpretation='Stop requests to unique enables are host-control envelopes, not actual gate-closed intervals. A quiesce_begin, pending request, actual launch wait, and completion gaps need separate audit. RPC copy envelopes are not device DMA timestamps.')
    b_complete=bool(handle_checks) and sum(b_handles.values())==256*h.MIB and all(c['d2h_complete'] and c['h2d_complete'] for c in handle_checks)
    if condition=='pressure':
        covered=b_complete and bool(intervals) and bool(pending) and bool(blocks) and not a_out and not before
    else:
        covered=not starts
    status=('CANDIDATE_REQUIRES_PROTOCOL_AUDIT' if condition=='pressure' else 'NO_MIGRATION_CONTROL_OBSERVED') if covered else 'NOT_COVERED'
    return dict(status=status,condition=condition,
        malformed_lines=bad,migration_layers=dict(directions),a_migration_starts=a_out,
        pretrigger_migration_starts=before,b_handle_checks=handle_checks,b_full_roundtrip=b_complete,
        foreground=measured,formal_e2_status='GATED_NOT_ESTABLISHED',
        scope='Calibration coverage only; no causal latency estimate or formal E2 equivalence. Full quiesce/copy/publication critical path requires separate audit.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--condition',choices=['a-c','roomy','pressure'],required=True)
    parser.add_argument('--host-guard-dir',type=Path,required=True)
    parser.add_argument('--phase',choices=['calibration','formal'],required=True)
    parser.add_argument('--shmem',choices=['768m','1024m'],default='768m')
    parser.add_argument('--repeat',type=int,choices=range(1,6))
    parser.add_argument('--calibration-root',type=Path)
    args=parser.parse_args()
    if args.phase=='calibration' and (args.condition!='pressure' or args.repeat is not None or args.calibration_root is not None):
        parser.error('Calibration is one pressure case without a formal repeat/reference')
    if args.phase=='formal' and (args.repeat is None or args.calibration_root is None):
        parser.error('Formal case requires repeat 1..5 and an explicit passed calibration root')
    h.ROOT=args.root.resolve();h.MIRROR=g.BASE/'nixie-e2e4-20261118'/h.ROOT.name
    if h.ROOT.parent!=Path('/home/biubiu/nixie-experiments') or h.ROOT.exists() or h.MIRROR.exists():
        raise RuntimeError('A new experiment root and mirror are required')
    g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ['requests','responses']):
        raise RuntimeError('A running nonce host monitor is required')
    h.ROOT.mkdir();(h.ROOT/'arrivals').mkdir()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_HOSTMEM_BURST_MIB='0',NIXIE_EXPERIMENT_ROOT=str(h.ROOT))
    cap=544 if args.condition=='roomy' else 288
    roles=['B','A','C'] if args.condition!='a-c' else ['A','C']
    children={};outputs=[];owned=set();ready={};started={};start_done=threading.Event();client_cache={}
    stop_emitter=threading.Event();emitter=None;starter=None
    result=dict(status='FAIL',phase='E2_REVISED_THREE_PROCESS_'+args.phase.upper(),condition=args.condition,
        formal_repetitions=int(args.phase=='formal'),formal_repeat=args.repeat,
        formal_planned=int(args.phase=='formal'),formal_attempted=0,formal_completed=0,
        managed_mib=cap,shmem=args.shmem,attempted=0)
    original_start=h.start_daemon
    def guarded_start(*values,**options):
        if h.daemons():
            raise RuntimeError('Daemon appeared before startup; left untouched, no replacement allowed')
        return original_start(*values,**options)
    h.start_daemon=guarded_start
    def discover():
        for pid in h.daemons():
            proc=Path('/proc')/str(pid)
            try:
                if (proc/'fd/1').resolve().is_relative_to(h.ROOT/'daemons') and (proc/'exe').resolve()==Path(h.NIXIE).resolve():
                    owned.add(pid)
            except OSError:
                pass
        return owned & set(h.daemons())
    def sample(phase,floor=1024*h.MIB):
        windows=g.host_observation(floor,h.ROOT/'host-memory-checks.jsonl')
        observed=h.resources()
        if observed['mem_available_bytes']<1536*h.MIB or observed['gpu_free_bytes']<1024*h.MIB:
            raise RuntimeError('WSL/GPU resource floor')
        row=dict(phase=phase,monotonic_ns=time.monotonic_ns(),windows=windows,resources=observed)
        inventory_error=None
        if discover() and start_done.is_set() and 'config' in started:
            rc,text=h.command(h.ROOT,'inventory-latest',[h.NIXIE,'status','process','--json'],timeout=2)
            inventory=json.loads(text)
            row['inventory']=inventory
            row['resident_managed_bytes']=sum(a['on_gpu_size'] for p in inventory for a in p['allocations'])
            unowned=[];ownership=[]
            for client in inventory:
                pid=client['pid']
                observed_owner=client_ownership(pid,children,h.ROOT,client_cache)
                ownership.append(observed_owner)
                if observed_owner['status']=='unowned':
                    unowned.append(pid)
            row['client_ownership']=ownership
            row['verified_client_cache']=list(client_cache.values())
            row['unowned_client_pids']=unowned
            if unowned:
                inventory_error='Unknown registered client; refuse work and leave it untouched: '+repr(unowned)
            if row['resident_managed_bytes']>cap*h.MIB:
                inventory_error='Observed managed resident inventory exceeds frozen cap'
        row['inventory_error']=inventory_error
        with (h.ROOT/'resource-samples.jsonl').open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        if inventory_error:
            raise RuntimeError(inventory_error)
    def wait_for(predicate,label,seconds=45):
        deadline=time.monotonic()+seconds
        while not predicate():
            sample(label)
            for role,child in children.items():
                if child.poll() is not None and child.returncode:
                    raise RuntimeError(f'{role} exited {child.returncode}')
            if time.monotonic()>deadline:
                raise TimeoutError(label)
            time.sleep(.15)
    def marker(name,**fields):
        value=dict(monotonic_ns=time.monotonic_ns(),**fields)
        temporary=h.ROOT/(name+'.tmp');h.save_json(temporary,value)
        os.replace(temporary,h.ROOT/name)
    def start():
        try:
            if h.daemons():
                raise RuntimeError('Existing daemon before start_bounded; left untouched')
            started['config']=start_bounded(cap,2,250,args.shmem)
        except BaseException:
            started['error']=traceback.format_exc()
        finally:
            discover();start_done.set()
    try:
        if h.daemons():
            raise RuntimeError('Existing daemon: left untouched')
        if sha(WORKER)!=WORKER_SHA:
            raise RuntimeError('Frozen fixed-work worker identity differs')
        declaration=load(HERE/'e2_revised_design_v2.json')
        calibration=None
        if args.phase=='formal':
            calibration_root=args.calibration_root.resolve()
            if calibration_root.parent!=Path('/home/biubiu/nixie-experiments') or calibration_root==h.ROOT:
                raise RuntimeError('Explicit independent calibration root required')
            previous=load(calibration_root/'completion.json');previous_design=load(calibration_root/'design.json')
            if previous.get('phase')!='E2_REVISED_THREE_PROCESS_CALIBRATION' or previous.get('status')!='PASS' or previous.get('formal_gate_status') not in ('PASS','NOT_COVERED') or previous.get('cleanup',{}).get('status')!='PASS':
                raise RuntimeError('Calibration did not pass execution/resource/cleanup; formal scene remains independently checked')
            if previous.get('shmem')!=args.shmem or previous_design.get('worker_sha256')!=WORKER_SHA:
                raise RuntimeError('Calibration SHM/worker identity mismatch')
            for name in ['e2_revised_case.py','e2_formal_audit.py']:
                if previous_design['all_script_sha256'].get(name)!=sha(HERE/name):
                    raise RuntimeError('Calibration controller/auditor differs: '+name)
            if previous_design.get('declaration_sha256')!=sha(HERE/'e2_revised_design.json'):
                raise RuntimeError('Calibration declaration differs')
            recalculated=audit_case(calibration_root,require_shm_only=True)
            allowed_setup_scene_missing={'No unique actual pending A Kernel block/resume covering B reclamation'}
            if recalculated['status'] not in ('PASS','NOT_COVERED') or recalculated['errors'] or not set(recalculated['missing_evidence'])<=allowed_setup_scene_missing:
                raise RuntimeError('Independent setup health/path revalidation failed')
            calibration=dict(path=str(calibration_root),eligibility='SETUP_HEALTH_AND_PATH_ONLY',original_scene_status=recalculated['status'],original_missing_evidence=recalculated['missing_evidence'],file_sha256={name:sha(calibration_root/name) for name in ['completion.json','design.json','formal-gate.json','daemon.trace.log','A/result.json','B/result.json','C/result.json']})
        build=load(g.OLD/'source-dead-admission-fixed/build-manifest.json')
        for name,digest in build['binary_sha256'].items():
            if sha(h.REPO/'target/release'/name)!=digest:
                raise RuntimeError('Build identity differs: '+name)
        if hashlib.sha256(subprocess.check_output(['git','diff','HEAD','--'],cwd=h.REPO)).hexdigest()!=build['source_diff_sha256']:
            raise RuntimeError('Source diff identity differs')
        for name,digest in load(g.OLD/'source-dead-admission-fixed/source-manifest.json')['source_sha256'].items():
            if sha(h.REPO/name)!=digest:
                raise RuntimeError('Source identity differs: '+name)
        gpu=subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],text=True).strip()
        if [x.strip() for x in gpu.split(',')]!=['GPU-0f63e836-56e0-8291-5916-408b84e513b7','621.14']:
            raise RuntimeError('GPU/driver identity differs')
        snapshot=h.ROOT/'scripts-snapshot';snapshot.mkdir()
        for source in list(h.SCRIPTS.glob('*.py'))+[Path(__file__),WORKER,Path(g.__file__),HERE/'e2_formal_audit.py']:
            (snapshot/source.name).write_bytes(source.read_bytes())
        (h.ROOT/'declaration.json').write_bytes((HERE/'e2_revised_design_v2.json').read_bytes())
        design=dict(phase=result['phase'],condition=args.condition,roles=roles,registration_order=roles,
            managed_mib=cap,shmem_mib=int(args.shmem[:-1]),hostmem_mib=256,hostmem_burst_mib=0,max_active=2,quantum_ms=250,
            priority='interactive for all',auto_prefetch=False,requests=100,interval_ns=10_000_000,
            fixed_iterations=1024,mad_operations_per_request=1024*128,trigger_offset_ns=500_000_000,A_mib=8,B_mib=256 if 'B' in roles else 0,C_mib=256,
            build=build,gpu_driver=gpu,monitor=identity(),host_guard_dir=str(g.HOST_GUARD_DIR),
            windows_start_floor_bytes=4096*h.MIB,windows_runtime_floor_bytes=1024*h.MIB,
            wsl_floor_bytes=1536*h.MIB,gpu_floor_bytes=1024*h.MIB,host_query_deadline_seconds=3,
            all_script_sha256={p.name:sha(p) for p in snapshot.iterdir()},formal_repetitions=result['formal_repetitions'],
            formal_repeat=args.repeat,worker_sha256=WORKER_SHA,calibration=calibration,
            declaration_sha256=sha(HERE/'e2_revised_design_v2.json'),frozen_order=declaration['formal_order'],
            controller_version='E2_REVISED_V2_SETUP_SCENE_SPLIT',ownership_rule='Read environ only to authorize a new PID; cached PID/starttime/role/session identity must match double stat/getpgid observations. Accept a missing proc only for its cached matching child with confirmed exit zero. Changed or unknown identity is rejected.',
            cleanup_client_drain_timeout_seconds=3,
            scope='Revised three-process E2 cohort with identical independent C helper/trigger in all controls; a-c is A+C, not A alone. Original strict two-process E2 is not claimed.',
            limitation='Registration/context overhead is physical memory outside managed payload. Device globaltimer is diagnostic only; A performs exactly 1024x128 MADs and verifies the final iteration/checksum. Absent pending launch or full B migration means uncovered, not zero delay.',
            stop_rule='One attempt. First resource, worker, protocol or cleanup failure stops; no retry.')
        h.save_json(h.ROOT/'design.json',design)
        with installed(h.ROOT/'monitor'):
            sample('idle',4096*h.MIB)
            starter=threading.Thread(target=start,daemon=True);starter.start()
            wait_for(start_done.is_set,'daemon_start',30);starter.join()
            if 'error' in started:
                raise RuntimeError(started['error'])
            result['attempted']=1
            result['formal_attempted']=int(args.phase=='formal')
            for role in roles:
                sample('before_'+role)
                argv=[h.NIXIE,'run',h.PYTHON,'-B','-u',str(WORKER),'--root',str(h.ROOT),'--role',role]
                output=(h.ROOT/(role+'.log')).open('w');outputs.append(output)
                child=subprocess.Popen(argv,cwd=h.REPO,env=environment('nixie',False),stdin=subprocess.DEVNULL,
                    stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
                children[role]=child
                with (h.ROOT/'launch-commands.jsonl').open('a') as stream:
                    stream.write(json.dumps(dict(role=role,pid=child.pid,argv=argv,monotonic_ns=time.monotonic_ns()))+'\n')
                wait_for(lambda:(h.ROOT/role/'ready.json').exists(),'ready_'+role)
                ready[role]=load(h.ROOT/role/'ready.json')
                observed_owner=client_ownership(ready[role]['pid'],children,h.ROOT,client_cache)
                if observed_owner['status']!='owned-live' or observed_owner['identity']['role']!=role:
                    raise RuntimeError('Ready worker identity is not live and owned: '+repr(observed_owner))
                h.command(h.ROOT,'priority-'+role,[h.NIXIE,'priority','set','--pid',str(ready[role]['pid']),'interactive'])
            h.save_json(h.ROOT/'ready-identities.json',ready)
            epoch=time.monotonic_ns()+500_000_000
            def publish_arrivals():
                try:
                    events=[(epoch+i*10_000_000,'arrival',i) for i in range(100)]+[(epoch+500_000_000,'trigger',None)]
                    for scheduled,kind,number in sorted(events,key=lambda x:(x[0],x[1])):
                        while time.monotonic_ns()<scheduled:
                            if stop_emitter.wait(min(.001,max(0,(scheduled-time.monotonic_ns())/1e9))):
                                return
                        if stop_emitter.is_set():
                            return
                        value=dict(scheduled_ns=scheduled,emitted_ns=time.monotonic_ns(),request_id=number)
                        destination=h.ROOT/('trigger.json' if kind=='trigger' else f'arrivals/{number:03d}.json')
                        temporary=destination.with_suffix('.tmp');h.save_json(temporary,value);os.replace(temporary,destination)
                except BaseException:
                    started['emitter_error']=traceback.format_exc()
            emitter=threading.Thread(target=publish_arrivals,daemon=True);emitter.start()
            wait_for(lambda:(h.ROOT/'A/measurement-done.json').exists() and (h.ROOT/'C/allocated.json').exists(),'measurement',45)
            emitter.join(timeout=2)
            if emitter.is_alive() or 'emitter_error' in started:
                raise RuntimeError('Arrival publication failed: '+str(started.get('emitter_error')))
            marker('release-C.json')
            wait_for(lambda:children['C'].poll() is not None,'release_C',20)
            marker('release-A.json')
            wait_for(lambda:children['A'].poll() is not None,'release_A',20)
            if 'B' in roles:
                marker('release-B.json')
                wait_for(lambda:children['B'].poll() is not None,'restore_B',30)
            result['exit_codes']={role:child.wait(timeout=2) for role,child in children.items()}
            if any(code!=0 for code in result['exit_codes'].values()):
                raise RuntimeError('A worker exited nonzero: '+repr(result['exit_codes']))
            result['workers']={role:load(h.ROOT/role/'result.json') for role in roles}
            if any(value['status']!='PASS' for value in result['workers'].values()):
                raise RuntimeError('Worker failed')
            result.update(status='PASS',workload_status='PASS')
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc));(h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        stop_emitter.set()
        if emitter:
            emitter.join(timeout=2)
        cleanup=dict(status='FAIL',owned_daemon_pids=sorted(owned))
        try:
            # Signal only process groups created by this controller.
            for child in children.values():
                if child.poll() is None:
                    try:
                        os.killpg(child.pid,signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            for child in children.values():
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=5)
            for output in outputs:
                output.close()
            if starter and starter.is_alive():
                starter.join(timeout=25)
                if starter.is_alive():
                    raise RuntimeError('Daemon starter still live; no unsafe cleanup')
            live=discover()
            if set(h.daemons())-owned:
                raise RuntimeError('Unowned daemon found; left untouched')
            for pid in live:
                trace=h.trace_path(pid)
                if trace:
                    (h.ROOT/'daemon.trace.log').write_bytes(trace.read_bytes())
            if live:
                cleanup['client_drain']=drain_registered_clients(h.ROOT)
                if cleanup['client_drain']['status']!='PASS':
                    raise RuntimeError('Cannot certify zero clients before daemon shutdown: '+cleanup['client_drain']['reason'])
                for pid in live:
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons())&owned:
                    if time.monotonic()>deadline:
                        raise TimeoutError('Owned daemon shutdown')
                    time.sleep(.1)
            if Path('/dev/shm/nixie_shm_buffer').exists():
                raise RuntimeError('SHM name remains')
            cleanup.update(status='PASS',remaining_daemons=h.daemons(),shm_name_exists=False)
        except BaseException as exc:
            cleanup['error']=repr(exc);result['status']='FAIL'
        result['cleanup']=cleanup
        result['verified_client_cache']=list(client_cache.values())
        h.start_daemon=original_start
        result['exit_codes']={role:child.poll() for role,child in children.items()}
        if any(code!=0 for code in result['exit_codes'].values()):
            result['status']='FAIL'
        if result.get('workload_status')=='PASS':
            try:
                backend=backend_gate(h.ROOT);h.save_json(h.ROOT/'backend-order-gate.json',backend)
                legacy=scene(h.ROOT,args.condition,ready);h.save_json(h.ROOT/'legacy-pilot-scene.json',legacy)
                coverage=audit_case(h.ROOT,execution=result,require_shm_only=True)
                h.save_json(h.ROOT/'formal-gate.json',coverage)
                result.update(backend_order_status=backend['status'],scene_status=coverage['status'],formal_gate_status=coverage['status'])
                if not backend['gate_pass'] or coverage['status']=='FAIL':
                    raise RuntimeError('Execution or independent correctness/protocol/resource evidence failed')
                result['formal_completed']=int(args.phase=='formal' and coverage['status']=='PASS')
                # NOT_COVERED remains visible and cannot authorize the next phase.
                # A formal cohort may finish its frozen order only when execution
                # and resource/cleanup gates pass; no replacement of uncovered rows.
            except BaseException as exc:
                result.update(status='FAIL',evidence_error=repr(exc))
                (h.ROOT/'evidence-error.log').write_text(traceback.format_exc())
        h.save_json(h.ROOT/'completion.json',result);h.mirror(h.ROOT)
    print(json.dumps({k:v for k,v in result.items() if k!='workers'}),flush=True)
    return 0 if result['status']=='PASS' else 2


if __name__=='__main__':
    sys.exit(main())
