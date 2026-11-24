"""Bounded, single-process Native E5 reference and individual footprint run.

No Nixie daemon is started. A successful process still needs the independent
E5 numerical/provenance audit before becoming an eligible reference.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'nixie-e0-20261118'))
import bounded_e1_v3 as g
from run_cublas import APPS,PY,environment
from monitor_cohort_v2 import installed,identity
h=g.h

def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def process_identity(pid):
    proc=Path('/proc')/str(pid)
    tail=(proc/'stat').read_text().rsplit(')',1)[1].split()
    return dict(pid=pid,starttime_ticks=int(tail[19]),pgid=int(tail[2]))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--host-guard-dir',type=Path,required=True)
    p.add_argument('--role',choices=('A','B','C'),required=True)
    p.add_argument('--width',type=int,choices=(1024,2048,4096,6144,8192),default=4096)
    p.add_argument('--repeat',type=int,choices=(1,2,3),default=1)
    p.add_argument('--arrival',choices=('steady','burst'),default='steady')
    p.add_argument('--worker',type=Path,default=HERE/'e5_app_worker_v3.py')
    args=p.parse_args()
    root=args.root.resolve();mirror=HERE/root.name;worker=args.worker.resolve()
    if root.parent!=Path('/home/biubiu/nixie-experiments') or not root.name.startswith('e5-native-') or root.exists() or mirror.exists():
        raise RuntimeError('Fresh explicitly named E5 native root and mirror required')
    if h.daemons():raise RuntimeError('Existing daemon left untouched; Native E5 reference not started')
    h.ROOT=root;h.MIRROR=mirror;g.HOST_GUARD_DIR=args.host_guard_dir.resolve()
    if not all((g.HOST_GUARD_DIR/n).is_dir() for n in ('requests','responses')):raise RuntimeError('Live nonce monitor required')
    if (g.HOST_GUARD_DIR/'stop').exists():raise RuntimeError('Host monitor is stopped')
    root.mkdir();(root/'arrivals').mkdir();(root/'scripts-snapshot').mkdir()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_') and k!='LD_PRELOAD'}
    session=uuid.uuid4().hex;seeds=dict(A=19+args.repeat,B=19+args.repeat,C=119+args.repeat)
    offsets=[i*1_000_000_000 if args.arrival=='steady' else (i//4)*4_000_000_000 for i in range(48)]
    helpers={name:h.SCRIPTS/name for name in ('monitor_cohort_v2.py','nvml_persistent_probe.py','nvml_memory_probe.py','launcher.py','sampler.py')}
    helpers['bounded_e1_v3.py']=Path(g.__file__)
    design=dict(schema='e5-native-reference-v1',cohort='correctness_instrumented_v1',phase='native_reference_and_individual_calibration',
        session_id=session,role=args.role,backend='native',seeds=seeds,repeat=args.repeat,
        A=dict(requests=48,tokens_per_request=16,arrival=args.arrival,arrival_offsets_ns=offsets),
        training=dict(width=args.width,batch=128,steps=64,B_warmup_steps=1,hash_chunk_mib=8,evaluation_samples=2048,
            counting='B total64=1 pre-epoch+63 after release; C total64 after arrival; not 64 measured B steps'),
        host_guard_dir=str(g.HOST_GUARD_DIR),monitor_identity=identity(),
        script_sha256=dict(controller=sha(__file__),worker=sha(worker),host_guard_helper=sha(g.__file__)),
        script_files=dict(controller=Path(__file__).name,worker=worker.name,host_guard_helper=Path(g.__file__).name),
        helper_sha256={name:sha(path) for name,path in helpers.items()},
        assets=dict(root=str(APPS),model_manifest_sha256=sha(APPS/'model-manifest.json'),data_manifest_sha256=sha(APPS/'data-manifest.json')),
        floors=dict(windows_start=4*1024**3,windows_runtime=1024**3,wsl=1536*1024**2,gpu=1024**3),
        reference_scope='Numerical outputs and individual Native Torch memory footprint only; no migration, no E5 formal scene or performance comparison.')
    (root/'design.json').write_text(json.dumps(design,indent=2)+'\n')
    shutil.copy2(worker,root/'scripts-snapshot'/worker.name);shutil.copy2(__file__,root/'scripts-snapshot'/Path(__file__).name)
    for name,path in helpers.items():shutil.copy2(path,root/'scripts-snapshot'/name)
    child=None;output=None;owned=None;publisher=None;stop_publisher=threading.Event();publisher_error=[];allowed_exit=False
    result=dict(schema='e5-native-completion-v1',status='FAIL',role=args.role,repeat=args.repeat,seed=seeds[args.role],
        formal_cases=0,independent_reference_eligible=False,design_sha256=sha(root/'design.json'),cleanup=dict(status='NOT_STARTED'))
    def write(path,**values):
        row=dict(session_id=session,monotonic_ns=time.monotonic_ns(),**values)
        temporary=path.with_suffix(path.suffix+'.tmp')
        temporary.write_text(json.dumps(row,indent=2)+'\n');os.replace(temporary,path);return row
    def sample(phase,floor=1024**3):
        row=dict(phase=phase,start_ns=time.monotonic_ns())
        try:
            row['windows']=g.host_observation(floor,root/'host-memory-checks.jsonl');row['resources']=h.resources()
            if row['resources']['mem_available_bytes']<1536*1024**2 or row['resources']['gpu_free_bytes']<1024**3:raise RuntimeError('Resource floor')
            row['ownership_scope']='resource_only_after_authorized_exit' if allowed_exit else 'strict_live_native_process'
            if child and child.poll() is None and not allowed_exit:
                observed=process_identity(child.pid)
                if observed!=owned:raise RuntimeError('Native worker PID/starttime/process group changed')
                row['worker_identity']=observed
            row['status']='PASS'
        except BaseException as exc:row.update(status='FAIL',error=repr(exc));raise
        finally:
            row['end_ns']=time.monotonic_ns()
            with (root/'resource-samples.jsonl').open('a') as log:log.write(json.dumps(row)+'\n')
    def wait_for(predicate,phase,seconds=150):
        deadline=time.monotonic()+seconds
        while not predicate():
            sample(phase)
            if publisher_error:raise RuntimeError('Arrival publisher failed: '+repr(publisher_error))
            if child and child.poll() is not None and not allowed_exit:raise RuntimeError('Worker exited before authorized finish barrier')
            if time.monotonic()>deadline:raise TimeoutError(phase)
            time.sleep(.025)
    def wait_clock(target,phase):wait_for(lambda:time.monotonic_ns()>=target,phase,10)
    try:
        with installed(root/'monitor'):
            sample('fresh_native_start',4*1024**3)
            env=environment('native');env['PYTHONDONTWRITEBYTECODE']='1'
            argv=[PY,'-B','-u',str(worker),'--root',str(root),'--assets',str(APPS),'--role',args.role,'--backend','native','--max-seconds','300']
            output=(root/(args.role+'.log')).open('x');child=subprocess.Popen(argv,cwd=root,env=env,stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
            owned=process_identity(child.pid)
            write(root/'launch.json',argv=argv,identity=owned,env_nixie_keys=sorted(k for k in env if k.startswith('NIXIE_')),
                environment={k:env.get(k) for k in ('LD_PRELOAD','CUBLAS_WORKSPACE_CONFIG','HF_HUB_OFFLINE','TRANSFORMERS_OFFLINE','OMP_NUM_THREADS','OPENBLAS_NUM_THREADS')})
            folder=root/args.role
            wait_for(lambda:(folder/'cpu-ready.json').exists(),'cpu_preload')
            ready=load(folder/'cpu-ready.json')
            if ready['pid']!=owned['pid'] or ready['starttime_ticks']!=owned['starttime_ticks'] or ready['role']!=args.role or ready['session_id']!=session or ready['cuda_initialized'] is not False:
                raise RuntimeError('CPU readiness/identity mismatch')
            if args.role=='C':
                epoch=time.monotonic_ns()+500_000_000
                write(root/'measure-go.json',epoch_ns=epoch)
                wait_clock(epoch,'before_C_arrival')
                write(root/'C-arrival.json',scheduled_ns=epoch,emitted_ns=time.monotonic_ns())
            write(root/(args.role+'.gpu-allow.json'),role=args.role,allow=True)
            wait_for(lambda:(folder/'ready.json').exists(),'gpu_initialization_and_warmup')
            sample('fully_ready')
            if args.role!='C':
                epoch=time.monotonic_ns()+1_000_000_000
                write(root/'measure-go.json',epoch_ns=epoch)
            if args.role=='A':
                def publish():
                    try:
                        for index,offset in enumerate(offsets):
                            target=epoch+offset
                            while time.monotonic_ns()<target:
                                if stop_publisher.wait(min(.001,max(0,(target-time.monotonic_ns())/1e9))):return
                            write(root/'arrivals'/f'{index:04d}.json',request_id=index,prompt_id=index%4,scheduled_ns=target,emitted_ns=time.monotonic_ns())
                    except BaseException:publisher_error.append(traceback.format_exc())
                publisher=threading.Thread(target=publish,daemon=True);publisher.start()
            elif args.role=='B':
                wait_clock(epoch,'before_B_work_release');write(root/'B.work-allow.json',role='B',allow=True,reason='Native matched checkpoint lifecycle; no migration')
            wait_for(lambda:(folder/'finish-ready.json').exists(),'application_work_and_validation',150)
            finish=load(folder/'finish-ready.json')
            if finish['pid']!=owned['pid'] or finish['starttime_ticks']!=owned['starttime_ticks'] or finish['session_id']!=session or finish['status']!='PASS':raise RuntimeError('Finish barrier mismatch')
            computation=load(folder/'computation-result.json')
            if computation['status']!='PASS':raise RuntimeError('Application computation failed')
            if args.role=='A' and computation['completed_requests']!=48:raise RuntimeError('A request count')
            if args.role!='A' and (computation['steps']!=64 or computation['effective_samples']!=8192):raise RuntimeError('Training work count')
            sample('certified_finish_barrier')
            write(root/(args.role+'.exit-allow.json'),role=args.role,allow=True);allowed_exit=True
            wait_for(lambda:child.poll() is not None,'authorized_exit_resource_only',30)
            child_exit_observed_ns=time.monotonic_ns();child.wait();child_reaped_observed_ns=time.monotonic_ns()
            if child.returncode!=0:raise RuntimeError('Native worker failed during authorized exit')
            write(root/'exit-receipt.json',role=args.role,identity=owned,exit_code=child.returncode,
                child_exit_observed_ns=child_exit_observed_ns,child_reaped_observed_ns=child_reaped_observed_ns,
                scope='Host observation after successful poll/wait; not the exact kernel process-exit timestamp')
            sample('after_native_exit')
            result.update(status='PASS_EXECUTION_PENDING_INDEPENDENT_AUDIT',exit_code=child.returncode,worker_identity=owned,
                computation_result_sha256=sha(folder/'computation-result.json'),final_result_sha256=sha(folder/'result.json'),
                epoch_ns=epoch,worker_sha256=sha(worker),child_exit_observed_ns=child_exit_observed_ns,
                child_reaped_observed_ns=child_reaped_observed_ns,
                cleanup=dict(status='PASS',worker_exited=True,owned_process_remaining=False,no_daemon_started=True))
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc),traceback=traceback.format_exc())
    finally:
        stop_publisher.set()
        if publisher:publisher.join(timeout=3)
        if child and child.poll() is None:
            try:
                if process_identity(child.pid)!=owned:raise RuntimeError('Cleanup ownership changed; process left untouched')
                write(root/'stop',reason='Native case cancellation')
                os.killpg(owned['pgid'],signal.SIGTERM)
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:os.killpg(owned['pgid'],signal.SIGKILL);child.wait(timeout=5)
                result['cleanup']=dict(status='PASS',worker_exited=True,owned_process_remaining=False,no_daemon_started=True,cancelled=True)
            except BaseException as exc:result['cleanup']=dict(status='FAIL',error=repr(exc))
        if child is None:result['cleanup']=dict(status='PASS',no_worker_started=True,no_daemon_started=True)
        if publisher and publisher.is_alive():result['cleanup']=dict(status='FAIL',error='Arrival publisher did not stop')
        if output:output.close()
        if sha(worker)!=design['script_sha256']['worker']:result.update(status='FAIL',error='Worker source changed during Native run')
        (root/'completion.json').write_text(json.dumps(result,indent=2)+'\n');h.mirror(root)
    print(json.dumps(dict(root=str(root),mirror=str(mirror),**result),indent=2))
    return 0 if result['status']=='PASS_EXECUTION_PENDING_INDEPENDENT_AUDIT' else 1

if __name__=='__main__':raise SystemExit(main())
