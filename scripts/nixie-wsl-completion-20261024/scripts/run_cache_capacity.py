"""Native cache-aware live-state coexistence with SERIAL compute; root runs GPU.

No daemon start/restart, no simultaneous post-trim optimizer steps. A completes
one update, releases inactive allocator cache and holds all real state. B starts
only after measured admission and exits completely before A resumes.
"""
import argparse, hashlib, json, os, signal, subprocess, sys, time, traceback
from pathlib import Path
import launcher as h
from run_cublas import APPS, PY, capture_daemon, environment, finish_daemon, records
from capacity_math import safety_admission

MARGIN = 256 * h.MIB
WIDTH, STEPS = 10240, 32


def read(path):
    return json.loads(Path(path).read_text())


def measured_calibration(solo_paths):
    """CPU-only: every bound is derived from successful original-worker solo runs."""
    if len(solo_paths) != 2:
        raise ValueError('exactly two matching original-worker solo references required')
    base_sha = hashlib.sha256((h.SCRIPTS / 'capacity_worker.py').read_bytes()).hexdigest()
    refs, stage_targets, peaks, overheads = [], {}, [], []
    for index, path in enumerate(map(Path, solo_paths)):
        meta, result = read(path/'metadata.json'), read(path/'results.json')
        if (meta.get('backend'), meta.get('jobs'), meta.get('width'), meta.get('steps'), meta.get('batch')) != ('native', 1, WIDTH, STEPS, 128):
            raise ValueError('reference must be Native solo W10240 batch128 steps32')
        if meta.get('worker_sha256') != base_sha or result.get('status') != 'PASS' or result.get('exit_codes') != {'train0': 0}:
            raise ValueError('reference worker/source/exit not eligible')
        checked = path/'independent-capacity-validation.json'
        checks = [checked] if checked.is_file() and read(checked).get('status') == 'PASS' else []
        if not checks:
            raise ValueError('reference needs an independent PASS validation')
        events = records(path/'train0.log')
        stages = {x['stage']: x for x in events if x.get('event') == 'allocation_stage_complete'}
        if set(stages) != {1, 2, 3, 4}:
            raise ValueError('reference misses measured allocation stage bounds')
        worker = read(path/'train0.result.json')
        if not worker.get('success') or worker.get('steps') != STEPS:
            raise ValueError('reference has no complete result')
        peak = result.get('sampled_solo_physical_increment_bytes')
        reserved = worker['peak_reserved_bytes']
        if type(peak) is not int or peak <= 0 or reserved <= 0:
            raise ValueError('reference lacks physical and allocator peaks')
        for stage, value in stages.items():
            target = max(value['peak_reserved_bytes'], reserved if stage == 4 else 0)
            stage_targets[stage] = max(stage_targets.get(stage, 0), target)
        peaks.append(peak)
        overheads.append(max(0, peak-reserved))
        refs.append(dict(path=str(path), seed=meta['seed'], worker_sha256=base_sha,
                         metadata_sha256=hashlib.sha256((path/'metadata.json').read_bytes()).hexdigest(),
                         result_sha256=hashlib.sha256((path/'train0.result.json').read_bytes()).hexdigest(),
                         validation_files=[p.name for p in checks], data_manifest=meta.get('data_manifest'),
                         validation_sha256=hashlib.sha256(checked.read_bytes()).hexdigest(),
                         physical_peak_increment_bytes=peak, allocator_peak_reserved_bytes=reserved))
    if refs[1]['seed'] != refs[0]['seed'] + 1:
        raise ValueError('references must use consecutive job seeds')
    return dict(references=refs, original_worker_sha256=base_sha,
                stage_peak_reserved_bytes=stage_targets, physical_peak_increment_bytes=max(peaks),
                context_overhead_bytes=max(overheads), margin_bytes=MARGIN,
                scope='Measured solo sampled physical/allocator stage peaks plus 256MiB margin; not continuous peak proof')


def stage_projection(request, resources, calibration):
    stage = request['stage']
    targets = calibration['stage_peak_reserved_bytes']
    target = targets.get(stage, targets.get(str(stage)))
    if target is None or stage not in (1, 2, 3, 4):
        raise ValueError('unmeasured stage')
    remaining = max(0, target-request['reserved_bytes'])
    # Stage 1 precedes first CUDA allocation, so include measured context overhead.
    context = calibration['context_overhead_bytes'] if stage == 1 else 0
    demand = remaining + context + calibration['margin_bytes']
    check = safety_admission(resources['gpu_free_bytes'], resources['mem_available_bytes'],
                             demand, request.get('estimated_host_transient_bytes', 0))
    return dict(**check, measured_target_reserved_bytes=target, existing_reserved_bytes=request['reserved_bytes'],
                remaining_allocator_bytes=remaining, context_allowance_bytes=context,
                margin_bytes=calibration['margin_bytes'], requested_gpu_bytes=demand,
                mode='measured_original_solo_stage_peak_plus_margin')


