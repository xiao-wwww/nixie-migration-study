"""One daemon plus one Pythia request: host-memory calibration, no training."""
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bounded_e1_v3 as guard
from run_capacity_hostfix_gates import start_bounded
from run_cublas import APPS, PY, environment
from monitor_cohort_v2 import installed, identity
from backend_order_gate import run as backend_gate
from validate_cublas_trace import validate as validate_calls

h = guard.h
BASE = guard.BASE
REFERENCE = Path('/home/biubiu/nixie-experiments/resume-20261118-e1-03/mixed-capacity-runs/20261118-003328-894297-native-llm-solo-w10240-s20-n0')

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def proc_memory(pid):
    proc = Path('/proc')/str(pid)
    out = dict(pid=pid, exists=proc.exists())
    for name in ['smaps_rollup', 'status', 'statm']:
        try:
            out[name] = (proc/name).read_text()
        except OSError as exc:
            out[name+'_error'] = repr(exc)
    values = {}
    for line in out.get('smaps_rollup', '').splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit() and parts[2] == 'kB':
            values[parts[0].rstrip(':')] = int(parts[1])*1024
    out['rollup_bytes'] = values
    return out

def descendants(pid):
    found = {pid}
    pending = [pid]
    while pending:
        parent = pending.pop()
        try:
            children = (Path('/proc')/str(parent)/'task'/str(parent)/'children').read_text().split()
        except OSError:
            continue
        for child in map(int, children):
            if child not in found:
                found.add(child); pending.append(child)
    return sorted(found)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--shmem', choices=['2048m','512m'], default='2048m')
    parser.add_argument('--host-guard-dir', type=Path, required=True)
    args = parser.parse_args()
    h.ROOT = args.root.resolve()
    if h.ROOT.parent != Path('/home/biubiu/nixie-experiments') or h.ROOT.exists():
        raise RuntimeError('A new root under nixie-experiments is required')
    h.MIRROR = BASE/'nixie-e0-20261118'/h.ROOT.name
    if h.MIRROR.exists():
        raise RuntimeError('Mirror must be new')
    guard.HOST_GUARD_DIR = args.host_guard_dir.resolve()
    if not all((guard.HOST_GUARD_DIR/n).is_dir() for n in ['requests','responses']):
        raise RuntimeError('Unique-nonce Windows host monitor must already be running')
    h.ROOT.mkdir()
    h.ENV = {k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1',NIXIE_HOSTMEM_BURST_MIB='0',NIXIE_EXPERIMENT_ROOT=str(h.ROOT))
    owned = set(); child = None; output = None; starter = None; config = None
    start_result = {}; start_done = threading.Event(); samples = []
    host_log = h.ROOT/'host-memory-checks.jsonl'
    result = dict(status='FAIL',phase='HOST_MEMORY_DAEMON_LLM_CALIBRATION',planned_llm_cases=1,
                  workload_started=False,training_jobs=0,requests=1,shmem=args.shmem)
    def discover_owned_daemons():
        for pid in h.daemons():
            proc = Path('/proc')/str(pid)
            try:
                if (proc/'fd/1').resolve().is_relative_to(h.ROOT/'daemons') and (proc/'exe').resolve() == Path(h.NIXIE).resolve():
                    owned.add(pid)
            except OSError:
                pass
        return sorted(owned & set(h.daemons()))
    def sample(phase, host_floor=1024*h.MIB):
        row = dict(phase=phase,begin_ns=time.monotonic_ns(),wall_ns=time.time_ns(),
                   meminfo_raw=Path('/proc/meminfo').read_text())
        row['daemon_processes'] = [proc_memory(pid) for pid in discover_owned_daemons()]
        row['foreground_processes'] = [proc_memory(pid) for pid in descendants(child.pid)] if child and child.poll() is None else []
        shm = Path('/dev/shm/nixie_shm_buffer')
        fs = os.statvfs('/dev/shm')
        row['shm'] = dict(exists=shm.exists(),filesystem_total_bytes=fs.f_blocks*fs.f_frsize,
                          filesystem_available_bytes=fs.f_bavail*fs.f_frsize)
        if shm.exists():
            st = shm.stat()
            row['shm'].update(logical_size_bytes=st.st_size,allocated_bytes=st.st_blocks*512)
        try:
            try:
                row['windows'] = guard.host_observation(host_floor,host_log)
            except guard.HostResourceError:
                if host_log.exists():
                    row['windows'] = json.loads(host_log.read_text().splitlines()[-1])
                raise
            row['resources'] = h.resources()
            row['status'] = 'PASS'
        except BaseException as exc:
            row.update(status='FAIL',error=repr(exc)); raise
        finally:
            row['end_ns'] = time.monotonic_ns(); samples.append(row)
            with (h.ROOT/'memory-samples.jsonl').open('a') as stream:
                stream.write(json.dumps(row)+'\n')
    def start():
        try:
            start_result['config'] = start_bounded(4096,2,250,args.shmem)
        except BaseException:
            start_result['error'] = traceback.format_exc()
        finally:
            discover_owned_daemons(); start_done.set()
    try:
        if h.daemons():
            raise RuntimeError('Existing daemon; no process changed')
        build = json.loads((guard.OLD/'source-dead-admission-fixed/build-manifest.json').read_text())
        for name, expected in build['binary_sha256'].items():
            assert sha(h.REPO/'target/release'/name) == expected, name
        reference_meta = json.loads((REFERENCE/'metadata.json').read_text())
        reference_result = json.loads((REFERENCE/'results.json').read_text())
        reference_llm = json.loads((REFERENCE/'llm.result.json').read_text())
        assert reference_result['status'] == 'PASS' and reference_result['llm_exit_code'] == 0
        assert reference_llm == reference_result['llm']
        ref = reference_llm['requests'][0]
        assert (ref['request_id'],ref['prompt_id'],ref['output_tokens']) == (0,0,16)
        assert sha(h.SCRIPTS/'real_app_worker.py') == reference_meta['llm_worker_sha256']
        assert sha(APPS/'model-manifest.json') == reference_meta['model_manifest']['sha256']
        gpu = subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'],text=True).strip()
        device_uuid, driver = [s.strip() for s in gpu.split(',')]
        assert driver == reference_meta['current_environment']['driver'] == '621.14'
        assert device_uuid == reference_meta['current_environment']['gpu_uuid']
        h.save_json(h.ROOT/'build-manifest.json',build)
        design = dict(phase=result['phase'],seed=20,prompt_id=0,requests=1,tokens_per_request=16,
            training_jobs=0,managed_mib=4096,max_active=2,quantum_ms=250,shmem=args.shmem,
            hostmem_mib=256,hostmem_burst_mib=0,windows_start_floor_bytes=4096*h.MIB,
            windows_runtime_floor_bytes=1024*h.MIB,wsl_floor_bytes=1536*h.MIB,gpu_floor_bytes=1024*h.MIB,
            sampling_interval_seconds=.3,ready_deadline_seconds=90,completion_deadline_seconds=30,
            host_monitor='Unique nonce request/response with WSL-local monotonic 3-second deadline',
            host_monitor_directory=str(guard.HOST_GUARD_DIR),nvml_monitor=identity(),
            source_hashes=dict(worker=sha(h.SCRIPTS/'real_app_worker.py'),wrapper=sha(__file__),host_guard=sha(guard.__file__)),
            reference=dict(path=str(REFERENCE),files={n:sha(REFERENCE/n) for n in ['metadata.json','results.json','llm.result.json']}),
            driver=driver,gpu_uuid=device_uuid,arrival_design=[dict(request_id=0,prompt_id=0,offset_ns=0)],
            scope='Host-memory stage calibration plus one-request numeric check. No training, no migration-coverage or E1 performance claim.',
            comparison_limit='Cold-state starting memory differs from the preceding aborted cohort. Only per-request numerical output is compared to its Native request 0.',
            stop_rule='First resource, startup, worker, numerical or cleanup error stops. No automatic retries.')
        h.save_json(h.ROOT/'design.json',design)
        (h.ROOT/'memory_calibration.py').write_bytes(Path(__file__).read_bytes())
        with installed(h.ROOT/'monitor'):
            sample('idle',4096*h.MIB)
            starter = threading.Thread(target=start,name='owned-daemon-start',daemon=True)
            starter.start()
            while not start_done.is_set():
                sample('daemon_initializing'); start_done.wait(.3)
            starter.join()
            if 'error' in start_result:
                raise RuntimeError(start_result['error'])
            config = start_result['config']; sample('daemon_ready')
            for _ in range(3):
                time.sleep(.3); sample('daemon_idle')
            argv = [h.NIXIE,'run',PY,'-B','-u',str(h.SCRIPTS/'real_app_worker.py'),
                '--kind','llm','--run-dir',str(h.ROOT),'--assets',str(APPS),'--seed','20','--backend','nixie']
            output = (h.ROOT/'llm.log').open('w')
            child = subprocess.Popen(argv,cwd=h.REPO,env=environment('nixie'),stdin=subprocess.DEVNULL,
                stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
            result['workload_started'] = True
            h.save_json(h.ROOT/'launch.json',dict(argv=argv,pid=child.pid,monotonic_ns=time.monotonic_ns()))
            deadline = time.monotonic()+90
            while not (h.ROOT/'llm.ready.json').exists():
                sample('llm_initializing')
                if child.poll() is not None:
                    raise RuntimeError('LLM exited before ready: '+str(child.returncode))
                if time.monotonic()>deadline:
                    raise TimeoutError('LLM ready deadline')
                time.sleep(.3)
            ready = json.loads((h.ROOT/'llm.ready.json').read_text())
            h.command(h.ROOT,'priority-llm',[h.NIXIE,'priority','set','--pid',str(ready['pid']),'interactive'])
            sample('llm_ready')
            epoch = time.monotonic_ns()
            h.save_json(h.ROOT/'go.json',dict(monotonic_ns=epoch,requests=1))
            emitted = time.monotonic_ns()
            arrival = dict(request_id=0,prompt_id=0,arrival_ns=epoch,scheduled_ns=epoch,emitted_ns=emitted)
            (h.ROOT/'arrivals.jsonl').write_text(json.dumps(arrival)+'\n')
            deadline = time.monotonic()+30
            while child.poll() is None:
                sample('llm_serving')
                if time.monotonic()>deadline:
                    raise TimeoutError('LLM completion deadline')
                time.sleep(.3)
            result['llm_exit_code'] = child.returncode
            if child.returncode:
                raise RuntimeError('LLM failed: '+str(child.returncode))
            value = json.loads((h.ROOT/'llm.result.json').read_text())
            assert value['success'] and value['completed']==1 and len(value['requests'])==1
            got = value['requests'][0]
            checks = {key:got[key]==ref[key] for key in ['request_id','prompt_id','generated_token_ids','full_logits_sha256_each_token','input_tokens','output_tokens']}
            h.save_json(h.ROOT/'native-comparison.json',dict(status='PASS' if all(checks.values()) else 'FAIL',checks=checks,
                reference=str(REFERENCE),reference_request=0,scope='One independent prompt output, not service timing or complete 48-request equivalence'))
            assert all(checks.values()),checks
            result.update(status='PASS',numerical_status='PASS',llm_ready=True)
            sample('after_llm_exit')
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc))
        (h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        cleanup = dict(status='FAIL',owned_daemon_pids=sorted(owned))
        try:
            if child and child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL); child.wait(timeout=5)
                    cleanup['foreground_required_sigkill']=True
            if child:
                result['llm_exit_code']=child.poll()
            if output:
                output.close()
            if starter and starter.is_alive():
                starter.join(timeout=25)
                if starter.is_alive():
                    raise RuntimeError('Startup thread remains alive')
            live = discover_owned_daemons()
            if set(h.daemons())-owned:
                raise RuntimeError('Unowned daemon found; left untouched')
            if live:
                rc, text = h.command(h.ROOT,'final-clients',[h.NIXIE,'status','process','--json'],required=False)
                if rc or json.loads(text):
                    raise RuntimeError('Cannot certify zero clients before daemon shutdown')
                for pid in live:
                    trace = h.trace_path(pid)
                    if trace and trace.exists():
                        (h.ROOT/'daemon.trace.log').write_bytes(trace.read_bytes())
                    stdout = (Path('/proc')/str(pid)/'fd/1').resolve()
                    if stdout.is_file():
                        (h.ROOT/'daemon.stdout.log').write_bytes(stdout.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons()) & owned:
                    if time.monotonic()>deadline:
                        raise TimeoutError('Owned daemon cleanup timeout')
                    time.sleep(.1)
            shm_exists=Path('/dev/shm/nixie_shm_buffer').exists()
            if shm_exists:
                raise RuntimeError('Nixie shared-memory name remains')
            cleanup.update(status='PASS',owned_daemon_pids=sorted(owned),remaining_daemons=h.daemons(),
                           shm_name_exists=False,foreground_exit=child.poll() if child else None)
        except BaseException as exc:
            cleanup.update(error=repr(exc)); result['status']='FAIL'
        result['cleanup']=cleanup
        if result['status']=='PASS':
            try:
                calls=validate_calls(h.ROOT,log_names=['llm.log'])
                backend=backend_gate(h.ROOT)
                h.save_json(h.ROOT/'cublas-validation.json',calls)
                h.save_json(h.ROOT/'backend-order-gate.json',backend)
                result.update(cublas_status=calls['status'],backend_order_status=backend['status'])
                if calls['status']!='PASS' or not backend['gate_pass']:
                    result['status']='FAIL'
            except BaseException as exc:
                result.update(status='FAIL',validation_error=repr(exc))
        phases={}
        for row in samples:
            group=phases.setdefault(row['phase'],dict(samples=0))
            group['samples']+=1
            values=dict(windows_available_bytes=row.get('windows',{}).get('available_bytes'),
                        wsl_available_bytes=row.get('resources',{}).get('mem_available_bytes'),
                        gpu_free_bytes=row.get('resources',{}).get('gpu_free_bytes'))
            for key,value in values.items():
                if value is not None:
                    field='minimum_'+key; group[field]=min(group.get(field,value),value)
            for name in ['daemon_processes','foreground_processes']:
                for field in ['Rss','Pss','Locked','Anonymous','Shared_Clean','Shared_Dirty','Private_Clean','Private_Dirty']:
                    present=[p['rollup_bytes'][field] for p in row[name] if field in p['rollup_bytes']]
                    if present:
                        key='maximum_'+name+'_'+field+'_bytes'
                        group[key]=max(group.get(key,0),sum(present))
        result['stage_summaries']=phases
        result['scope']='Single foreground initialization/memory calibration; no training or full migration evidence.'
        h.save_json(h.ROOT/'completion.json',result); h.mirror(h.ROOT)
        print('MEMORY_CALIBRATION_COMPLETE '+json.dumps(result),flush=True)
    return 0 if result['status']=='PASS' else 1

if __name__=='__main__':
    raise SystemExit(main())
