"""Bounded offline attribution receipts; no daemon, CUDA, or experiment launch."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ART = Path(__file__).resolve().parent.parent
ROOT = Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
REPO = Path('/home/biubiu/Nixie')
RUNS = ['20261024-052829-705276-hybrid-w10240-s20-n2',
        '20261024-053707-124986-hybrid-w10240-s20-n2']

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def read_json(path):
    return json.loads(path.read_text())

def write_both(relative, content):
    for base in (ART, ROOT):
        path = base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

def main():
    receipts = []
    for name in RUNS:
        folder = ROOT / 'mixed-capacity-runs' / name
        trace = folder / 'daemon.trace.log'
        if trace.stat().st_size > 4_000_000:
            raise ValueError('Unexpected unbounded trace')
        lines = trace.read_text().splitlines()
        selected = []
        for line in range(203, 225):
            raw = lines[line - 1]
            row = dict(line=line, raw=raw)
            if 'NIXIE_EVENT ' in raw:
                row['event'] = json.loads(raw.split('NIXIE_EVENT ', 1)[1])
            selected.append(row)
        epoch = read_json(folder / 'go.json')['monotonic_ns']
        result = read_json(folder / 'results.json')
        llm = read_json(folder / 'llm.result.json')
        ready = {job: read_json(folder / (job + '.first-step-ready.json'))
                 for job in ('train0', 'train1')}
        full_state = {}
        for job in ready:
            for line, raw in enumerate((folder / (job + '.log')).read_text().splitlines(), 1):
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if event.get('phase') == 'after_first_optimizer_step':
                    full_state[job] = dict(line=line, monotonic_ns=event['monotonic_ns'],
                                           event=event.get('event'))
        receipts.append(dict(run=str(folder), trace_sha256=sha(trace),
            trace_bytes=trace.stat().st_size, trace_excerpt=selected,
            source_status=result['status'], exit_codes=result.get('exit_codes'),
            all_exit_codes=result.get('all_exit_codes'), epoch_ns=epoch,
            llm_complete_ns=llm['monotonic_ns'], llm_complete_from_go_s=(llm['monotonic_ns']-epoch)/1e9,
            first_step_ready={job: dict(pid=data['pid'], monotonic_ns=data['monotonic_ns'],
                from_go_s=(data['monotonic_ns']-epoch)/1e9) for job, data in ready.items()},
            full_state=full_state,
            stage4_allow=read_json(folder / 'train0.stage-4.allow.json'),
            window=(read_json(folder / 'active-request-state-window.json')
                    if (folder / 'active-request-state-window.json').exists()
                    else dict(status='NO_WINDOW_RECEIPT_IN_CANONICAL_RUN'))))
    source_spec = {
        'src/daemon/src/runtime/schedule/policy.rs': [(198,218),(254,266),(316,344),(574,632)],
        'src/daemon/src/runtime/schedule/scheduler.rs': [(330,384),(1060,1087)],
    }
    sources = []
    for name, ranges in source_spec.items():
        path = REPO / name
        lines = path.read_text().splitlines()
        sources.append(dict(path=str(path), sha256=sha(path), excerpts=[
            dict(first=first, last=last, numbered_lines=[f'{i}: {lines[i-1]}'
                 for i in range(first, last+1)]) for first, last in ranges]))
    payload = dict(scope='Read-only two completed runs and fixed source slices; no claim of GPU execution overlap',
                   runs=receipts, source=sources)
    write_both('analysis/mixed-priority-wait-receipt.json',
               (json.dumps(payload, indent=2, ensure_ascii=False)+'\n').encode())
    test = subprocess.run([sys.executable, str(ART/'scripts/test_mixed_equal_priority.py')],
                          capture_output=True, text=True, timeout=30)
    write_both('review/mixed-equal-priority-cpu-tests.log',
               (test.stdout+test.stderr+f'\nCPU process exit code: {test.returncode}\n').encode())
    if test.returncode:
        raise SystemExit(test.returncode)
    paths = ['run_mixed_capacity.py','run_mixed_equal_priority.py',
             'prepare_mixed_equal_priority.py','test_mixed_equal_priority.py','audit_mixed_priority_wait.py']
    freeze = dict(status='CPU_READY', cpu_tests=4, no_gpu_or_daemon_action=True,
                  scope='Two predeclared attribution cases only, not formal performance',
                  files={name: sha(ART/'scripts'/name) for name in paths})
    write_both('review/mixed-equal-priority-freeze.json',
               (json.dumps(freeze, indent=2)+'\n').encode())
    # ROOT/scripts is a legacy plain file. Preserve it, archive named source copies elsewhere.
    archive = ROOT / 'mixed-priority-diagnostic-source'
    archive.mkdir(exist_ok=True)
    for name in paths:
        shutil.copyfile(ART/'scripts'/name, archive/name)
    shutil.copyfile(ART/'review/mixed-equal-priority-runner.patch', ROOT/'review/mixed-equal-priority-runner.patch')
    print(json.dumps(dict(status='CPU_READY', tests=4, runs=len(receipts),
        runner_sha256=freeze['files']['run_mixed_equal_priority.py'],
        full_state_receipts=[r['full_state'] for r in receipts])))

if __name__ == '__main__':
    main()