class SafetyRefusal(RuntimeError):
    pass


def case(solo_paths):
    calibration = measured_calibration(solo_paths)
    seed = calibration['references'][0]['seed']
    d = h.ROOT/'cache-capacity-runs'/(h.stamp()+f'-native-cache-aware-w{WIDTH}-s{seed}-n2')
    d.mkdir(parents=True)
    cfg, offsets = capture_daemon()
    before = h.resources()
    arrival = time.monotonic_ns()
    worker_path = h.SCRIPTS/'capacity_cache_worker.py'
    meta = dict(cohort='NATIVE_CACHE_AWARE_LIVE_STATE_COEXISTENCE_SERIAL_COMPUTE', policy='native-cache-aware-serial-compute',
                backend='native', width=WIDTH, steps=STEPS, batch=128, jobs=2, seed=seed,
                arrival_ns=arrival, external_arrivals={'train0':arrival, 'train1':arrival},
                resources_before=before, daemon=cfg, calibration=calibration, max_seconds=300,
                gpu_floor_bytes=1024*h.MIB, ram_floor_bytes=1536*h.MIB,
                worker_sha256=hashlib.sha256(worker_path.read_bytes()).hexdigest(),
                runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                sampler_sha256=hashlib.sha256((h.SCRIPTS/'sampler.py').read_bytes()).hexdigest(),
                data_manifest=dict(path=str(APPS/'data-manifest.json'), sha256=hashlib.sha256((APPS/'data-manifest.json').read_bytes()).hexdigest()),
                caveat='Application-cooperative trim and serial compute, not transparent concurrent native scheduling. Queue, initialization, hash/trim instrumentation all count from common arrival.')
    h.save_json(d/'metadata.json', meta)
    result = dict(status='FAIL', errors=[], workers={}, exit_codes={}, resource_samples=[], sequence=[])
    children, files, stages = {}, [], set()
    sampler = None
    resumed = False

    def physical():
        sample = dict(monotonic_ns=time.monotonic_ns(), **h.resources())
        result['resource_samples'].append(sample)
        if sample['gpu_free_bytes'] < 1024*h.MIB or sample['mem_available_bytes'] < 1536*h.MIB:
            raise SafetyRefusal('physical GPU/RAM safety floor reached')
        return sample

    def sequence(event, **extra):
        row = dict(event=event, monotonic_ns=time.monotonic_ns(), **extra)
        result['sequence'].append(row)
        with (d/'controller-sequence.jsonl').open('a') as stream:
            stream.write(json.dumps(row)+'\n')
        return row

    def spawn(index):
        res = physical()
        check = safety_admission(res['gpu_free_bytes'], res['mem_available_bytes'],
                                 calibration['physical_peak_increment_bytes']+MARGIN, 768*h.MIB)
        job = f'train{index}'
        sequence('launch_admission', job=job, physical=res, check=check,
                 measured_physical_peak_bytes=calibration['physical_peak_increment_bytes'], margin_bytes=MARGIN)
        if not check['admit']:
            raise SafetyRefusal('measured physical peak plus margin refuses '+job)
        argv = [PY, '-u', str(worker_path), '--run-dir', str(d), '--assets', str(APPS), '--job', job,
                '--width', str(WIDTH), '--steps', str(STEPS), '--seed', str(seed+index), '--backend', 'native',
                '--staged', '--evaluation-samples', '2048', '--wait-seconds', '280']
        if index == 0:
            argv += ['--hold-after-first-step', '--trim-after-first-step']
        f = (d/(job+'.log')).open('w'); files.append(f)
        children[job] = subprocess.Popen(argv, cwd=h.REPO, env=environment('native'), stdout=f,
                                          stderr=subprocess.STDOUT, start_new_session=True)
        sequence('launched', job=job, pid=children[job].pid, argv=argv, arrival_ns=arrival)

    try:
        physical()
        f = (d/'sampler.log').open('w'); files.append(f)
        sampler = subprocess.Popen([sys.executable, str(h.SCRIPTS/'sampler.py'), '--run-dir', str(d), '--nixie', h.NIXIE,
                                    '--interval', '.3', '--max-seconds', '330'], env=h.ENV, stdout=f,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        h.save_json(d/'go.json', dict(monotonic_ns=arrival))
        spawn(0)
        deadline, next_sample = time.monotonic()+300, 0
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError('cache-aware capacity 300s deadline')
            if time.monotonic() >= next_sample:
                physical(); next_sample = time.monotonic()+.3
            for job, p in list(children.items()):
                if p.poll() not in (None, 0):
                    raise RuntimeError(f'{job} exit {p.returncode}')
                for req in sorted(d.glob(job+'.stage-*.request.json')):
                    if req.name in stages:
                        continue
                    value, res = read(req), physical()
                    check = stage_projection(value, res, calibration)
                    approval = dict(allow=check['admit'], monotonic_ns=time.monotonic_ns(), physical=res, check=check)
                    h.save_json(d/req.name.replace('.request.json', '.allow.json'), approval)
                    stages.add(req.name)
                    if not check['admit']:
                        raise SafetyRefusal('measured stage refused '+job+' '+str(value['stage']))
            held = d/'train0.first-step-ready.json'
            if 'train1' not in children and held.exists():
                trim = read(d/'train0.cache-trim.json')
                if trim['before']['state_sha256'] != trim['after']['state_sha256'] or trim['before']['gradient_sha256'] != trim['after']['gradient_sha256']:
                    raise RuntimeError('cache trim numerical preservation failed')
                sequence('train0_trimmed_and_held', receipt_ns=trim['monotonic_ns'], ready_ns=read(held)['monotonic_ns'])
                spawn(1)
            if 'train1' in children and children['train1'].poll() == 0 and not resumed:
                sequence('train1_os_exit_observed', pid=children['train1'].pid, exit_code=0)
                # A's held allocator footprint is fixed; B is now dead. Check the
                # measured steady-state peak again before A can allocate temporaries.
                ready, res = read(held), physical()
                request = dict(stage=4, reserved_bytes=ready['reserved_bytes'])
                check = stage_projection(request, res, calibration)
                sequence('train0_resume_admission', physical=res, check=check)
                if not check['admit']:
                    raise SafetyRefusal('A resume exceeds measured peak plus margin')
                h.save_json(d/'train0.continue.json', dict(allow=True, monotonic_ns=time.monotonic_ns(), check=check))
                resumed = True
            if resumed and all(p.poll() is not None for p in children.values()):
                break
            time.sleep(.01)
        for job in children:
            value = read(d/(job+'.result.json'))
            if not value.get('success') or value.get('steps') != STEPS:
                raise RuntimeError('incomplete worker '+job)
            result['workers'][job] = value
        result['status'] = 'PASS'
    except BaseException as error:
        result['status'] = 'NOT_RUN_SAFETY' if isinstance(error, SafetyRefusal) and not children else ('PARTIAL_SAFETY_REFUSAL' if isinstance(error, SafetyRefusal) else 'FAIL')
        result['errors'].append(repr(error))
        (d/'launcher-error.log').write_text(traceback.format_exc())
        (d/'stop').touch()
    finally:
        for job, p in children.items():
            if p.poll() is None:
                try:
                    p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGTERM)
                    try:
                        p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        result['errors'].append('Unresponsive owned job '+job)
            result['exit_codes'][job] = p.poll()
        (d/'sampler.stop').touch()
        if sampler:
            try:
                result['sampler_exit_code'] = sampler.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(sampler.pid, signal.SIGTERM)
                result['sampler_exit_code'] = sampler.wait(timeout=5)
        for f in files:
            f.close()
        try:
            finish_daemon(d, offsets)
        except Exception as error:
            result['errors'].append('evidence finalization failed: '+repr(error))
            if result['status'] == 'PASS':
                result['status'] = 'FAIL'
        result['controller_finished_ns'] = time.monotonic_ns()
        if result['workers']:
            result['completion_ns'] = max(w['monotonic_ns'] for w in result['workers'].values())
            result['arrival_to_all_done_s'] = (result['completion_ns']-arrival)/1e9
        if result['resource_samples']:
            result['min_gpu_free_bytes'] = min(x['gpu_free_bytes'] for x in result['resource_samples'])
            result['min_mem_available_bytes'] = min(x['mem_available_bytes'] for x in result['resource_samples'])
        h.save_json(d/'results.json', result); h.mirror(d)
    print('CACHE_CAPACITY '+json.dumps(dict(path=str(d), status=result['status'], exit_codes=result['exit_codes'], errors=result['errors'])), flush=True)
    return d, result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--solo', type=Path, action='append', required=True, help='original-worker independent PASS solo, once per seed in job order')
    args = parser.parse_args()
    _, result = case(args.solo)
    raise SystemExit(0 if result['status'] == 'PASS' else 1)
