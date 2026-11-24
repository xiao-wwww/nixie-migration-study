"""One reduced-SHM E1 policy; reuse only the three explicit current-driver refs."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import traceback

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import bounded_e1_v3 as g
from run_capacity_hostfix_gates import start_bounded
from run_cublas import APPS
from run_mixed_equal_priority import case, arrival_design
from monitor_cohort_v2 import installed, identity
from validate_mixed_capacity import validate
from backend_order_gate import run as backend_gate
from validate_backend_order import rows
h=g.h
REF_ROOT=Path('/home/biubiu/nixie-experiments/resume-20261118-e1-03')
EXPECTED={
    'native-train20':REF_ROOT/'capacity-runs/20261118-003257-322419-solo-w10240-s20-n1',
    'native-train21':REF_ROOT/'capacity-runs/20261118-003317-235380-solo-w10240-s21-n1',
    'native-llm':REF_ROOT/'mixed-capacity-runs/20261118-003328-894297-native-llm-solo-w10240-s20-n0'}
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text())

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--policy',choices=['hybrid','temporal'],required=True)
    p.add_argument('--shmem',choices=['512m','2048m'],default='512m')
    p.add_argument('--host-guard-dir',type=Path,required=True)
    p.add_argument('--calibration',type=Path,default=Path('/home/biubiu/nixie-experiments/resume-20261118-memory-02/completion.json'))
    a=p.parse_args()
    h.ROOT=a.root.resolve();h.MIRROR=g.BASE/'nixie-e0-20261118'/h.ROOT.name
    if h.ROOT.parent!=Path('/home/biubiu/nixie-experiments') or h.ROOT.exists() or h.MIRROR.exists():
        raise RuntimeError('New root and mirror required')
    h.ROOT.mkdir();g.HOST_GUARD_DIR=a.host_guard_dir.resolve()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_HOSTMEM_BURST_MIB='0',NIXIE_EXPERIMENT_ROOT=str(h.ROOT))
    owned=set();original_start=h.start_daemon;original_save=h.save_json
    hostlog=h.ROOT/'host-memory-checks.jsonl'; environment={}
    result=dict(status='FAIL',phase='E1_REDUCED_SHM_SINGLE_POLICY',policy=a.policy,shmem=a.shmem,
                planned=1,attempted=0,completed=0,new_native_runs=0,formal_repetitions=0)
    def discover():
        for pid in h.daemons():
            proc=Path('/proc')/str(pid)
            try:
                if (proc/'fd/1').resolve().is_relative_to(h.ROOT/'daemons') and (proc/'exe').resolve()==Path(h.NIXIE).resolve():owned.add(pid)
            except OSError:pass
        return set(h.daemons()) & owned
    def start(*args,**kw):
        if set(h.daemons())-owned:raise RuntimeError('Unowned daemon; left untouched')
        try:return original_start(*args,**kw)
        finally:discover()
    def save(path,data):
        path=Path(path)
        if path.name=='metadata.json' and path.parent.parent.name=='mixed-capacity-runs':
            data=dict(data,current_environment=environment,explicit_reference_ledger=str(REF_ROOT/'explicit-native-references.json'),
                wrapper_sha256=sha(__file__),host_guard_log=str(hostlog),host_guard_protocol='UNIQUE_NONCE_V3',
                host_runtime_floor_bytes=1024*h.MIB,host_start_floor_bytes=4096*h.MIB,
                changed_condition='Reduced SHM; not equivalent to historical 2048m cohorts')
        original_save(path,data)
    h.start_daemon=start;h.save_json=save
    try:
        if h.daemons():raise RuntimeError('Existing daemon; no process changed')
        calibration=load(a.calibration)
        assert calibration['status']==calibration['cleanup']['status']=='PASS'
        assert calibration['shmem']==a.shmem and calibration['numerical_status']=='PASS'
        refs=load(REF_ROOT/'explicit-native-references.json')
        assert set(refs)==set(EXPECTED)
        build=load(g.OLD/'source-dead-admission-fixed/build-manifest.json')
        for name,digest in build['binary_sha256'].items():assert sha(h.REPO/'target/release'/name)==digest,name
        assert hashlib.sha256(subprocess.check_output(['git','diff','HEAD','--'],cwd=h.REPO)).hexdigest()==build['source_diff_sha256']
        for name,digest in load(g.OLD/'source-dead-admission-fixed/source-manifest.json')['source_sha256'].items():assert sha(h.REPO/name)==digest,name
        gpu=subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],text=True).strip()
        device_uuid,driver=[s.strip() for s in gpu.split(',')]
        assert driver=='621.14' and device_uuid=='GPU-0f63e836-56e0-8291-5916-408b84e513b7'
        demands=[]
        for label,path in EXPECTED.items():
            assert Path(refs[label]['path'])==path
            for name,digest in refs[label]['file_sha256'].items():assert sha(path/name)==digest,(label,name)
            meta=load(path/'metadata.json');rr=load(path/'results.json')
            assert rr['status']=='PASS' and meta['backend']=='native' and meta['build']==build
            assert meta['current_environment']['driver']==driver and meta['current_environment']['gpu_uuid']==device_uuid
            assert meta['worker_sha256']==sha(h.SCRIPTS/'capacity_worker.py')
            assert meta['data_manifest']['sha256']==sha(APPS/'data-manifest.json')
            if label=='native-llm':
                assert meta['llm_worker_sha256']==sha(h.SCRIPTS/'real_app_worker.py')
                assert meta['model_manifest']['sha256']==sha(APPS/'model-manifest.json')
                assert meta['seed']==20 and meta['requests']==48 and meta['arrival_pattern']=='burst' and meta['interval_ms']==4000
                assert rr['llm_exit_code']==0 and load(path/'llm.result.json')==rr['llm']
            else:
                assert (meta['width'],meta['steps'],meta['batch'],meta['jobs'])==(10240,32,128,1)
                assert meta['seed']==(20 if label=='native-train20' else 21) and rr['exit_codes']=={'train0':0}
                assert load(path/'train0.result.json')==rr['workers']['train0']
                demands.append(rr['sampled_solo_physical_increment_bytes'])
        model=load(APPS/'model-manifest.json');data=load(APPS/'data-manifest.json')
        for asset in model['assets']:assert sha(Path(model['model_dir'])/asset['file'])==asset['sha256']
        for asset in data['files']:assert sha(APPS/'data/mnist'/asset['file'])==asset['sha256']
        assert all(type(x)is int and x>0 for x in demands)
        environment.update(driver=driver,gpu_uuid=device_uuid,binary_sha256=build['binary_sha256'],
            source_diff_sha256=build['source_diff_sha256'],model_manifest_sha256=sha(APPS/'model-manifest.json'),
            data_manifest_sha256=sha(APPS/'data-manifest.json'))
        h.save_json(h.ROOT/'build-manifest.json',build)
        h.save_json(h.ROOT/'explicit-native-references.json',refs)
        design=dict(phase=result['phase'],policy=a.policy,shmem=a.shmem,managed_mib=4096,hostmem_mib=256,
            hostmem_burst_mib=0,max_active=2 if a.policy=='hybrid' else 1,quantum_ms=250,
            width=10240,training_steps=32,seeds=[20,21],requests=48,tokens_per_request=16,
            arrivals=arrival_design(48,'burst',4000),priority='interactive for all jobs',
            environment=environment,calibration=dict(path=str(a.calibration),sha256=sha(a.calibration)),
            explicit_references=refs,native_demand_bytes=max(demands),monitor=identity(),
            host_guard=dict(directory=str(g.HOST_GUARD_DIR),protocol='UNIQUE_NONCE_V3',deadline_seconds=3,
                starting_floor_bytes=4096*h.MIB,runtime_floor_bytes=1024*h.MIB),
            wrapper_sha256=sha(__file__),guard_helper_sha256=sha(g.__file__),
            scope='New reduced-SHM feasibility condition; single policy, not formal performance or equivalent 2048m condition.',
            migration_rule='Report all successful migration bytes by source/destination. SHM/hostmem/storage paths are not conflated.',
            stop_rule='First source/reference/resource/protocol/backend/cleanup error stops. No retries; missing common-window coverage recorded separately.')
        h.save_json(h.ROOT/'design.json',design);(h.ROOT/'bounded_pair_reuse.py').write_bytes(Path(__file__).read_bytes())
        g.host_observation(4096*h.MIB,hostlog)
        with installed(h.ROOT/'monitor'):
            original_resources=h.resources
            def resources():
                value=original_resources();host=g.host_observation(1024*h.MIB,hostlog)
                return dict(value,windows_host_available_bytes=host['available_bytes'])
            h.resources=resources
            try:
                h.resources();start_bounded(4096,2 if a.policy=='hybrid' else 1,250,a.shmem)
                result['attempted']=1;h.save_json(h.ROOT/'completion.json',result)
                folder,source=case(a.policy,width=10240,steps=32,requests=48,seed=20,
                    arrival_pattern='burst',interval_ms=4000,solo_increment=max(demands))
                result.update(path=str(folder),source_status=source['status'])
                if source['status']!='PASS':raise RuntimeError('Source failed/refused: '+repr(source.get('errors',source.get('reason'))))
                validation=validate(folder,REF_ROOT/'capacity-runs',REF_ROOT/'mixed-capacity-runs')
                h.save_json(folder/'independent-mixed-validation.json',validation)
                for label,path in EXPECTED.items():
                    for name,digest in refs[label]['file_sha256'].items():assert sha(path/name)==digest,'Reference changed'
                assert validation['foreground']['reference_paths']==[str(EXPECTED['native-llm'])]
                for job,label in [('train0','native-train20'),('train1','native-train21')]:assert validation['training'][job]['reference_paths']==[str(EXPECTED[label])]
                assert not validation['errors'],validation['errors']
                assert set(validation['missing_evidence'])<=g.ALLOWED_SCENE_MISSING,validation['missing_evidence']
                assert validation['status'] in ('PASS','INCONCLUSIVE')
                backend=backend_gate(folder);h.save_json(folder/'backend-order-gate.json',backend)
                assert backend['gate_pass'],backend
                window=g.scene_window(folder,validation);h.save_json(folder/'scene-window.json',window)
                result.update(status='PASS',completed=1,numerical_protocol_status='PASS',
                    validation_status=validation['status'],backend_order_status=backend['status'],scene_status=window['status'])
            finally:h.resources=original_resources
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc));(h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        cleanup=dict(status='FAIL',owned_daemon_pids=sorted(owned))
        try:
            live=discover()
            if set(h.daemons())-owned:raise RuntimeError('Unowned daemon; left untouched')
            if live:
                rc,text=h.command(h.ROOT,'final-clients',[h.NIXIE,'status','process','--json'],required=False)
                if rc or json.loads(text):raise RuntimeError('Cannot certify zero clients before shutdown')
                for pid in live:
                    trace=h.trace_path(pid)
                    if trace and trace.is_file():(h.ROOT/'complete-daemon.trace.log').write_bytes(trace.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons()) & owned:
                    if time.monotonic()>deadline:raise TimeoutError('Owned daemon shutdown timeout')
                    time.sleep(.1)
            assert not Path('/dev/shm/nixie_shm_buffer').exists(),'Shared-memory name remains'
            cleanup.update(status='PASS',remaining_daemons=h.daemons(),shm_name_exists=False)
        except BaseException as exc:cleanup['error']=repr(exc);result['status']='FAIL'
        result['cleanup']=cleanup
        if result.get('path'):
            trace=Path(result['path'])/'daemon.trace.log'
            if trace.exists():
                events,malformed=rows(trace);transfers=defaultdict(lambda:dict(operations=0,bytes=0))
                for event in events:
                    if event.get('event_type')=='migration_end' and event.get('success') is True:
                        pair=str(event.get('source'))+'->'+str(event.get('destination'))
                        transfers[pair]['operations']+=1;transfers[pair]['bytes']+=event.get('bytes',0)
                layers=dict(by_direction=dict(transfers),malformed_lines=malformed,
                    scope='Successful logged copy traffic by memory layer; cumulative bytes, not unique state size or capacity benefit.')
                h.save_json(Path(result['path'])/'migration-layer-summary.json',layers)
                result['migration_layers']=layers
        h.save_json(h.ROOT/'completion.json',result);h.mirror(h.ROOT)
        print('PAIR_REUSE_COMPLETE '+json.dumps(result),flush=True)
    return 0 if result['status']=='PASS' else 1

if __name__=='__main__':raise SystemExit(main())
