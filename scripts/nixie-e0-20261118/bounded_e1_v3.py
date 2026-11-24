"""Bounded current-driver E1 feasibility: three fresh references, then two controls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import traceback
import uuid

BASE = Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts')
OLD = BASE/'nixie-wsl-completion-20261024'
HOST_GUARD_DIR = BASE/'nixie-e0-20261118/host-guard-v3'
HOST_QUERY_TIMEOUT_NS = 3_000_000_000
sys.path.insert(0, str(OLD/'scripts'))
import launcher as h
import run_hybrid as hybrid
from run_capacity import case as training_case
from run_capacity_hostfix_gates import start_bounded
from run_mixed_equal_priority import case as mixed_case, arrival_design
from monitor_cohort_v2 import installed, identity
from validate_capacity import validate as validate_training
from validate_mixed_capacity import validate as validate_mixed
from backend_order_gate import run as backend_gate

ALLOWED_SCENE_MISSING = {'no observed foreground plus two complete training states lifetime overlap'}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class HostResourceError(RuntimeError):
    pass


def host_observation(minimum, log):
    start = time.monotonic_ns()
    nonce = uuid.uuid4().hex
    request = dict(nonce=nonce, requested_unix_ms=int(time.time()*1000))
    request_path = HOST_GUARD_DIR/'requests'/(nonce+'.json')
    response_path = HOST_GUARD_DIR/'responses'/(nonce+'.json')
    deadline = start + HOST_QUERY_TIMEOUT_NS
    receipt = dict(request=request, minimum_bytes=minimum,
        provider='Windows_GlobalMemoryStatusEx_unique_nonce_guard_v3',
        request_file=str(request_path), response_file=str(response_path),
        start_monotonic_ns=start, deadline_monotonic_ns=deadline,
        clock_rule='Only WSL-local monotonic roundtrip determines freshness; wall clocks are informational.',
        mismatched_response_nonces=[], polls=0)
    try:
        temporary = request_path.with_suffix('.tmp')
        if request_path.exists() or response_path.exists():
            raise ValueError('Nonce path already exists; refusing reuse')
        with temporary.open('x', encoding='utf-8') as output:
            json.dump(request, output)
            output.flush()
        os.rename(temporary, request_path)
        receipt['request_published_monotonic_ns'] = time.monotonic_ns()
        while True:
            if time.monotonic_ns() >= deadline:
                raise TimeoutError('Windows host-memory nonce response exceeded local 3s deadline')
            receipt['polls'] += 1
            try:
                value = json.loads(response_path.read_text(encoding='utf-8-sig'))
            except FileNotFoundError:
                value = None
            received = time.monotonic_ns()
            if received >= deadline:
                raise TimeoutError('Windows host-memory response read exceeded local 3s deadline')
            if value is not None:
                if not isinstance(value, dict):
                    raise ValueError('invalid Windows host-memory response object')
                if value.get('nonce') == nonce:
                    receipt.update(response=value, response_received_monotonic_ns=received)
                    break
                other = value.get('nonce')
                if other not in receipt['mismatched_response_nonces']:
                    receipt['mismatched_response_nonces'].append(other)
            # This polls one outstanding request. It does not issue a new sample or retry.
            time.sleep(min(.01, max(0, (deadline-time.monotonic_ns())/1e9)))
        if value.get('error'):
            raise ValueError('Windows host-memory monitor reported error: '+str(value['error']))
        for name in ['observed_unix_ms','available_bytes','total_bytes','monitor_pid']:
            if type(value.get(name)) is not int:
                raise ValueError('invalid Windows host-memory field: '+name)
        if not 0 <= value['available_bytes'] <= value['total_bytes'] or value['total_bytes'] <= 0 or value['monitor_pid'] <= 0:
            raise ValueError('invalid Windows host-memory sizes or monitor identity')
        receipt.update(observed_unix_ms=value['observed_unix_ms'], available_bytes=value['available_bytes'],
            total_bytes=value['total_bytes'], monitor_pid=value['monitor_pid'])
        if value['available_bytes'] < minimum:
            raise ValueError('Windows host-memory floor reached')
        receipt['status'] = 'PASS'
    except BaseException as exc:
        receipt.update(status='FAIL', error=repr(exc), finish_monotonic_ns=time.monotonic_ns())
        receipt['roundtrip_ns'] = receipt['finish_monotonic_ns']-start
        with log.open('a') as output:
            output.write(json.dumps(receipt)+'\n')
        raise HostResourceError('HOST_RESOURCE_GUARD: '+repr(exc)) from exc
    receipt.update(finish_monotonic_ns=time.monotonic_ns())
    receipt['roundtrip_ns'] = receipt['finish_monotonic_ns']-start
    with log.open('a') as output:
        output.write(json.dumps(receipt)+'\n')
    return receipt


def scene_window(folder, validation):
    """Keep missing scene coverage separate from the unchanged correctness report."""
    result = json.loads((folder/'results.json').read_text())
    states = validation.get('training', {})
    if len(states) != 2 or any(s.get('state_inventory', {}).get('status') != 'PASS' for s in states.values()):
        return dict(status='NOT_COVERED', reason='Two complete state inventories are unavailable')
    left = max(s['state_inventory']['manifest_ns'] for s in states.values())
    right = min(w['monotonic_ns'] for w in result['workers'].values())
    services = [(r['request_id'], r['service_start_ns'], r['done_ns']) for r in result['llm']['requests']]
    overlap = [number for number, start, end in services if max(left, start) < min(right, end)]
    progress = {}
    for job in states:
        rows = []
        for line in (folder/(job+'.log')).read_text(errors='replace').splitlines():
            if not line.startswith('{'):
                continue
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if value.get('event') == 'optimizer_step' and left <= value['monotonic_ns'] < right:
                rows.append(value)
        progress[job] = dict(steps_in_joint_state_window=[v['step'] for v in rows],
            steps_during_foreground_service=[v['step'] for v in rows
                if any(start <= v['monotonic_ns'] < end for _, start, end in services)])
    covered = bool(overlap) and all(v['steps_in_joint_state_window'] for v in progress.values())
    return dict(status='COVERED' if covered else 'NOT_COVERED',
        state_interval_ns=[left, right], overlap_ns=max(0, right-left),
        overlapping_request_ids=overlap, training_progress=progress,
        scope='CPU-observed service intervals, logical state lifetimes and training step completions; not GPU simultaneous execution.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--e0', type=Path, required=True)
    args = parser.parse_args()
    e0_path = args.e0.resolve()
    e0 = json.loads(e0_path.read_text())
    if e0.get('phase') != 'E0_DRIVER_REGRESSION' or e0.get('status') != 'PASS' or e0.get('cleanup', {}).get('status') != 'PASS':
        raise RuntimeError('A passed and cleaned current-driver E0 is required')
    e0_design = json.loads((e0_path.parent/'design.json').read_text())
    h.ROOT = args.root.resolve()
    if h.ROOT.parent != Path('/home/biubiu/nixie-experiments') or h.ROOT.exists():
        raise RuntimeError('New experiment root required under nixie-experiments')
    h.MIRROR = BASE/'nixie-e0-20261118'/h.ROOT.name
    if h.MIRROR.exists():
        raise RuntimeError('Mirror must also be new')
    h.ROOT.mkdir()
    for name in ['capacity-runs', 'mixed-capacity-runs']:
        (h.ROOT/name).mkdir()
    h.ENV = {k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1', NIXIE_HOSTMEM_BURST_MIB='0', NIXIE_EXPERIMENT_ROOT=str(h.ROOT))
    owned = set()
    original_start = h.start_daemon
    original_save = h.save_json
    environment = {}
    host_log = h.ROOT/'host-memory-checks.jsonl'
    host_identity = dict(protocol='WINDOWS_HOST_UNIQUE_NONCE_GUARD_V3',
        request_directory=str(HOST_GUARD_DIR/'requests'), response_directory=str(HOST_GUARD_DIR/'responses'),
        file_rule='Each nonce has its own requests/<nonce>.json and responses/<nonce>.json; temporary files rename only to new unique targets, never shared files.',
        local_monotonic_deadline_ns=HOST_QUERY_TIMEOUT_NS,
        freshness='One new uuid nonce requests one new Windows sample; matching response within local WSL 3s. Cross-host wall clocks are not subtracted.',
        pre_run_floor_bytes=2048*h.MIB, runtime_floor_bytes=1024*h.MIB,
        fail_closed=True, no_stale_fallback=True,
        scope='Additional Windows host guard; cohort differs from historical PERSISTENT_NVML_V2-only monitoring.')
    def save_with_identity(path, data):
        path = Path(path)
        if path.name == 'metadata.json' and path.parent.parent.name in ('capacity-runs', 'mixed-capacity-runs'):
            data = dict(data, current_environment=environment,
                wrapper_sha256=sha(__file__), additional_host_memory_guard=host_identity,
                host_guard_log=str(host_log), monitor_cohort='PERSISTENT_NVML_V2_PLUS_WINDOWS_HOST_UNIQUE_NONCE_GUARD_V3')
        original_save(path, data)
    h.save_json = save_with_identity
    def start_owned(*a, **kw):
        before = set(h.daemons())
        if before-owned:
            raise RuntimeError('Unowned daemon present; left untouched')
        try:
            cfg = original_start(*a, **kw)
        except BaseException:
            for pid in set(h.daemons())-before:
                proc = Path('/proc')/str(pid)
                try:
                    if (proc/'fd/1').resolve().is_relative_to(h.ROOT/'daemons') and (proc/'exe').resolve() == Path(h.NIXIE).resolve():
                        owned.add(pid)
                except OSError:
                    pass
            raise
        owned.add(cfg['daemon_pid'])
        return cfg
    h.start_daemon = start_owned
    order = [dict(id='native-train20', kind='reference', policy='solo', seed=20),
             dict(id='native-train21', kind='reference', policy='solo', seed=21),
             dict(id='native-llm', kind='reference', policy='native-llm-solo', seed=20),
             dict(id='hybrid', kind='exploration', policy='hybrid', seed=20),
             dict(id='temporal', kind='exploration', policy='temporal', seed=20)]
    result = dict(status='FAIL', phase='E1_EQUAL_PRIORITY_FEASIBILITY', planned=order,
        planned_runs=5, planned_references=3, planned_explorations=2, attempted=[], formal_e1_repetitions=0)
    references = {}
    def commit():
        rows = result['attempted']
        result['counts'] = dict(planned=5, attempted=len(rows),
            workload_invoked=sum(bool(r.get('workload_invoked')) for r in rows),
            passed=sum(r.get('status')=='PASS' for r in rows),
            failed=sum(r.get('status')=='FAIL' for r in rows),
            refused=sum(r.get('status') in ('NOT_RUN_RESOURCE','NOT_RUN_SAFETY') for r in rows),
            scene_not_covered=sum(r.get('scene_status')=='NOT_COVERED' for r in rows),
            unexecuted=5-len(rows))
        h.save_json(h.ROOT/'completion.json', result)
    def freeze_reference(label, folder):
        files = ['metadata.json', 'results.json']
        files += ['llm.result.json'] if label == 'native-llm' else ['train0.result.json','train0.losses.json']
        references[label] = dict(path=str(folder), file_sha256={name:sha(folder/name) for name in files})
        h.save_json(h.ROOT/'explicit-native-references.json', references)
    def assert_references(validation):
        for ref in references.values():
            for name, expected in ref['file_sha256'].items():
                assert sha(Path(ref['path'])/name) == expected, 'Reference changed'
        assert validation['foreground']['reference_paths'] == [references['native-llm']['path']]
        for job, label in [('train0','native-train20'), ('train1','native-train21')]:
            assert validation['training'][job]['reference_paths'] == [references[label]['path']], job
    try:
        if h.daemons():
            raise RuntimeError('Existing daemon; no daemon changed')
        build = json.loads((e0_path.parent/'build-manifest.json').read_text())
        assert build == json.loads((OLD/'source-dead-admission-fixed/build-manifest.json').read_text())
        for name, expected in build['binary_sha256'].items():
            assert sha(h.REPO/'target/release'/name) == expected, name
        diff = subprocess.check_output(['git','diff','HEAD','--'], cwd=h.REPO)
        assert hashlib.sha256(diff).hexdigest() == build['source_diff_sha256']
        for name, expected in json.loads((OLD/'source-dead-admission-fixed/source-manifest.json').read_text())['source_sha256'].items():
            assert sha(h.REPO/name) == expected, name
        for name, expected in e0_design['script_hashes'].items():
            assert sha(h.SCRIPTS/name) == expected, name
        gpu = subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'], text=True).strip()
        uuid, driver = [v.strip() for v in gpu.split(',')]
        assert driver == e0_design['driver'], 'Driver differs from E0'
        assert uuid == 'GPU-0f63e836-56e0-8291-5916-408b84e513b7'
        environment.update(driver=driver, gpu_uuid=uuid, binary_sha256=build['binary_sha256'],
            source_diff_sha256=build['source_diff_sha256'], e0_completion=str(e0_path),
            e0_completion_sha256=sha(e0_path))
        h.save_json(h.ROOT/'build-manifest.json', build)
        prior_folder=BASE/'nixie-e0-20261118/resume-20261118-e1-01'
        prior_v2_folder=BASE/'nixie-e0-20261118/resume-20261118-e1-02'
        prior = dict(cohorts=[
            dict(path=str(prior_folder),completion_sha256=sha(prior_folder/'completion.json'),
                previous_wrapper_sha256=sha(Path(__file__).with_name('bounded_e1.py')),
                cause='V1 cross-host wall-clock freshness check observed age_ms=-62 and aborted the first Native reference with Windows available memory above its floor.'),
            dict(path=str(prior_v2_folder),completion_sha256=sha(prior_v2_folder/'completion.json'),
                previous_wrapper_sha256=sha(Path(__file__).with_name('bounded_e1_v2.py')),
                cause='V2 shared request.json atomic replacement hit PermissionError while Windows had the file open. Zero workload attempts and zero daemon starts.')],
            handling='Prior failures and denominators are preserved. V3 uses unique per-nonce request/response paths while retaining the local 3s freshness deadline, all resource floors and workload design. A new independent cohort uses fresh references; no previous run is relabeled or reused.')
        h.save_json(h.ROOT/'prior-failed-cohort.json',prior)
        result['prior_failed_cohort']=prior
        design = dict(phase=result['phase'], order=order, environment=environment, prior_failed_cohort=prior,
            width=10240, training_steps=32, batch=128, seeds=[20,21], requests=48,
            tokens_per_request=16, arrival_pattern='burst', interval_ms=4000,
            arrivals=arrival_design(48,'burst',4000), priority='interactive for all three jobs',
            managed_mib=4096, shmem_mib=2048, hostmem_mib=256, hostmem_burst_mib=0,
            quantum_ms=250, strategy_active_limits={'hybrid':2,'temporal':1},
            monitor=identity(), additional_host_memory_guard=host_identity,
            wrapper_sha256=sha(__file__), scripts_sha256={p.name:sha(p) for p in h.SCRIPTS.glob('*.py')},
            reference_rule='Only the three fresh successful Native runs in this root; exact paths and hashes asserted.',
            stop_rule='Stop dependent runs on source, numerical, reference, protocol, resource, backend or cleanup failure. No retry. Missing joint-window coverage alone is recorded separately and permits the other strategy.',
            no_performance_claim=True, no_formal_repetitions=True,
            initial_daemons=0, final_daemons=0)
        h.save_json(h.ROOT/'design.json', design)
        (h.ROOT/'bounded_e1_v3.py').write_bytes(Path(__file__).read_bytes())
        commit()
        host_observation(2048*h.MIB, host_log)
        with installed(h.ROOT/'monitor') as ident:
            nvml_resources = h.resources
            def guarded_resources():
                value = nvml_resources()
                receipt = host_observation(1024*h.MIB, host_log)
                return dict(value, windows_host_available_bytes=receipt['available_bytes'],
                    windows_host_observed_unix_ms=receipt['observed_unix_ms'])
            h.resources = guarded_resources
            try:
                h.resources()
                hybrid.start(None,False,True)
                for item in order:
                    row = dict(item, status='RUNNING', workload_invoked=False,
                               attempt_unix_ns=time.time_ns())
                    result['attempted'].append(row); commit()
                    try:
                        host_observation(2048*h.MIB, host_log)
                    except HostResourceError:
                        row['status']='NOT_RUN_RESOURCE'; commit(); raise
                    h.resources()
                    if item['policy'] in ('hybrid','temporal'):
                        start_bounded(4096,2 if item['policy']=='hybrid' else 1,250,'2048m')
                    before_dirs = {str(p) for group in ['capacity-runs','mixed-capacity-runs'] for p in (h.ROOT/group).iterdir()}
                    row['workload_invoked']=True; commit()
                    if item['policy']=='solo':
                        folder, source = training_case(10240,'native',1,'solo',seed=item['seed'],steps=32)
                    else:
                        demand = None
                        if item['kind']=='exploration':
                            demand = max(json.loads((Path(references[label]['path'])/'results.json').read_text())['sampled_solo_physical_increment_bytes'] for label in ['native-train20','native-train21'])
                            assert type(demand) is int and demand > 0
                        folder, source = mixed_case(item['policy'],width=10240,steps=32,requests=48,
                            seed=20,arrival_pattern='burst',interval_ms=4000,solo_increment=demand)
                    row.update(path=str(folder), source_status=source['status']); commit()
                    if source['status']=='NOT_RUN_SAFETY':
                        row['status']='NOT_RUN_SAFETY'; commit()
                        raise RuntimeError('Source preflight refused; dependent work stopped')
                    if source['status']!='PASS':
                        raise RuntimeError('Source failed: '+repr(source.get('errors')))
                    if item['policy']=='solo':
                        validation = validate_training(folder,h.ROOT/'capacity-runs')
                        h.save_json(folder/'independent-capacity-validation.json',validation)
                        assert validation['status']=='PASS', validation
                        comparisons=validation['numerical']['train0']['comparisons']
                        assert len(comparisons)==1 and comparisons[0]['reference']==str(folder)
                        freeze_reference(item['id'],folder)
                    else:
                        validation = validate_mixed(folder,h.ROOT/'capacity-runs',h.ROOT/'mixed-capacity-runs')
                        h.save_json(folder/'independent-mixed-validation.json',validation)
                        if item['kind']=='reference':
                            assert validation['status']=='PASS',validation
                            assert validation['foreground']['reference_paths']==[str(folder)]
                            freeze_reference(item['id'],folder)
                        else:
                            assert_references(validation)
                            assert not validation['errors'],validation['errors']
                            assert set(validation['missing_evidence']) <= ALLOWED_SCENE_MISSING,validation['missing_evidence']
                            assert validation['status'] in ('PASS','INCONCLUSIVE'),validation
                            backend=backend_gate(folder)
                            h.save_json(folder/'backend-order-gate.json',backend)
                            assert backend['gate_pass'],backend
                            window=scene_window(folder,validation)
                            h.save_json(folder/'scene-window.json',window)
                            row.update(backend_status=backend['status'],scene_status=window['status'],
                                       correctness_status='PASS',scene_missing_evidence=validation['missing_evidence'])
                    row.update(status='PASS',validation_status=validation['status'])
                    commit(); h.mirror(folder)
                    print('E1_RUN '+json.dumps(row),flush=True)
                result['status']='PASS'
                result['pair_scene_status']='COVERED' if all(r.get('scene_status')=='COVERED' for r in result['attempted'] if r['kind']=='exploration') else 'NOT_FULLY_COVERED'
            finally:
                h.resources = nvml_resources
    except BaseException as exc:
        active = result['attempted'][-1] if result['attempted'] else None
        if active and active['status']=='RUNNING':
            active.update(status='FAIL',error=repr(exc))
            if active.get('workload_invoked') and not active.get('path'):
                active['created_paths_before_failure']=[str(p) for group in ['capacity-runs','mixed-capacity-runs'] for p in (h.ROOT/group).iterdir() if str(p) not in before_dirs]
        result.update(status='NOT_RUN_RESOURCE' if isinstance(exc,HostResourceError) and not any(r.get('workload_invoked') for r in result['attempted']) else 'FAIL',error=repr(exc))
        (h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        cleanup=dict(owned_daemon_pids=sorted(owned),initial_daemons=0)
        try:
            live=set(h.daemons())
            if live-owned:
                raise RuntimeError('Unexpected unowned daemon at cleanup; left untouched')
            if live:
                rc, text=h.command(h.ROOT,'final-clients',[h.NIXIE,'status','process','--json'],required=False)
                if rc or json.loads(text):
                    raise RuntimeError('Cannot certify zero clients before daemon shutdown')
                for pid in live:
                    proc=Path('/proc')/str(pid)
                    output=(proc/'fd/1').resolve()
                    if not output.is_relative_to(h.ROOT/'daemons') or (proc/'exe').resolve()!=Path(h.NIXIE).resolve():
                        raise RuntimeError('Daemon identity changed; left untouched')
                    trace=h.trace_path(pid)
                    if trace and trace.is_file():
                        (output.parent/'complete-daemon.trace.log').write_bytes(trace.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons()) & owned:
                    if time.monotonic()>deadline:
                        raise RuntimeError('Owned daemon shutdown timeout')
                    time.sleep(.1)
            cleanup.update(status='PASS',remaining_daemons=h.daemons(),
                shm_name_exists=Path('/dev/shm/nixie_shm_buffer').exists())
        except BaseException as exc:
            cleanup.update(status='FAIL',error=repr(exc)); result['status']='FAIL'
        result['cleanup']=cleanup
        commit(); h.mirror(h.ROOT)
        print('E1_COMPLETE '+json.dumps(result),flush=True)
    return 0 if result['status']=='PASS' else 1


if __name__=='__main__':
    raise SystemExit(main())
