"""Bounded current-driver regression. Existing sources and evidence are read-only."""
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

BASE = Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts')
OLD = BASE/'nixie-wsl-completion-20261024'
sys.path.insert(0, str(OLD/'scripts'))
import launcher as h
import run_hybrid as hybrid
from run_cublas import app_case, compare
from monitor_cohort_v2 import installed, identity
from validate_app_storage import validate_folder
from backend_order_gate import run as backend_gate

def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    h.ROOT = args.root.resolve()
    if h.ROOT.parent != Path('/home/biubiu/nixie-experiments') or h.ROOT.exists():
        raise RuntimeError('New experiment root required under nixie-experiments')
    h.MIRROR = BASE/'nixie-e0-20261118'/h.ROOT.name
    h.ROOT.mkdir()
    h.ENV = {k:v for k,v in h.ENV.items() if not k.startswith('NIXIE_')}
    h.ENV.update(PYTHONDONTWRITEBYTECODE='1', NIXIE_HOSTMEM_BURST_MIB='0')
    owned = set()
    original_start = h.start_daemon
    original_save = h.save_json
    def save_with_identity(path, data):
        path = Path(path)
        if path.name == 'metadata.json' and path.parent.parent.name == 'real-app-runs':
            data = dict(data, monitor_identity=identity(),
                        monitor_query_log=str(h.ROOT/'monitor/monitor-queries.jsonl'),
                        current_driver='621.14', wrapper_sha256=sha(__file__))
        original_save(path, data)
    h.save_json = save_with_identity
    def start_owned(*a, **kw):
        before = set(h.daemons())
        unknown = before - owned
        if unknown:
            raise RuntimeError('Unowned daemon present; left untouched: '+repr(unknown))
        try:
            cfg = original_start(*a, **kw)
        except BaseException:
            for pid in set(h.daemons())-before:
                proc = Path('/proc')/str(pid)
                try:
                    output = (proc/'fd/1').resolve()
                    executable = (proc/'exe').resolve()
                    if output.is_relative_to(h.ROOT/'daemons') and executable == Path(h.NIXIE).resolve():
                        owned.add(pid)
                except OSError:
                    pass
            raise
        owned.add(cfg['daemon_pid'])
        return cfg
    h.start_daemon = start_owned
    result = dict(status='FAIL', phase='E0_DRIVER_REGRESSION', attempted=[], planned_gpu_cases=2)
    try:
        if h.daemons():
            raise RuntimeError('Unexpected existing daemon; no state changed')
        build = json.loads((OLD/'source-dead-admission-fixed/build-manifest.json').read_text())
        for name, expected in build['binary_sha256'].items():
            assert sha(h.REPO/'target/release'/name) == expected, name
        expected_diff = build['source_diff_sha256']
        actual_diff = hashlib.sha256(subprocess.check_output(['git','diff','HEAD','--'],cwd=h.REPO)).hexdigest()
        assert actual_diff == expected_diff
        h.save_json(h.ROOT/'build-manifest.json', build)
        h.command(h.ROOT,'gpu-before',['/usr/lib/wsl/lib/nvidia-smi'])
        h.command(h.ROOT,'memory-before',['free','-m'])
        design = dict(phase='E0_DRIVER_REGRESSION', driver='621.14', seed=20, training_steps=512,
            requests=4, tokens_per_request=16, native_resume_half=False, nixie_resume_half=True,
            native_pressure=False, nixie_pressure_mib=100, managed_budget_mib=100,
            max_active=2, shmem_mib=512, hostmem_mib=256, hostmem_burst_mib=0,
            reference='Fresh Native run in this root only; no historical numerical reference search',
            monitor=identity(), script_hashes={p.name:sha(p) for p in h.SCRIPTS.glob('*.py')},
            wrapper_sha256=sha(__file__), code_changes=False, physical_capacity_claim=False,
            timing_scope='Instrumented correctness, not application performance',
            pass_requirements=['both source runs PASS','exact numerical/state/loss comparison',
                'every recorded model and CUDA optimizer storage bidirectionally migrated',
                'protocol and backend order PASS','checkpoint restore and continued training',
                'normal exit and no residual owned clients'],
            stop_rule='First source, comparison, storage, protocol, resource or cleanup failure stops dependent work. No automatic retries.')
        h.save_json(h.ROOT/'design.json', design)
        (h.ROOT/'bounded_resume.py').write_bytes(Path(__file__).read_bytes())
        with installed(h.ROOT/'monitor') as ident:
            before = h.resources()
            if before['mem_available_bytes'] < 3072*h.MIB or before['gpu_free_bytes'] < 2048*h.MIB:
                raise RuntimeError('Insufficient headroom for small paired regression')
            hybrid.start(100, True, True)
            native = app_case('native', seed=20, steps=512, requests=4, resume=False, pressure=False)
            result['attempted'].append(dict(backend='native',path=str(native[0]),status=native[1]['status']))
            h.save_json(h.ROOT/'completion.json', result)
            if native[1]['status'] != 'PASS':
                raise RuntimeError('Native source failed')
            tested = app_case('nixie', seed=20, steps=512, requests=4, resume=True, pressure=True)
            result['attempted'].append(dict(backend='nixie',path=str(tested[0]),status=tested[1]['status']))
            h.save_json(h.ROOT/'completion.json', result)
            if tested[1]['status'] != 'PASS':
                raise RuntimeError('Nixie source failed: '+repr(tested[1]['errors']))
            comparison = compare(native, tested)
            storage = validate_folder(tested[0])
            backend = backend_gate(tested[0])
            h.save_json(tested[0]/'application-storage-validation.json', storage)
            h.save_json(tested[0]/'backend-order-gate.json', backend)
            result.update(comparison_status=comparison['status'],storage_status=storage['status'],
                backend_order_status=backend['status'],migration_pairs=storage['matched_positive_gpu_migration_pairs'],
                state_attributed_full_handle_transfer_bytes=storage['state_attributed_full_handle_transfer_bytes'])
            assert comparison['status']=='PASS', comparison
            assert storage['status']=='PASS', storage['missing_requirements']
            assert backend['gate_pass'], backend
            assert tested[1]['train']['resumed_half']
            result['status']='PASS'
    except BaseException as exc:
        result.update(status='FAIL',error=repr(exc))
        (h.ROOT/'error.log').write_text(traceback.format_exc())
    finally:
        cleanup = dict(owned_daemon_pids=sorted(owned), initial_daemons=0)
        try:
            live = set(h.daemons())
            if live-owned:
                raise RuntimeError('Unexpected unowned daemon at cleanup')
            if live:
                rc, text = h.command(h.ROOT,'final-clients',[h.NIXIE,'status','process','--json'],required=False)
                if rc or json.loads(text):
                    raise RuntimeError('Cannot certify zero clients before daemon shutdown')
                for pid in live:
                    trace=h.trace_path(pid)
                    output=(Path('/proc')/str(pid)/'fd/1').resolve()
                    if trace and trace.is_file():
                        (output.parent/'complete-daemon.trace.log').write_bytes(trace.read_bytes())
                    os.kill(pid,signal.SIGINT)
                deadline=time.monotonic()+15
                while set(h.daemons()) & owned:
                    if time.monotonic()>deadline:
                        raise RuntimeError('Owned daemon shutdown timeout')
                    time.sleep(.1)
            cleanup.update(status='PASS', remaining_daemons=h.daemons(),
                           shm_name_exists=Path('/dev/shm/nixie_shm_buffer').exists())
        except BaseException as exc:
            cleanup.update(status='FAIL',error=repr(exc))
            result['status']='FAIL'
        result['cleanup']=cleanup
        h.save_json(h.ROOT/'completion.json',result)
        h.mirror(h.ROOT)
        print('E0_COMPLETE '+json.dumps(result),flush=True)
    return 0 if result['status']=='PASS' else 1

if __name__=='__main__':
    raise SystemExit(main())
