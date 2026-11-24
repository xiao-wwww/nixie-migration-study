"""Offline E1 evidence summary. Standard library only; never launches GPU jobs.

Use --base with the Windows mirror or its /mnt/c path, --batch e1-formal-01,
and --out a NEW analysis directory. Original artifacts are never written.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import statistics

SCHEMA = 'nixie-e1-formal-analysis-v1'
RX = re.compile(r'Received data from process (\d+): ActivityUpdate \{ message_id: (\d+), content: YieldThenRequestSchedulingAndMem')


def sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


class Reader:
    def __init__(self):
        self.inputs = {}
        self.missing = []

    def track(self, path):
        path = Path(path)
        if not path.is_file():
            self.missing.append(str(path))
            return False
        self.inputs[str(path)] = dict(sha256=sha(path), bytes=path.stat().st_size)
        return True

    def json(self, path):
        return json.loads(Path(path).read_text(encoding='utf-8-sig')) if self.track(path) else {}

    def events(self, path, daemon=False):
        if not self.track(path):
            return [], []
        rows, malformed = [], []
        with Path(path).open(encoding='utf-8', errors='replace') as stream:
            for line, raw in enumerate(stream, 1):
                request = RX.search(raw) if daemon else None
                if request:
                    rows.append(dict(event_type='received_yield_memory_request', pid=int(request[1]),
                                     message_id=int(request[2]), line=line,
                                     wall_time_text=raw.split()[0], monotonic_ns=None))
                marker = 'NIXIE_EVENT '
                if marker in raw:
                    payload = raw.split(marker, 1)[1]
                elif not daemon and raw.startswith('{'):
                    payload = raw
                else:
                    continue
                try:
                    event = json.loads(payload)
                    if not isinstance(event, dict):
                        raise ValueError('Event is not an object')
                    rows.append(dict(event, line=line))
                except (ValueError, TypeError):
                    malformed.append(line)
        return rows, malformed


def point(event):
    if event is None:
        return None
    return {key: event.get(key) for key in ('line', 'event_type', 'event', 'monotonic_ns',
                                            'pid', 'paused_pid', 'enabled_pid', 'reason')}


def elapsed(a, b):
    if a is None or b is None:
        return None
    x, y = a.get('monotonic_ns'), b.get('monotonic_ns')
    return (y-x)/1e6 if isinstance(x, int) and isinstance(y, int) and y >= x else None


def summarize_yields(events, pid):
    """Match same PID within request/yield generations; never borrow another PID.

    A raw received request has no monotonic timestamp. It supplies message identity
    only. The measured interval starts at explicit yield acknowledgement. Candidate
    wait_ms is the policy's own queue-age observation, reported separately.
    """
    yields = [event for event in events if event.get('event_type') == 'hybrid_active_set'
              and event.get('reason') == 'yield' and event.get('paused_pid') == pid]
    received = [event for event in events if event.get('event_type') == 'received_yield_memory_request'
                and event.get('pid') == pid]
    output = []
    for i, start in enumerate(yields):
        previous_line = yields[i-1]['line'] if i else 0
        next_yield = yields[i+1]['line'] if i+1 < len(yields) else float('inf')
        preceding = [e for e in received if previous_line < e['line'] < start['line']]
        later_receipts = [e['line'] for e in received if e['line'] > start['line']]
        stop = min([next_yield] + later_receipts)
        window = [e for e in events if start['line'] < e['line'] < stop]
        selections = [e for e in window if e.get('event_type') == 'research_policy_selection' and e.get('pid') == pid]
        selected = selections[0] if selections else None
        # Stop at another selection of this PID: endpoints beyond it are ambiguous.
        endpoint_stop = selections[1]['line'] if len(selections) > 1 else stop
        after_selection = [e for e in window if selected and selected['line'] < e['line'] < endpoint_stop]
        admissions = [e for e in after_selection if e.get('event_type') == 'residency_admitted'
                      and e.get('pid') == pid and e.get('success') is True]
        enables = [e for e in after_selection if e.get('event_type') == 'hybrid_active_set'
                   and e.get('reason') == 'enable' and e.get('enabled_pid') == pid]
        admitted = admissions[0] if len(admissions) == 1 else None
        enabled = enables[0] if len(enables) == 1 else None
        candidates = [c for c in (selected or {}).get('candidates', []) if c.get('pid') == pid]
        candidate = candidates[0] if len(candidates) == 1 else None
        missing = []
        for label, value in [('unique_received_request_identity', preceding[0] if len(preceding) == 1 else None),
                             ('selection', selected), ('unique_selected_candidate', candidate),
                             ('residency_admitted', admitted), ('enable', enabled)]:
            if value is None:
                missing.append(label)
        output.append(dict(pid=pid, request=(preceding[0] if len(preceding) == 1 else None),
            yield_point=point(start), selection=point(selected), residency_admitted=point(admitted), enable=point(enabled),
            yield_to_selection_ms=elapsed(start, selected), yield_to_residency_admitted_ms=elapsed(start, admitted),
            yield_to_enable_ms=elapsed(start, enabled), selected_candidate_queue_wait_ms=(candidate or {}).get('wait_ms'),
            selected_candidate_priority=(candidate or {}).get('priority'),
            queue_request_monotonic_ns=None, queue_request_timestamp_status='MISSING_NO_MONOTONIC_EVENT',
            missing=missing))
    return output


def maximum(values):
    values = [x for x in values if isinstance(x, (int, float))]
    return max(values) if values else None


def minimum(values):
    values = [x for x in values if isinstance(x, (int, float))]
    return min(values) if values else None


def select_fields(obj, names):
    return {name: obj.get(name) for name in names}


def mirror_input(base, canonical):
    prefix = '/home/biubiu/nixie-experiments/'
    if not canonical.startswith(prefix):
        return None
    relative = Path(canonical[len(prefix):])
    if '..' in relative.parts or relative.is_absolute():
        return None
    return base/relative


def summarize_run(root, row, reader):
    completion = reader.json(root/'completion.json')
    record = dict(row, root=str(root), completion_status=completion.get('status'),
                  cleanup=completion.get('cleanup'), warnings=[])
    if not completion.get('cleanup'):
        record.update(analysis_status='IN_PROGRESS_OR_MISSING_COMPLETION', metrics={})
        return record
    attempted = completion.get('attempted', [])
    record['mixed_attempts'] = len(attempted)
    if len(attempted) != 1 or not attempted[0].get('path'):
        record.update(analysis_status='NO_UNIQUE_COMPLETED_RUN', metrics={}, error=completion.get('error'))
        return record
    # A canonical WSL path is mapped only inside this run's mirror, by basename.
    folder = root/'mixed-capacity-runs'/Path(attempted[0]['path']).name
    record['run_directory'] = str(folder)
    meta = reader.json(folder/'metadata.json')
    source = reader.json(folder/'results.json')
    validation = reader.json(folder/'independent-mixed-validation.json')
    backend = reader.json(folder/'backend-order-gate.json')
    scene = reader.json(folder/'scene-window.json')
    priority_check = reader.json(folder/'priority-command-check.json') if meta.get('formal_e1') else {}
    epoch = reader.json(folder/'go.json').get('monotonic_ns')
    events, malformed = reader.events(folder/'daemon.trace.log', daemon=True)
    record.update(source_status=source.get('status'), validation_status=validation.get('status'),
        validation_errors=validation.get('errors'), missing_evidence=validation.get('missing_evidence'),
        backend_status=backend.get('status'), scene=scene, priority_command_check=priority_check,
        exit_codes=source.get('all_exit_codes', source.get('exit_codes')),
        foreground_exit_code=source.get('llm_exit_code'), malformed_daemon_lines=malformed,
        identity=select_fields(meta, ['width', 'steps', 'jobs', 'seed', 'requests', 'priority_intent',
            'current_environment', 'build', 'worker_sha256', 'llm_worker_sha256', 'runner_sha256',
            'model_manifest', 'data_manifest', 'formal_e1', 'formal_priority', 'formal_repeat']),
        protocol=select_fields(validation.get('protocol', {}), ['status', 'errors', 'max_active_permissions',
            'positive_migration_operations', 'migration_bytes_by_direction', 'migration_completion']),
        cuBLAS_status=validation.get('cuBLAS', {}).get('status'),
        storage_migration_status=validation.get('raw_storage', {}).get('status'),
        foreground=select_fields(validation.get('foreground', {}), ['status', 'errors', 'requests', 'latency_ms',
            'reference_paths', 'observed_ready_to_complete_ns']))
    pid_map, workers = {}, {}
    for job in ['llm', 'train0', 'train1']:
        result = reader.json(folder/(job+'.result.json'))
        ready = reader.json(folder/(job+'.ready.json'))
        candidates = [obj.get('pid') for obj in [result, ready, source.get('llm', {}) if job == 'llm'
                      else source.get('workers', {}).get(job, {})] if obj.get('pid') is not None]
        if not candidates or len(set(candidates)) != 1:
            record['warnings'].append(job+': missing or inconsistent worker PID')
            continue
        pid = candidates[0]
        if pid in pid_map.values():
            record['warnings'].append(job+': duplicate PID across workers')
            continue
        pid_map[job] = pid
        yield_rows = summarize_yields(events, pid)
        worker = dict(pid=pid, yield_requests=yield_rows, yield_count=len(yield_rows),
                      yield_endpoint_missing_count=sum(bool(x['missing']) for x in yield_rows),
                      max_yield_to_selection_ms=maximum(x['yield_to_selection_ms'] for x in yield_rows),
                      max_yield_to_admission_ms=maximum(x['yield_to_residency_admitted_ms'] for x in yield_rows),
                      max_policy_queue_wait_ms=maximum(x['selected_candidate_queue_wait_ms'] for x in yield_rows))
        if job != 'llm':
            logs, bad = reader.events(folder/(job+'.log'))
            states = [e for e in logs if e.get('phase') == 'after_first_optimizer_step' and e.get('pid') == pid]
            first_state = states[0] if len(states) == 1 else None
            worker.update(first_full_state=point(first_state), first_full_state_from_go_ms=(
                (first_state['monotonic_ns']-epoch)/1e6 if first_state and isinstance(epoch, int) else None),
                full_state_marker_count=len(states), malformed_log_lines=bad, result_steps=result.get('steps'),
                independently_checked_training=validation.get('training', {}).get(job),
                step_completion_count=sum(e.get('event') == 'optimizer_step' and e.get('pid') == pid for e in logs))
            if not first_state:
                record['warnings'].append(job+': no unique complete-state marker')
        workers[job] = worker
    record['pid_map'], record['workers'] = pid_map, workers
    # Validate existing checker receipts against actual mirrored inputs, without rerunning them.
    receipt_checks = []
    for item in validation.get('input_files', []):
        canonical = item.get('path', '')
        path = mirror_input(root.parent, canonical)
        expected = item.get('sha256')
        if path is not None and expected and reader.track(path):
            receipt_checks.append(dict(file=str(path), source_path=canonical,
                                      match=reader.inputs[str(path)]['sha256'] == expected))
        else:
            receipt_checks.append(dict(file=canonical, match=None, status='MISSING_OR_UNRESOLVED_INPUT'))
    record['validation_input_hash_checks'] = receipt_checks
    if any(check['match'] is not True for check in receipt_checks):
        record['warnings'].append('Independent validation input SHA mismatch or missing input')
    host, bad_host = reader.events(root/'host-memory-checks.jsonl')
    record['resources'] = dict(independent=validation.get('resources'),
        windows_samples=len(host), windows_status_counts=dict(Counter(e.get('status', 'MISSING') for e in host)),
        minimum_windows_available_bytes=minimum(e.get('available_bytes') for e in host), malformed_host_lines=bad_host)
    traffic = defaultdict(lambda: dict(operations=0, bytes=0))
    for event in events:
        if event.get('event_type') == 'migration_end' and event.get('success') is True and (event.get('bytes') or 0) > 0:
            key = str(event.get('source'))+'->'+str(event.get('destination'))
            traffic[key]['operations'] += 1
            traffic[key]['bytes'] += event['bytes']
    record['migration'] = dict(successful_positive_traffic_by_direction=dict(traffic),
        trace_observed=bool(events) and not malformed,
        scope='Cumulative positive successful event bytes, not unique state size; checker pairing reported separately.')
    if meta.get('formal_e1'):
        if meta.get('formal_priority') != row.get('priority') or meta.get('formal_repeat') != row.get('repeat'):
            record['warnings'].append('Formal row and metadata identity mismatch')
        if len(priority_check) != 3 or not all(v.get('successful_matching_commands', 0) > 0 for v in priority_check.values()):
            record['warnings'].append('Priority commands missing or unsuccessful')
    for job in ['train0', 'train1']:
        if validation.get('training', {}).get(job, {}).get('status') != 'PASS':
            record['warnings'].append(job+': numerical validation not PASS')
    qualified = (source.get('status') == 'PASS' and completion.get('status') == 'PASS'
        and completion.get('cleanup', {}).get('status') == 'PASS' and not validation.get('errors', ['MISSING'])
        and validation.get('foreground', {}).get('status') == 'PASS'
        and validation.get('protocol', {}).get('status') == 'PASS'
        and validation.get('cuBLAS', {}).get('status') == 'PASS' and backend.get('gate_pass') is True
        and not malformed and not record['warnings'])
    record['analysis_status'] = 'QUALIFIED_OBSERVATION' if qualified else 'RETAINED_NOT_QUALIFIED'
    background = [workers[job] for job in ['train0', 'train1'] if job in workers]
    record['metrics'] = dict(
        max_background_yield_to_selection_ms=maximum(w['max_yield_to_selection_ms'] for w in background),
        max_background_yield_to_admission_ms=maximum(w['max_yield_to_admission_ms'] for w in background),
        max_background_policy_queue_wait_ms=maximum(w['max_policy_queue_wait_ms'] for w in background),
        train0_full_state_from_go_ms=workers.get('train0', {}).get('first_full_state_from_go_ms'),
        train1_full_state_from_go_ms=workers.get('train1', {}).get('first_full_state_from_go_ms'),
        training_full_state_common_window_ms=(scene.get('overlap_ns')/1e6 if isinstance(scene.get('overlap_ns'), int) else None),
        foreground_requests_intersecting_state_window=(len(scene['overlapping_request_ids'])
            if isinstance(scene.get('overlapping_request_ids'), list) else None),
        foreground_p95_e2e_ms=validation.get('foreground', {}).get('latency_ms', {}).get('e2e_ms', {}).get('p95'),
        application_makespan_s=validation.get('application_makespan_s'))
    return record


def paired_contrasts(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[(row.get('repeat'), row.get('priority'), row.get('policy'))].append(row)
    contrasts = []
    for dimension, fixed_values, left, right in [('priority', ['hybrid', 'temporal'], 'original', 'equal'),
                                                ('policy', ['original', 'equal'], 'hybrid', 'temporal')]:
        for fixed in fixed_values:
            pairs, missing = [], []
            for repeat in [1, 2, 3]:
                keys = [(repeat, side, fixed) if dimension == 'priority' else (repeat, fixed, side) for side in [left, right]]
                found = [groups[key] for key in keys]
                if any(len(items) != 1 or items[0].get('analysis_status') != 'QUALIFIED_OBSERVATION' for items in found):
                    missing.append(repeat)
                    continue
                a, b = found[0][0], found[1][0]
                differences = {metric: a['metrics'][metric]-b['metrics'][metric] for metric in a['metrics']
                    if isinstance(a['metrics'][metric], (int, float)) and isinstance(b['metrics'].get(metric), (int, float))}
                pairs.append(dict(repeat=repeat, left_root=a['root'], right_root=b['root'],
                                  left=a['metrics'], right=b['metrics'], left_minus_right=differences))
            metric_values = defaultdict(list)
            for pair in pairs:
                for metric, value in pair['left_minus_right'].items():
                    metric_values[metric].append(value)
            contrasts.append(dict(dimension=dimension, fixed=fixed, difference=left+' minus '+right,
                planned_pairs=3, qualified_pairs=len(pairs), missing_or_unqualified_repeats=missing, pairs=pairs,
                descriptive_median_paired_difference={k: statistics.median(v) for k, v in metric_values.items()}))
    return contrasts


def self_test():
    def event(line, kind, **kw):
        return dict(line=line, event_type=kind, monotonic_ns=line*1000000, **kw)
    events = [event(1, 'received_yield_memory_request', pid=11, message_id=7),
        event(2, 'hybrid_active_set', reason='yield', paused_pid=11),
        event(3, 'research_policy_selection', pid=22, candidates=[dict(pid=22, wait_ms=100)]),
        event(4, 'research_policy_selection', pid=11, candidates=[dict(pid=11, wait_ms=7)]),
        event(5, 'residency_admitted', pid=22, success=True),
        event(6, 'residency_admitted', pid=11, success=True),
        event(7, 'hybrid_active_set', reason='enable', enabled_pid=11)]
    row = summarize_yields(events, 11)[0]
    assert row['yield_to_selection_ms'] == 2 and row['yield_to_residency_admitted_ms'] == 4
    assert row['selected_candidate_queue_wait_ms'] == 7 and row['request']['message_id'] == 7
    assert not row['missing']
    # A new same-PID request ends the generation; do not steal a later selection.
    split = events[:2]+[event(3, 'received_yield_memory_request', pid=11, message_id=8)]+events[3:]
    row = summarize_yields(split, 11)[0]
    assert row['selection'] is None and row['residency_admitted'] is None
    assert summarize_yields(events, 99) == []
    assert elapsed(dict(monotonic_ns=20), dict(monotonic_ns=10)) is None
    assert all(c['qualified_pairs'] == 0 for c in paired_contrasts([]))
    assert mirror_input(Path('/mirror'), '/home/biubiu/nixie-experiments/reference/run/results.json') == Path('/mirror/reference/run/results.json')
    assert mirror_input(Path('/mirror'), '/home/biubiu/nixie-experiments/../outside') is None
    print(json.dumps(dict(status='PASS', checks=['same_pid_matching', 'candidate_wait_separate',
        'new_request_boundary', 'missing_pid', 'negative_time_rejected', 'missing_pairs_not_imputed',
        'reference_paths_keep_run_identity', 'path_escape_rejected'])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--batch', default='e1-formal-01')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--include-exploratory', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if args.out is None or args.out.exists():
        parser.error('--out must name a new directory')
    reader = Reader()
    design = reader.json(args.base/args.batch/'design.json')
    progress = reader.json(args.base/args.batch/'progress.json')
    order = design.get('order', [])
    progress_by_root = {row['root_name']: row for row in progress.get('rows', [])}
    formal = []
    for row in order:
        current = dict(row)
        current.update(progress_by_root.get(row['root_name'], {}))
        current['orchestration_status'] = progress_by_root.get(row['root_name'], {}).get('status', 'MISSING')
        formal.append(summarize_run(args.base/row['root_name'], current, reader)
                      if current['orchestration_status'] not in ('RUNNING', 'UNEXECUTED', 'MISSING')
                      else dict(current, root=str(args.base/row['root_name']), analysis_status='NOT_YET_COMPLETED', metrics={}))
    exploration = []
    if args.include_exploratory:
        for policy in ['hybrid', 'temporal']:
            exploration.append(summarize_run(args.base/('resume-20261118-low-'+policy+'-01'),
                dict(priority='equal', policy=policy, repeat=None, formal_repetitions=0), reader))
    planned = design.get('planned')
    counts = dict(planned=planned, designed_rows=len(order),
        orchestration_status_counts=dict(Counter(r['orchestration_status'] for r in formal)),
        orchestration_stages_started=sum(bool(r.get('started_at')) for r in formal),
        mixed_attempts_in_finalized_stages=sum(r.get('mixed_attempts', 0) for r in formal),
        unexecuted=sum(r['orchestration_status'] == 'UNEXECUTED' for r in formal),
        preflight_refusals=sum(r['orchestration_status'].startswith('NOT_RUN') for r in formal),
        failed_or_missing_completion=sum(r['orchestration_status'].startswith('FAIL') for r in formal),
        source_status_counts=dict(Counter(r.get('source_status', 'NO_FINAL_SOURCE') for r in formal)),
        qualified_observations=sum(r.get('analysis_status') == 'QUALIFIED_OBSERVATION' for r in formal),
        scene_covered=sum(r.get('scene', {}).get('status') == 'COVERED' for r in formal),
        scene_not_covered=sum(r.get('scene', {}).get('status') not in (None, 'COVERED') for r in formal),
        positive_migration_runs=sum(bool(r.get('migration', {}).get('successful_positive_traffic_by_direction')) for r in formal),
        analysis_status_counts=dict(Counter(r['analysis_status'] for r in formal)))
    result = dict(schema=SCHEMA, analyzer_sha256=sha(Path(__file__)), batch=str(args.base/args.batch),
        counts=counts, formal_runs=formal, exploratory_runs=exploration, contrasts=paired_contrasts(formal),
        missing_files=sorted(set(reader.missing)), input_files=reader.inputs,
        limitations=[
            'Only explicitly observed same-PID monotonic events are subtracted. Received request wall time is identity only.',
            'Yield-to-selection starts after explicit yield handling, not at API entry or queue insertion. Candidate wait_ms is a separate policy observation.',
            'First complete-state marker is logical application state; it does not prove physical residency or device simultaneous execution.',
            'Missing scene, missing events, refused, failed, cancelled and unexecuted runs are retained; no outcome is imputed.',
            'The three repeats use fixed seeds and instrumented workloads. Pair differences are descriptive, not stable tail-latency or performance claims.',
            'Priority contrasts hold policy fixed; policy contrasts hold priority fixed. Exploratory cases are excluded from formal contrasts.',
            'Source files and existing validation reports are read only. Existing checks are summarized, not replaced by a fresh validation.'])
    args.out.mkdir(parents=True)
    (args.out/'summary.json').write_text(json.dumps(result, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    rows = []
    for cohort, items in [('formal', formal), ('exploratory', exploration)]:
        for item in items:
            rows.append(dict(cohort=cohort, root=item['root'], repeat=item.get('repeat'), priority=item.get('priority'),
                policy=item.get('policy'), orchestration_status=item.get('orchestration_status'),
                analysis_status=item.get('analysis_status'), source_status=item.get('source_status'),
                scene_status=item.get('scene', {}).get('status'), **item.get('metrics', {})))
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with (args.out/'runs.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(dict(output=str(args.out), counts=counts, exploratory=len(exploration))))


if __name__ == '__main__':
    main()
