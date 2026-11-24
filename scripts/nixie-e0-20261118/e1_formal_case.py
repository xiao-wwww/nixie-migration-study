"""One predeclared E1 priority/policy/repeat cell; no reference generation."""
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

sys.path.insert(0,str(Path(__file__).resolve().parent))
import bounded_pair_reuse as b
from run_mixed_capacity import case as original_case

h,g,sha,load=b.h,b.g,b.sha,b.load
WIDTH=8192
SHMEM='512m'
LLM=b.EXPECTED['native-llm']

def verify_reference(label,record,build,environment):
    path=Path(record['path'])
    for name,digest in record['file_sha256'].items():assert sha(path/name)==digest,(label,name)
    meta,source=load(path/'metadata.json'),load(path/'results.json')
    assert source['status']=='PASS' and meta['backend']=='native' and meta['build']==build
    assert meta['current_environment']['driver']==environment['driver']
    assert meta['current_environment']['gpu_uuid']==environment['gpu_uuid']
    assert meta['worker_sha256']==sha(h.SCRIPTS/'capacity_worker.py')
    assert meta['data_manifest']['sha256']==sha(b.APPS/'data-manifest.json')
    if label=='native-llm':
        assert path==LLM and meta['llm_worker_sha256']==sha(h.SCRIPTS/'real_app_worker.py')
        assert meta['model_manifest']['sha256']==sha(b.APPS/'model-manifest.json')
        assert (meta['seed'],meta['requests'],meta['arrival_pattern'],meta['interval_ms'])==(20,48,'burst',4000)
        assert source['llm_exit_code']==0 and source['llm']==load(path/'llm.result.json')
    else:
        assert (meta['width'],meta['steps'],meta['batch'],meta['jobs'])==(WIDTH,32,128,1)
        assert meta['seed']==(20 if label=='native-train20' else 21)
        assert source['exit_codes']=={'train0':0} and source['workers']['train0']==load(path/'train0.result.json')
        assert type(source['sampled_solo_physical_increment_bytes']) is int and source['sampled_solo_physical_increment_bytes']>0
    return source

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--priority',choices=['original','equal'],required=True)
    parser.add_argument('--policy',choices=['hybrid','temporal'],required=True)
    parser.add_argument('--repeat',type=int,choices=[1,2,3],required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--reference-root',type=Path,required=True)
    parser.add_argument('--host-guard-dir',type=Path,required=True)
    a=parser.parse_args();reference_root=a.reference_root.resolve()
    h.ROOT=a.root.resolve();h.MIRROR=g.BASE/'nixie-e0-20261118'/h.ROOT.name
    if h.ROOT.parent!=Path('/home/biubiu/nixie-experiments') or h.ROOT.exists() or h.MIRROR.exists():
        raise RuntimeError('New result root and mirror required')
    if reference_root==h.ROOT:raise RuntimeError('A separate completed reference root is required')
    h.ROOT.mkdir();(h.ROOT/'capacity-runs').mkdir()
    g.HOST_GUARD_DIR=a.host_guard_dir.resolve()
    h.ENV={k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_HOSTMEM_BURST_MIB='0',NIXIE_EXPERIMENT_ROOT=str(h.ROOT))
    owned=set();original_start=h.start_daemon;original_save=h.save_json
    environment={};hostlog=h.ROOT/'host-memory-checks.jsonl'
    result=dict(status='FAIL',phase='E1_FORMAL_W8192_512M',priority=a.priority,policy=a.policy,repeat=a.repeat,width=WIDTH,shmem=SHMEM,
        planned=1,attempted=[],formal_repetitions=1,formal_completed=0)
    refs={}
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
        if path.name=='metadata.json' and path.parent.parent.name in ('capacity-runs','mixed-capacity-runs'):
            data=dict(data,current_environment=environment,wrapper_sha256=sha(__file__),host_guard_log=str(hostlog),
                host_guard_protocol='UNIQUE_NONCE_V3',host_runtime_floor_bytes=1024*h.MIB,
                formal_e1=True,formal_priority=a.priority,formal_repeat=a.repeat,formal_repetitions=1,
                changed_condition='Formal W8192/512m E1; separate from exploratory and W10240/2048m cohorts')
        original_save(path,data)
    def commit():
        result['formal_attempted']=len(result['attempted'])
        result['formal_completed']=int(result['status']=='PASS')
        result['counts']=dict(planned=result['planned'],attempted=len(result['attempted']),
            passed=sum(r.get('status')=='PASS' for r in result['attempted']),
            failed=sum(r.get('status')=='FAIL' for r in result['attempted']),
            unexecuted=result['planned']-len(result['attempted']))
        h.save_json(h.ROOT/'completion.json',result)
    h.start_daemon=start;h.save_json=save
    try:
        if h.daemons():raise RuntimeError('Existing daemon; no process changed')
        build=load(g.OLD/'source-dead-admission-fixed/build-manifest.json')
        for name,digest in build['binary_sha256'].items():assert sha(h.REPO/'target/release'/name)==digest,name
        assert hashlib.sha256(subprocess.check_output(['git','diff','HEAD','--'],cwd=h.REPO)).hexdigest()==build['source_diff_sha256']
        for name,digest in load(g.OLD/'source-dead-admission-fixed/source-manifest.json')['source_sha256'].items():assert sha(h.REPO/name)==digest,name
        gpu=subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],text=True).strip()
        device_uuid,driver=[x.strip() for x in gpu.split(',')]
        assert driver=='621.14' and device_uuid=='GPU-0f63e836-56e0-8291-5916-408b84e513b7'
        environment.update(driver=driver,gpu_uuid=device_uuid,binary_sha256=build['binary_sha256'],source_diff_sha256=build['source_diff_sha256'])
        model,data=load(b.APPS/'model-manifest.json'),load(b.APPS/'data-manifest.json')
        for asset in model['assets']:assert sha(Path(model['model_dir'])/asset['file'])==asset['sha256']
        for asset in data['files']:assert sha(b.APPS/'data/mnist'/asset['file'])==asset['sha256']
        old_ledger=load(b.REF_ROOT/'explicit-native-references.json')
        refs={'native-llm':old_ledger['native-llm']}
        verify_reference('native-llm',refs['native-llm'],build,environment)
        completed=load(reference_root/'completion.json')
        assert completed['status']==completed['cleanup']['status']=='PASS'
        assert (completed['stage'],completed['width'],completed['shmem'])==('references',WIDTH,SHMEM)
        refs=load(reference_root/'explicit-native-references.json')
        assert set(refs)=={'native-train20','native-train21','native-llm'}
        assert refs['native-llm']==old_ledger['native-llm']
        for label in ['native-train20','native-train21']:
            assert Path(refs[label]['path']).parent==reference_root/'capacity-runs'
            verify_reference(label,refs[label],build,environment)
        h.save_json(h.ROOT/'build-manifest.json',build)
        h.save_json(h.ROOT/'explicit-native-references.json',refs)
        design=dict(phase=result['phase'],priority_condition=a.priority,policy=a.policy,repeat=a.repeat,formal_repetitions=1,matrix_planned=12,width=WIDTH,training_steps=32,batch=128,seeds=[20,21],
            shmem=SHMEM,managed_mib=4096,hostmem_mib=256,hostmem_burst_mib=0,quantum_ms=250,
            requests=48,tokens_per_request=16,arrivals=b.arrival_design(48,'burst',4000),
            priority_intent=dict(llm='interactive',train0='batch' if a.priority=='original' else 'interactive',train1='batch' if a.priority=='original' else 'interactive'),
            environment=environment,monitor=b.identity(),
            reference_root=str(reference_root),reference_seed_map={'20':'native-train20','21':'native-train21'},
            reused_foreground_reference=refs['native-llm'],wrapper_sha256=sha(__file__),host_guard_helper_sha256=sha(g.__file__),pair_helper_sha256=sha(b.__file__),
            host_guard=dict(directory=str(g.HOST_GUARD_DIR),protocol='UNIQUE_NONCE_V3',deadline_seconds=3,
                stage_start_floor_bytes=4096*h.MIB,runtime_floor_bytes=1024*h.MIB),
            scope='One of 12 new independent E1 priority/policy cells; fixed seeds20/21, instrumentation retained. Not stable service-tail performance or GPU concurrency evidence.',
            stop_rule='One requested cell only; stop on source/reference/protocol/backend/resource/cleanup failure. Missing joint-window coverage alone is retained and does not fail the cell or block other cells. No retry.')
        snapshot=h.ROOT/'scripts-snapshot';snapshot.mkdir()
        script_hashes={}
        for script in list(h.SCRIPTS.glob('*.py'))+[Path(g.__file__),Path(b.__file__),Path(__file__)]:
            (snapshot/script.name).write_bytes(script.read_bytes());script_hashes[script.name]=sha(script)
        design['all_script_sha256']=script_hashes
        design['runner_selected']='run_mixed_capacity.py' if a.priority=='original' else 'run_mixed_equal_priority.py'
        for name in ['model-manifest.json','data-manifest.json']:
            (h.ROOT/name).write_bytes((b.APPS/name).read_bytes())
        h.save_json(h.ROOT/'source-manifest.json',load(g.OLD/'source-dead-admission-fixed/source-manifest.json'))
        h.save_json(h.ROOT/'design.json',design);commit()
        g.host_observation(4096*h.MIB,hostlog)
        with b.installed(h.ROOT/'monitor'):
            original_resources=h.resources
            def resources():
                value=original_resources();host=g.host_observation(1024*h.MIB,hostlog)
                return dict(value,windows_host_available_bytes=host['available_bytes'])
            h.resources=resources
            try:
                h.resources()
                b.start_bounded(4096,2 if a.policy=='hybrid' else 1,250,SHMEM)
                demand=max(load(Path(refs[label]['path'])/'results.json')['sampled_solo_physical_increment_bytes'] for label in ['native-train20','native-train21'])
                row=dict(priority=a.priority,policy=a.policy,repeat=a.repeat,status='RUNNING');result['attempted'].append(row);commit()
                runner=original_case if a.priority=='original' else b.case
                folder,source=runner(a.policy,width=WIDTH,steps=32,requests=48,seed=20,
                    arrival_pattern='burst',interval_ms=4000,solo_increment=demand)
                row.update(path=str(folder),source_status=source['status'])
                assert load(folder/'metadata.json')['priority_intent']==design['priority_intent'],'Actual runner priority metadata mismatch'
                if source['status']!='PASS':raise RuntimeError('Mixed source failed/refused: '+repr(source.get('errors',source.get('reason'))))
                commands=[json.loads(line) for line in (folder/'commands.jsonl').read_text().splitlines()]
                priorities={}
                for job in ['llm','train0','train1']:
                    pid=source['llm']['pid'] if job=='llm' else source['workers'][job]['pid']
                    expected=[h.NIXIE,'priority','set','--pid',str(pid),design['priority_intent'][job]]
                    matches=[command for command in commands if command.get('argv')==expected and command.get('exit_code')==0]
                    priorities[job]=dict(pid=pid,requested=design['priority_intent'][job],successful_matching_commands=len(matches))
                h.save_json(folder/'priority-command-check.json',priorities)
                assert all(row['successful_matching_commands']>0 for row in priorities.values()),priorities
                validation=b.validate(folder,reference_root/'capacity-runs',b.REF_ROOT/'mixed-capacity-runs')
                h.save_json(folder/'independent-mixed-validation.json',validation)
                for label,record in refs.items():verify_reference(label,record,build,environment)
                assert validation['foreground']['reference_paths']==[str(LLM)]
                for job,label in [('train0','native-train20'),('train1','native-train21')]:assert validation['training'][job]['reference_paths']==[refs[label]['path']]
                assert not validation['errors'],validation['errors']
                assert set(validation['missing_evidence'])<=g.ALLOWED_SCENE_MISSING,validation['missing_evidence']
                assert validation['status'] in ('PASS','INCONCLUSIVE')
                backend=b.backend_gate(folder);h.save_json(folder/'backend-order-gate.json',backend);assert backend['gate_pass'],backend
                window=g.scene_window(folder,validation);h.save_json(folder/'scene-window.json',window)
                row.update(status='PASS',numerical_protocol_status='PASS',validation_status=validation['status'],
                    backend_order_status=backend['status'],scene_status=window['status'])
                result.update(status='PASS',formal_completed=1)
            finally:h.resources=original_resources
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc));(h.ROOT/'error.log').write_text(traceback.format_exc())
        if result['attempted'] and result['attempted'][-1]['status']=='RUNNING':result['attempted'][-1]['status']='FAIL'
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
                while set(h.daemons())&owned:
                    if time.monotonic()>deadline:raise TimeoutError('Owned daemon shutdown timeout')
                    time.sleep(.1)
            assert not Path('/dev/shm/nixie_shm_buffer').exists(),'Shared-memory name remains'
            cleanup.update(status='PASS',remaining_daemons=h.daemons(),shm_name_exists=False)
        except BaseException as exc:cleanup['error']=repr(exc);result['status']='FAIL'
        result['cleanup']=cleanup
        for row in result['attempted']:
            if not row.get('path'):continue
            trace=Path(row['path'])/'daemon.trace.log'
            if trace.exists():
                events,malformed=b.rows(trace);traffic=defaultdict(lambda:dict(operations=0,bytes=0))
                for event in events:
                    if event.get('event_type')=='migration_end' and event.get('success') is True:
                        layer=str(event.get('source'))+'->'+str(event.get('destination'))
                        traffic[layer]['operations']+=1;traffic[layer]['bytes']+=event.get('bytes',0)
                layers=dict(by_direction=dict(traffic),malformed_lines=malformed,scope='Cumulative successful traffic by memory layer, not unique state size.')
                h.save_json(Path(row['path'])/'migration-layer-summary.json',layers);row['migration_layers']=layers
        commit();h.mirror(h.ROOT);print('E1_FORMAL_CASE_COMPLETE '+json.dumps(result),flush=True)
    return 0 if result['status']=='PASS' else 1

if __name__=='__main__':raise SystemExit(main())
