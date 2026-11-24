"""Run in WSL as biubiu; save all evidence and mirror it beside this runner."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import traceback
from zoneinfo import ZoneInfo

stage = Path(__file__).resolve().parent
repo = Path('/home/biubiu/Nixie')
python = '/home/biubiu/nixie-test-venv/bin/python'
nixie = str(repo / 'target/release/nixie')
run_id = datetime.datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H%M%S')
out = Path('/home/biubiu/nixie-experiments') / run_id
out.mkdir(parents=True, exist_ok=False)
env = os.environ.copy()
env['LD_LIBRARY_PATH'] = '/usr/lib/wsl/lib' + (':' + env['LD_LIBRARY_PATH'] if env.get('LD_LIBRARY_PATH') else '')
env['RUST_LOG'] = 'nixie=trace'
env['NO_COLOR'] = '1'
tasks = []
task_logs = []
daemon = None
summary = {'run_id': run_id, 'wsl_results': str(out), 'timezone': 'Asia/Shanghai',
           'compute_seconds': 30, 'observation_hold_seconds': 10,
           'matrix_shape': [1024, 1024], 'dtype': 'float32', 'status_samples': []}
print(f'RESULTS={out}', flush=True)


def capture(name, argv, timeout=10, required=True):
    result = subprocess.run(argv, cwd=repo, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    (out / name).write_text(result.stdout)
    with (out / 'commands.jsonl').open('a') as f:
        f.write(json.dumps({'time': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            'argv': argv, 'exit_code': result.returncode, 'output_file': name}) + '\n')
    if required and result.returncode:
        raise RuntimeError(f'{name}: exit {result.returncode}: {result.stdout[-1500:]}')
    return result


def live_daemons():
    found = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc / 'cmdline').read_bytes().split(b'\0')
            if len(args) >= 2 and Path(os.fsdecode(args[0])).name == 'nixie' and args[1] == b'daemon':
                found.append((int(proc.name), [os.fsdecode(a) for a in args if a]))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            pass
    return found


def copy_trace(pid, name):
    for fd in (Path('/proc') / str(pid) / 'fd').iterdir():
        try:
            target = Path(os.readlink(fd))
            if target.name.startswith('tmp-nixie-daemon-') and target.is_file():
                shutil.copy2(target, out / name)
                return str(target)
        except (FileNotFoundError, PermissionError):
            pass
    return None


def snapshot(label):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    status = capture(f'status-{label}.txt', [nixie, 'status'], required=False)
    processes = capture(f'processes-{label}.json', [nixie, 'status', 'process', '--json'], required=False)
    counts = re.findall(r'Device\s+\d+:.*?\((?:[^,]*),\s*(\d+) procs\)', status.stdout)
    summary['status_samples'].append({'label': label, 'time': now,
                                      'device_process_counts': [int(n) for n in counts],
                                      'status_exit_code': status.returncode,
                                      'processes_exit_code': processes.returncode})
    with (out / 'status-timeline.log').open('a') as f:
        f.write(f'=== {now} {label} ===\n{status.stdout}\n')
    print(f'STATUS {label}: {status.stdout.splitlines()[0] if status.stdout else "NO OUTPUT"}', flush=True)


try:
    capture('git-status-before.txt', ['git', 'status', '--short'])
    capture('git-diff-before.patch', ['git', 'diff', '--no-ext-diff', 'HEAD'])
    capture('git-head.txt', ['git', 'rev-parse', 'HEAD'])
    capture('gpu-before.csv', ['/usr/lib/wsl/lib/nvidia-smi', '--query-gpu=name,memory.total,memory.used,driver_version', '--format=csv'])
    capture('config-before.txt', [nixie, 'config', 'show'])
    before = capture('processes-before.json', [nixie, 'status', 'process', '--json'])
    if json.loads(before.stdout) != []:
        raise RuntimeError('Other registered tasks are active; will not restart their daemon')
    capture('status-before.txt', [nixie, 'status'])
    broken = Path('/tmp/nixie_dual_test.py')
    if broken.exists():
        shutil.copy2(broken, out / 'nixie_dual_test.original.py')
    shutil.copy2(stage / 'nixie_dual_test.py', broken)
    shutil.copy2(broken, out / 'nixie_dual_test.py')
    shutil.copy2(Path(__file__), out / 'run_experiment.py')
    capture('py-compile.log', [python, '-m', 'py_compile', str(broken)])
    summary['py_compile_exit_code'] = 0
    print('SCRIPT_REPLACED_AND_PY_COMPILE_PASSED', flush=True)
    previous = live_daemons()
    summary['previous_daemons'] = previous
    if len(previous) != 1:
        raise RuntimeError(f'Expected one daemon, found {previous}')
    old_pid, old_args = previous[0]
    summary['previous_trace_path'] = copy_trace(old_pid, 'daemon-previous.trace.log')
    os.kill(old_pid, signal.SIGINT)
    stop_deadline = time.monotonic() + 15
    while live_daemons():
        if time.monotonic() >= stop_deadline:
            raise TimeoutError('Old daemon did not exit cleanly; no new daemon started')
        time.sleep(0.1)
    summary['old_daemon_exited_before_restart'] = True
    daemon_args = [nixie, 'daemon', '--shmem', '128m', '--hostmem', '256m',
                   '--device-limit', 'g:0.5', '--auto-prefetch', 'false']
    daemon_log = (out / 'daemon.stdout.log').open('w')
    daemon = subprocess.Popen(daemon_args, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                              stdout=daemon_log, stderr=subprocess.STDOUT, start_new_session=True)
    summary['daemon_pid'] = daemon.pid
    summary['daemon_argv'] = daemon_args
    summary['ld_library_path'] = env['LD_LIBRARY_PATH']
    ready_deadline = time.monotonic() + 15
    while True:
        if daemon.poll() is not None:
            raise RuntimeError(f'New daemon exited {daemon.returncode}')
        try:
            r = subprocess.run([nixie, 'status'], cwd=repo, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=2)
            if r.returncode == 0 and Path('/dev/shm/nixie_shm_buffer').stat().st_size == 128 * 1024 * 1024:
                break
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
        if time.monotonic() > ready_deadline:
            raise TimeoutError('New daemon not ready')
        time.sleep(0.25)
    capture('config-test.txt', [nixie, 'config', 'show'])
    snapshot('ready')
    for task_id in (1, 2):
        log = (out / f'task{task_id}.log').open('w')
        task_logs.append(log)
        cmd = [nixie, 'run', python, '-u', str(broken), str(task_id), '--run-dir', str(out),
               '--seconds', '30', '--hold', '10']
        tasks.append(subprocess.Popen(cmd, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
    summary['launch_pids'] = [p.pid for p in tasks]
    deadline = time.monotonic() + 50
    while not all((out / f'ready{i}.json').exists() for i in (1, 2)):
        if any(p.poll() is not None for p in tasks):
            raise RuntimeError(f'Task exited before barrier: {[p.poll() for p in tasks]}')
        if time.monotonic() > deadline:
            raise TimeoutError('Tasks did not become ready in 50 seconds')
        time.sleep(0.2)
    summary['tasks'] = [json.loads((out / f'ready{i}.json').read_text()) for i in (1, 2)]
    snapshot('both-initialized')
    (out / 'go').write_text(datetime.datetime.now(datetime.timezone.utc).isoformat())
    started = time.monotonic()
    for offset in (1, 5, 10, 15, 20, 25, 30, 35):
        time.sleep(max(0, started + offset - time.monotonic()))
        snapshot(f't{offset:02d}')
        if offset in (15, 35):
            for task in summary['tasks']:
                capture(f'history-task{task["task"]}-t{offset}.txt',
                        [nixie, 'history', '--pid', str(task['pid'])], required=False)
        if offset == 15:
            capture('gpu-during.csv', ['/usr/lib/wsl/lib/nvidia-smi', '--query-gpu=name,memory.total,memory.used,utilization.gpu', '--format=csv'])
    for p in tasks:
        p.wait(timeout=max(1, started + 60 - time.monotonic()))
    summary['exit_codes'] = [p.returncode for p in tasks]
    time.sleep(1)
    snapshot('after')
    capture('gpu-after.csv', ['/usr/lib/wsl/lib/nvidia-smi', '--query-gpu=name,memory.total,memory.used,utilization.gpu', '--format=csv'])
    summary['both_exit_zero'] = summary['exit_codes'] == [0, 0]
    summary['observed_two_device_processes'] = any(2 in x['device_process_counts'] for x in summary['status_samples'])
except BaseException as e:
    summary['error'] = str(e)
    (out / 'runner-error.txt').write_text(traceback.format_exc())
    print('EXPERIMENT_ERROR: ' + str(e), flush=True)
finally:
    for p in tasks:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=5)
    for log in task_logs:
        log.close()
    if tasks:
        summary['exit_codes'] = [p.returncode for p in tasks]
    if daemon is not None and daemon.poll() is None:
        summary['daemon_trace_path'] = copy_trace(daemon.pid, 'daemon.trace.log')
        summary['daemon_left_running'] = True
    capture('git-status-after.txt', ['git', 'status', '--short'], required=False)
    capture('git-diff.patch', ['git', 'diff', '--no-ext-diff', 'HEAD'], required=False)
    summary['repository_diff_unchanged'] = ((out / 'git-diff-before.patch').read_bytes() == (out / 'git-diff.patch').read_bytes())
    summary['script_sha256'] = hashlib.sha256((out / 'nixie_dual_test.py').read_bytes()).hexdigest() if (out / 'nixie_dual_test.py').exists() else None
    (out / 'summary.json').write_text(json.dumps(summary, indent=2))
    mirror = stage / 'runs' / run_id
    shutil.copytree(out, mirror)
    print('WINDOWS_RESULTS=' + str(mirror), flush=True)
    print(json.dumps(summary, indent=2), flush=True)

raise SystemExit(0 if summary.get('both_exit_zero') and summary.get('observed_two_device_processes') and not summary.get('error') else 1)
