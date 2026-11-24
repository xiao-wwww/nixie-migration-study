"""Independent CPU-only evidence validation for actual-training capacity runs.

Raw runs are never modified. Native solo references must match each job's seed,
width, batch, steps and exact worker hash. Numerical, protocol, full-state
attribution, and sampled capacity claims are separate gates.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

from capacity_math import mlp_sizes, pressure_proxy


def digest(path):
    p = Path(path)
    return dict(path=str(p), bytes=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest())


def load(path):
    return json.loads(Path(path).read_text())


def json_rows(path):
    rows = []
    for number, line in enumerate(Path(path).read_text(errors='replace').splitlines(), 1):
        if 'NIXIE_EVENT ' in line:
            line = line.split('NIXIE_EVENT ', 1)[1]
        elif not line.lstrip().startswith('{'):
            continue
        try:
            row = json.loads(line)
        except ValueError as error:
            raise ValueError(f'{Path(path).name}:{number}: malformed JSON evidence') from error
        if not isinstance(row, dict):
            raise ValueError(f'{Path(path).name}:{number}: expected object')
        rows.append(row)
    return rows


def compare_numerical(reference, candidate, reference_losses, candidate_losses):
    keys = ['seed', 'width', 'batch', 'steps', 'effective_samples', 'evaluation_samples',
            'initial_state_sha256', 'final_state_sha256', 'test_accuracy', 'loss_sha256']
    errors = [f'{key} differs from solo' for key in keys if reference.get(key) != candidate.get(key)]
    if reference_losses != candidate_losses:
        errors.append('complete ordered loss sequence differs from solo')
    if not candidate_losses or len(candidate_losses) != candidate.get('steps'):
        errors.append('loss count does not equal completed steps')
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in candidate_losses):
        errors.append('loss sequence contains nonfinite/non-numeric data')
    expected = hashlib.sha256(json.dumps(candidate_losses).encode()).hexdigest()
    if candidate.get('loss_sha256') != expected:
        errors.append('loss file does not match declared digest')
    return dict(status='FAIL' if errors else 'PASS', errors=errors, compared_fields=keys,
                full_loss_sequence_compared=True)


def storage_inventory(rows, width):
    """Inventory only, not a claim of physical residency or migration."""
    manifests = [r for r in rows if r.get('event') == 'storage_manifest' and r.get('phase') == 'after_first_optimizer_step']
    errors = []
    if len(manifests) != 1:
        return dict(status='FAIL', errors=['expected exactly one first-step state manifest'])
    manifest = manifests[0]
    counts = {}; totals = {}; spans = []; names = set()
    for item in manifest.get('storages', []):
        name, ptr, size = item.get('name'), item.get('ptr'), item.get('bytes')
        if not isinstance(name, str) or name in names or type(ptr) is not int or ptr <= 0 or type(size) is not int or size <= 0:
            errors.append('invalid or duplicate storage item'); continue
        names.add(name)
        category = name.split('.', 1)[0]
        counts[category] = counts.get(category, 0) + 1
        totals[category] = totals.get(category, 0) + size
        spans.append((ptr, ptr+size))
    sizes = mlp_sizes(width)
    expected = dict(parameter=sizes['parameter_bytes'], gradient=sizes['gradient_bytes'], optimizer=sizes['adam_moment_bytes'])
    if counts != dict(parameter=6, gradient=6, optimizer=12):
        errors.append('state category counts differ from the fixed three-layer Adam workload')
    if totals != expected:
        errors.append('recorded state bytes differ from exact model/gradient/Adam shapes')
    last = None; union = 0
    for left, right in sorted(spans):
        if last is None or left >= last:
            union += right-left
        else:
            errors.append('different recorded state storages overlap')
            union += max(0, right-last)
        last = max(last or 0, right)
    return dict(status='FAIL' if errors else 'PASS', errors=sorted(set(errors)), counts=counts,
                bytes_by_category=totals, unique_storage_bytes=union, manifest_ns=manifest['monotonic_ns'],
                scope='Live model, gradients, and CUDA Adam moments; no claim that all are physically resident together')


def solo_catalog(root):
    catalog = {}
    for folder in sorted(Path(root).iterdir()):
        if not folder.is_dir() or not (folder/'metadata.json').exists() or not (folder/'results.json').exists():
            continue
        meta, result = load(folder/'metadata.json'), load(folder/'results.json')
        if (meta.get('backend') != 'native'
                or meta.get('policy') not in {'solo', 'native-solo-screening'}
                or meta.get('jobs') != 1 or result.get('status') != 'PASS'
                or len(result.get('workers', {})) != 1):
            continue
        for job, value in result.get('workers', {}).items():
            key = (value.get('seed'), value.get('width'), value.get('batch'), value.get('steps'), meta.get('worker_sha256'))
            catalog.setdefault(key, []).append((folder, job, value, result, meta))
    return catalog


def resource_evidence(folder, meta, result):
    samples = []
    for row in result.get('resource_samples', []):
        samples.append(dict(source='controller', monotonic_ns=row.get('monotonic_ns'), gpu_free_bytes=row.get('gpu_free_bytes'), mem_available_bytes=row.get('mem_available_bytes')))
    if (folder/'samples.jsonl').exists():
        for row in json_rows(folder/'samples.jsonl'):
            for gpu in row.get('gpus', []):
                if gpu.get('index') == 0:
                    samples.append(dict(source='sampler', monotonic_ns=row.get('monotonic_ns'), gpu_free_bytes=gpu.get('free_bytes'),
                                        mem_available_bytes=row.get('meminfo', {}).get('values', {}).get('MemAvailable'),
                                        gpu_total_bytes=gpu.get('total_bytes'), sample_duration_ns=row.get('sample_duration_ns')))
    valid = [r for r in samples if type(r['gpu_free_bytes']) is int and type(r['mem_available_bytes']) is int]
    errors = []
    if not valid:
        errors.append('no valid paired physical GPU and RAM samples')
    gpu_min = min((r['gpu_free_bytes'] for r in valid), default=None)
    ram_min = min((r['mem_available_bytes'] for r in valid), default=None)
    if gpu_min is not None and gpu_min < meta['gpu_floor_bytes']:
        errors.append('a recorded GPU sample violates predeclared safety floor')
    if ram_min is not None and ram_min < meta['ram_floor_bytes']:
        errors.append('a recorded RAM sample violates predeclared safety floor')
    stamps = sorted(r['monotonic_ns'] for r in valid if type(r['monotonic_ns']) is int)
    return dict(status='FAIL' if errors else 'PASS', errors=errors, sample_count=len(valid),
                min_gpu_free_bytes=gpu_min, min_mem_available_bytes=ram_min,
                max_combined_sample_gap_ns=max((b-a for a,b in zip(stamps, stamps[1:])), default=None),
                sampler_physical_total_bytes=sorted({r['gpu_total_bytes'] for r in valid if r.get('gpu_total_bytes')}),
                capacity_bytes=meta['resources_before']['gpu_free_bytes']-meta['gpu_floor_bytes'],
                observed_increment_bytes=meta['resources_before']['gpu_free_bytes']-gpu_min if gpu_min is not None else None,
                scope='Discrete controller plus raw NVML sampling; unsampled transient violations remain unmeasured')


def validate(folder, solo_root, *, require_migration=False, require_full_storage=False, min_accuracy=None):
    folder = Path(folder); catalog = solo_catalog(solo_root)
    meta, result = load(folder/'metadata.json'), load(folder/'results.json')
    errors, missing, warnings = [], [], []
    receipts = [digest(folder/'metadata.json'), digest(folder/'results.json')]
    report = dict(schema='actual-training-capacity-v1', run_id=folder.name, source_status=result.get('status'),
                  numerical={}, jobs={}, input_files=receipts, errors=errors, missing_evidence=missing, warnings=warnings)
    expected_jobs = {f'train{i}' for i in range(meta['jobs'])}
    if result.get('status') == 'NOT_RUN_SAFETY':
        legitimate = ((meta.get('backend') == 'native' and meta.get('policy') == 'native-concurrent'
                       and meta.get('preflight', {}).get('admit') is False)
                      or (meta.get('backend') == 'nixie' and meta.get('nixie_physical_preflight', {}).get('admit') is False))
        if result.get('rejected_requests') != meta['jobs'] or set(meta.get('external_arrivals', {})) != expected_jobs:
            legitimate = False
        report.update(status='NOT_RUN_SAFETY' if legitimate else 'FAIL', rejected_requests=result.get('rejected_requests'),
                      interpretation='Recorded preflight refusal; no measured OOM and no execution/correctness success')
        return report
    if result.get('status') != 'PASS':
        errors.append('source run did not PASS; validation cannot retire a failed run')
    if set(result.get('workers', {})) != expected_jobs or set(result.get('exit_codes', {})) != expected_jobs:
        errors.append('missing or extra completed worker/exit-code entries')
    if set(meta.get('external_arrivals', {})) != expected_jobs:
        errors.append('external arrival denominator does not equal requested jobs')
    launches = json_rows(folder/'launch-commands.jsonl') if (folder/'launch-commands.jsonl').exists() else []
    receipts.extend(digest(folder/name) for name in ['launch-commands.jsonl','samples.jsonl'] if (folder/name).exists())
    by_job = {}
    for row in launches:
        if row.get('job') in by_job: errors.append('duplicate launch record '+str(row.get('job')))
        by_job[row.get('job')] = row
    task_records, completions, solo_demands, state_intervals = {}, {}, [], []
    for index, job in enumerate(sorted(expected_jobs)):
        if job not in result.get('workers', {}): continue
        value = result['workers'][job]
        records = json_rows(folder/(job+'.log'))
        losses = load(folder/(job+'.losses.json'))
        saved = load(folder/(job+'.result.json'))
        receipts.extend(digest(folder/(job+suffix)) for suffix in ['.log','.losses.json','.result.json'])
        job_errors = []
        if saved != value: job_errors.append('aggregate worker differs from raw result file')
        if result['exit_codes'].get(job) != 0 or value.get('success') is not True:
            job_errors.append('worker did not exit successfully')
        for key, expected in [('seed',meta['seed']+index),('width',meta['width']),('batch',meta['batch']),('steps',meta['steps']),('effective_samples',meta['steps']*meta['batch'])]:
            if value.get(key) != expected: job_errors.append(key+' differs from requested workload')
        events = [r for r in records if r.get('event') == 'complete']
        if events != [value]: job_errors.append('one exact raw successful complete event is required')
        steps = [r for r in records if r.get('event') == 'optimizer_step']
        if [r.get('step') for r in steps] != list(range(1,meta['steps']+1)) or [r.get('loss') for r in steps] != losses:
            job_errors.append('step log is missing, duplicated, reordered, or disagrees with complete losses')
        if any(r.get('samples') != (i+1)*meta['batch'] for i,r in enumerate(steps)):
            job_errors.append('step effective-sample counts are inconsistent')
        if min_accuracy is not None and value.get('test_accuracy', -1) < min_accuracy:
            job_errors.append('accuracy below separately predeclared quality threshold')
        self_check = compare_numerical(value, value, losses, losses)
        job_errors.extend(self_check['errors'])
        key = (value.get('seed'),value.get('width'),value.get('batch'),value.get('steps'),meta.get('worker_sha256'))
        refs = catalog.get(key, [])
        if not refs:
            missing.append(job+': no matching Native solo seed/shape/steps/worker reference')
            report['numerical'][job] = dict(status='INCONCLUSIVE', reference_key=list(key))
        else:
            comparisons = []
            for ref_folder, ref_job, ref_value, ref_result, ref_meta in refs:
                ref_losses = load(ref_folder/(ref_job+'.losses.json'))
                ref_raw = load(ref_folder/(ref_job+'.result.json'))
                check = compare_numerical(ref_value, value, ref_losses, losses)
                if ref_raw != ref_value or ref_result.get('exit_codes',{}).get(ref_job)!=0:
                    check['errors'].append('solo aggregate disagrees with raw successful result/exit')
                check['errors'].extend('solo: '+e for e in compare_numerical(ref_raw,ref_value,ref_losses,ref_losses)['errors'])
                if check['errors']: check['status']='FAIL'
                check.update(reference=str(ref_folder), reference_is_self=ref_folder.resolve()==folder.resolve())
                comparisons.append(check)
                if check['status'] != 'PASS': job_errors.extend(check['errors'])
                receipts.extend(digest(ref_folder/name) for name in ['metadata.json','results.json',ref_job+'.result.json',ref_job+'.losses.json'])
            report['numerical'][job] = dict(status='PASS' if all(c['status']=='PASS' for c in comparisons) else 'FAIL', comparisons=comparisons)
            demands = [r[3].get('sampled_solo_physical_increment_bytes') for r in refs]
            if any(type(v) is not int or v < 0 for v in demands): missing.append(job+': matching solo physical peak missing')
            else: solo_demands.append(max(demands))
        inventory = storage_inventory(records, meta['width'])
        job_errors.extend(inventory['errors'])
        launch = by_job.get(job)
        arrival = meta.get('external_arrivals', {}).get(job)
        if launch is None or launch.get('arrival_ns') != arrival or not isinstance(arrival,int):
            job_errors.append('arrival/admission mapping missing or changed'); timings = {}
        else:
            admit, done = launch.get('admission_ns'), value.get('monotonic_ns')
            if not all(type(t) is int for t in [admit,done]) or not arrival <= admit <= value['start_ns'] <= value['end_ns'] <= done:
                job_errors.append('arrival/admission/service/completion chronology invalid'); timings = {}
            else:
                timings = dict(arrival_ns=arrival, admission_ns=admit, complete_ns=done,
                               queue_ms=(admit-arrival)/1e6, cold_start_and_staging_ms=(value['start_ns']-admit)/1e6,
                               training_window_ms=(value['end_ns']-value['start_ns'])/1e6,
                               evaluation_and_state_hash_ms=(done-value['end_ns'])/1e6, e2e_ms=(done-arrival)/1e6)
        held = [r for r in records if r.get('event')=='first_step_ready']
        released = [r for r in records if r.get('event')=='first_step_released']
        timings['controlled_first_step_hold_ms'] = ((released[0]['monotonic_ns']-held[0]['monotonic_ns'])/1e6 if len(held)==len(released)==1 else 0)
        pid = value.get('pid')
        if pid in task_records: job_errors.append('PID reused across workers in one run')
        task_records[pid] = records; completions[pid] = value
        if inventory['status']=='PASS': state_intervals.append((inventory['manifest_ns'],value['monotonic_ns'],inventory['unique_storage_bytes']))
        report['jobs'][job] = dict(status='FAIL' if job_errors else 'PASS', errors=job_errors, timings=timings, state_inventory=inventory,
                                  seed=value.get('seed'), pid=pid, accuracy=value.get('test_accuracy'))
        errors.extend(job+': '+e for e in job_errors)
    report['resources'] = resource_evidence(folder,meta,result)
    errors.extend(report['resources']['errors'])
    if completions:
        arrival = min(meta['external_arrivals'].values()); complete = max(v['monotonic_ns'] for v in completions.values())
        report['workload'] = dict(requested_jobs=meta['jobs'], completed_jobs=len(completions),
            requested_effective_samples=meta['jobs']*meta['steps']*meta['batch'],
            completed_effective_samples=sum(v.get('effective_samples',0) for v in completions.values()),
            application_makespan_s=(complete-arrival)/1e9,
            controller_finalization_overhead_s=(result.get('controller_finished_ns',result.get('completion_ns',complete))-complete)/1e9,
            controller_timing_not_used_as_application_makespan=True)
    if len(state_intervals)==meta['jobs']:
        left, right = max(v[0] for v in state_intervals), min(v[1] for v in state_intervals)
        report['joint_state'] = dict(all_jobs_state_lifetimes_overlap=left<right, overlap_ns=max(0,right-left),
                                    live_recorded_state_bytes_sum=sum(v[2] for v in state_intervals),
                                    scope='Logical live parameters/gradient/Adam storage, not GPU-resident bytes')
        if meta['jobs']>1 and meta.get('policy')!='native-admission' and left>=right:
            missing.append('no observed interval with all actual model/optimizer states alive together')
    if len(solo_demands)==meta['jobs'] and report['resources']['capacity_bytes']>0:
        report['pressure'] = pressure_proxy(solo_demands, report['resources']['capacity_bytes'])
        report['pressure']['measured_solo_increment_bytes'] = solo_demands
        report['pressure']['physical_oversubscription_demonstrated'] = False
        report['pressure']['scope'] += '; not proof of simultaneous peak or hard physical-memory OOM'
    if meta['backend']=='nixie' and task_records and len(completions)==meta['jobs']:
        from validate_hybrid import read_events
        from validate_terminal_d2h import validate_protocol_with_terminal_cancellation
        from validate_cublas_trace import validate as validate_calls
        from validate_storage_terminal import validate_storage_with_terminal_cancellation
        from validate_shutdown_cancellation import validate_shutdown_cancellations
        daemon_path = folder/('daemon.trace.log' if (folder/'daemon.trace.log').exists() else 'daemon.stdout.log')
        events = read_events(daemon_path)
        receipts.append(digest(daemon_path))
        protocol = validate_protocol_with_terminal_cancellation(daemon_events=events, task_records_by_pid=task_records, completed_by_pid=completions,
            exit_codes_by_pid={result['workers'][job]['pid']:result['exit_codes'][job] for job in expected_jobs},
            backend='nixie', budget_bytes=meta['managed_budget_bytes'], max_active=meta['daemon']['hybrid_max_active'],
            measurement_start_ns=meta['arrival_ns'], measurement_end_ns=max(v['monotonic_ns'] for v in completions.values()),
            require_migration=require_migration, require_migration_pids=list(task_records) if require_migration else [])
        report['protocol'] = protocol
        task_logs = [job+'.log' for job in sorted(expected_jobs)]
        strict = validate_calls(folder, log_names=task_logs, require_quiescence=True)
        report['cuBLAS_strict'] = strict
        calls = validate_shutdown_cancellations(folder, log_names=task_logs+[daemon_path.name], require_quiescence=True,
            exit_codes_by_pid={result['workers'][job]['pid']:result['exit_codes'][job] for job in expected_jobs})
        approved = set(calls['strict_report']['errors'])-set(calls['errors'])
        unresolved = (set(strict['errors'])-approved)|set(calls['errors'])
        calls['errors']=sorted(unresolved)
        if unresolved: calls['status']='FAIL'
        report['cuBLAS'] = calls
        report['shutdown_cancellation_rule'] = 'Exact code 4 plus unique observed wait, OS death, no subsequent CUDA/permit/DMA; complete marker is never synchronization evidence. Original strict report preserved.'
        for label, gate in [('protocol',protocol),('cuBLAS',calls)]:
            if gate['status']!='PASS': errors.extend(label+': '+e for e in gate.get('errors', [gate['status']]))
        storage = validate_storage_with_terminal_cancellation(task_records,events,
            exit_codes_by_pid={result['workers'][job]['pid']:result['exit_codes'][job] for job in expected_jobs})
        report['raw_storage_migration_strict'] = storage['strict_report']
        report['raw_storage_migration'] = storage
        if storage['status']=='FAIL': errors.extend('storage: '+e for e in storage['errors'])
        if require_full_storage and storage['status']!='PASS': missing.append('full model/Adam bidirectional storage coverage not established')
        quantum = {r.get('quantum_ms') for r in events if r.get('event_type')=='research_policy_selection'}
        report['observed_research_quantum_ms'] = sorted(quantum)
        expected_quantum = meta['daemon'].get('quantum_ms',250)
        if quantum and quantum!={expected_quantum}: errors.append('actual research quantum differs from manifest')
        if not quantum: warnings.append('no research selection event in this run; effective quantum not independently visible')
    elif meta['backend']=='nixie':
        missing.append('all original completions needed for protocol/storage validation')
    if meta.get('policy')=='native-admission':
        warnings.append('serial admission has no first-step hold; controlled staging is included in Nixie e2e and separately reported')
    if meta['backend']=='native':
        warnings.append('legacy sampler discovers ready*.json, not trainN.ready.json; per-PID RSS may be missing, global MemAvailable remains separate')
    report['status'] = 'FAIL' if errors else 'INCONCLUSIVE' if missing else 'PASS'
    report['scope'] = 'Exact configured-workload correctness, event ordering, observed state lifetime and sampled resources. No automatic performance or hard-capacity benefit claim.'
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('run_dir',type=Path); p.add_argument('--solo-root',type=Path,required=True)
    p.add_argument('--require-migration',action='store_true'); p.add_argument('--require-full-storage',action='store_true')
    p.add_argument('--min-accuracy',type=float); p.add_argument('--output',type=Path)
    a=p.parse_args()
    result=validate(a.run_dir,a.solo_root,require_migration=a.require_migration,
                    require_full_storage=a.require_full_storage,min_accuracy=a.min_accuracy)
    payload=json.dumps(result,indent=2)+'\n'
    if a.output:
        with a.output.open('x') as f:f.write(payload)
    print(payload,end='')
    return {'PASS':0,'FAIL':1,'INCONCLUSIVE':2,'NOT_RUN_SAFETY':0}[result['status']]


if __name__=='__main__':raise SystemExit(main())
