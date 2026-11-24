"""CPU-only temporal evidence: Stop, lease drain, sync, migration, resume/progress.

Reads immutable raw runs and writes a separate derived directory. Intervals are
host-observed envelopes, not CUDA device activity or a causal critical-path DAG.
No successful run/copy is inferred from a completed application or an Enable.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import re


SCHEMA = 'nixie-switch-temporal-evidence-v2'
ANSI = re.compile(r'\x1b\[[0-9;]*m')
TASK_EVENTS = {'initialize', 'ready', 'optimizer_step', 'first_step_ready',
               'first_step_released', 'complete', 'failure', 'request_done',
               'allocation_stage_requested', 'allocation_stage_approved'}
TRACE_EVENTS = {'schedule_switch_start', 'schedule_switch_end', 'hybrid_stop_start',
                'hybrid_stop_failed', 'hybrid_failure', 'hybrid_active_set', 'hybrid_admission',
                'quiesce_begin', 'quiesce_leases_drained', 'quiesce_cuda_stage',
                'quiesce_end', 'migration_start', 'migration_end', 'migration_cancelled',
                'migration_task_start', 'migration_task_end', 'migration_task_failed',
                'hybrid_schedule_wait_for_exit', 'hybrid_schedule_cancelled_os_dead',
                'hybrid_schedule_exit_timeout', 'migration_response_failure',
                'migration_process_exit_cancelled', 'migration_workers_drained',
                'migration_cuda_failure', 'gpu_space_token'}


def timestamp(row):
    value = row.get('monotonic_ns')
    return value if type(value) is int and value >= 0 else None


def origin(row):
    return {key: row[key] for key in ['_file', '_line'] if key in row}


def read_rows(path, *, filtered=True):
    rows, errors, count = [], [], 0
    digest = hashlib.sha256()
    decoder = json.JSONDecoder()
    with Path(path).open('rb') as handle:
        for number, raw in enumerate(handle, 1):
            digest.update(raw)
            line = ANSI.sub('', raw.decode('utf8', errors='replace')).strip()
            if 'NIXIE_EVENT ' in line:
                line = line.split('NIXIE_EVENT ', 1)[1].strip()
            elif not line.startswith('{'):
                continue
            try:
                row, end = decoder.raw_decode(line)
                if not isinstance(row, dict) or line[end:].strip():
                    raise ValueError('not one complete JSON object')
            except ValueError as error:
                errors.append(f'{Path(path).name}:{number}: {error}')
                continue
            count += 1
            if not filtered or row.get('event') in TASK_EVENTS or row.get('event_type') in TRACE_EVENTS:
                row.update(_file=Path(path).name, _line=number)
                rows.append(row)
    return rows, dict(path=str(path), bytes=Path(path).stat().st_size,
                     sha256=digest.hexdigest(), json_records=count), errors


def merged(spans):
    result = []
    for left, right in sorted((a, b) for a, b in spans if b > a):
        if result and left <= result[-1][1]:
            result[-1][1] = max(result[-1][1], right)
        else:
            result.append([left, right])
    return result


def union_ns(spans):
    return sum(right - left for left, right in merged(spans))


def clipped(spans, left, right):
    return [(max(left, a), min(right, b)) for a, b in spans if b > left and a < right]


def partition(intervals, left, right):
    """Exclusive atomic segments. Their total equals the observed wall span."""
    changes = defaultdict(Counter)
    changes[left]; changes[right]
    for interval in intervals:
        a, b = max(left, interval['start_ns']), min(right, interval['end_ns'])
        if a >= b:
            continue
        label = interval['stage']
        changes[a][label] += 1
        changes[b][label] -= 1
    active, previous, output = Counter(), None, []
    for stamp in sorted(changes):
        if previous is not None and stamp > previous:
            labels = sorted(key for key, count in active.items() if count > 0)
            output.append(dict(start_ns=previous, end_ns=stamp, duration_ns=stamp-previous,
                               labels=labels or ['unattributed']))
        active.update(changes[stamp])
        previous = stamp
    return output


def pair_trace(rows, observation_end):
    """Keep failed/incomplete attempts; never deduplicate duplicate evidence."""
    intervals, errors, pending = [], [], defaultdict(list)
    pending_tasks = defaultdict(list)
    unsubmitted_cancellations = defaultdict(list)
    quiescence = defaultdict(list)
    for row in rows:
        kind, stamp = row.get('event_type'), timestamp(row)
        if stamp is None:
            continue
        if kind and kind.startswith('quiesce_'):
            quiescence[(row.get('pid'), row.get('sequence'))].append(row)
        key = (row.get('pid'), row.get('device'), row.get('allocation_id'),
               row.get('source'), row.get('migration_cycle_id'))
        if kind == 'migration_process_exit_cancelled' and row.get('rpc_submitted') is False:
            unsubmitted_cancellations[key].append(row)
        if kind == 'migration_task_start':
            pending_tasks[row.get('pid')].append(row)
        elif kind == 'migration_task_end':
            duration=row.get('duration_ns')
            expected=stamp-duration if type(duration) is int and 0<=duration<=stamp else None
            candidates=[r for r in pending_tasks[row.get('pid')] if timestamp(r)==expected]
            if len(candidates)!=1:
                errors.append(f'{origin(row)}: migration task has {len(candidates)} matching starts')
            else:
                start=candidates[0];pending_tasks[row.get('pid')].remove(start)
                intervals.append(dict(stage='migration_task_envelope',start_ns=timestamp(start),end_ns=stamp,
                    pid=row.get('pid'),status='terminal_observed_outcome_unencoded',start=origin(start),end=origin(row)))
        if kind in {'migration_start', 'migration_end', 'migration_cancelled'}:
            if kind == 'migration_start':
                pending[key].append(row)
                continue
            starts = pending[key]
            duration = row.get('duration_ns')
            if kind == 'migration_cancelled' and duration is None and unsubmitted_cancellations[key]:
                cancellation=unsubmitted_cancellations[key].pop(0)
                # There was no submitted copy and therefore no invented start
                # or duration. Retain a zero-width cancellation observation.
                intervals.append(dict(stage='unsubmitted_transfer_cancellation',start_ns=stamp,end_ns=stamp,
                    pid=row.get('pid'),allocation_id=row.get('allocation_id'),
                    migration_cycle_id=row.get('migration_cycle_id'),status='no_copy_cancelled',bytes=0,
                    planned_bytes=row.get('planned_bytes'),start=None,end=origin(row),
                    cancellation=origin(cancellation),error=row.get('error')))
                continue
            expected = stamp-duration if type(duration) is int and 0 <= duration <= stamp else None
            candidates = [r for r in starts if timestamp(r) == expected] if expected is not None else starts[:]
            if len(candidates) != 1:
                errors.append(f'{origin(row)}: copy terminal has {len(candidates)} matching starts')
                continue
            start = candidates[0]; starts.remove(start)
            intervals.append(dict(stage='copy_'+str(row.get('source'))+'_to_'+str(row.get('destination')),
                start_ns=timestamp(start), end_ns=stamp, pid=row.get('pid'),
                allocation_id=row.get('allocation_id'), planned_destination=start.get('destination'),
                migration_cycle_id=row.get('migration_cycle_id'),
                status='success' if kind=='migration_end' and row.get('success') is True else 'failed_or_cancelled',
                bytes=row.get('bytes') if row.get('success') is True else None,
                planned_bytes=start.get('planned_bytes'), start=origin(start), end=origin(row),
                error=row.get('error')))
    for starts in pending.values():
        for start in starts:
            intervals.append(dict(stage='copy_'+str(start.get('source'))+'_to_'+str(start.get('destination')),
                start_ns=timestamp(start), end_ns=max(timestamp(start), observation_end), pid=start.get('pid'),
                allocation_id=start.get('allocation_id'), status='right_censored_no_terminal', bytes=None,
                migration_cycle_id=start.get('migration_cycle_id'),
                planned_destination=start.get('destination'), planned_bytes=start.get('planned_bytes'),
                start=origin(start), end=None))
    for starts in pending_tasks.values():
        for start in starts:
            intervals.append(dict(stage='migration_task_envelope',start_ns=timestamp(start),end_ns=observation_end,
                pid=start.get('pid'),status='right_censored_no_terminal',start=origin(start),end=None))
    attempts = []
    for (pid, sequence), events in sorted(quiescence.items(), key=lambda item: min(timestamp(r) for r in item[1])):
        starts = [r for r in events if r['event_type']=='quiesce_begin']
        ends = [r for r in events if r['event_type']=='quiesce_end']
        drains = [r for r in events if r['event_type']=='quiesce_leases_drained']
        stages = defaultdict(list)
        for row in events:
            if row['event_type']=='quiesce_cuda_stage': stages[row.get('stage')].append(row)
        if len(starts)!=1 or len(ends)>1 or len(drains)>1 or any(len(v)>1 for v in stages.values()):
            errors.append(f'pid={pid} sequence={sequence}: ambiguous/missing quiescence boundary')
            continue
        start = starts[0]; end = ends[0] if ends else None
        terminal = timestamp(end) if end else observation_end
        if terminal < timestamp(start):
            errors.append(f'pid={pid} sequence={sequence}: reversed quiescence'); continue
        attempt = dict(pid=pid, sequence=sequence, start_ns=timestamp(start), end_ns=terminal,
                       status='success' if end and end.get('sync_success') is True else 'failed' if end else 'right_censored_no_terminal',
                       sync_success=end.get('sync_success') if end else None, in_flight_begin=start.get('in_flight'),
                       source=[origin(r) for r in events], raw_cuda_errors=[{k:r.get(k) for k in ['stage','cuda_result','cuda_result_name','monotonic_ns']} for r in events if r.get('cuda_result',0)!=0])
        def add(stage, left, right):
            if left <= right:
                intervals.append(dict(stage=stage, start_ns=left, end_ns=right, pid=pid, sequence=sequence,
                                      status=attempt['status']))
            else: errors.append(f'pid={pid} sequence={sequence}: reversed {stage}')
        if drains:
            drain = drains[0]
            if drain.get('active_leases') != 0 or not timestamp(start) <= timestamp(drain) <= terminal:
                errors.append(f'pid={pid} sequence={sequence}: invalid drain observation')
            else:
                attempt['lease_drain_ns'] = timestamp(drain)-timestamp(start)
                attempt['lease_drain_evidence'] = 'explicit_zero_leases_before_cuda'
                add('lease_drain', timestamp(start), timestamp(drain))
        else:
            attempt['lease_drain_ns'] = None
            attempt['lease_drain_evidence'] = 'unmeasured_in_legacy_trace'
            enumeration = stages.get('device_enumeration', [])
            if enumeration:
                attempt['legacy_drain_plus_enumeration_ns'] = timestamp(enumeration[0])-timestamp(start)
                add('legacy_drain_plus_enumeration', timestamp(start), timestamp(enumeration[0]))
        select = stages.get('context_select', [])
        sync = stages.get('context_synchronize', [])
        if select and sync:
            attempt['context_sync_bracket_ns'] = timestamp(sync[0])-timestamp(select[0])
            add('context_sync_bracket', timestamp(select[0]), timestamp(sync[0]))
        else: attempt['context_sync_bracket_ns'] = None
        if drains and select: add('context_setup_bracket', timestamp(drains[0]), timestamp(select[0]))
        if sync and end: add('context_finalize_bracket', timestamp(sync[0]), terminal)
        attempts.append(attempt)
    return intervals, attempts, errors


def task_windows(rows, observation_end):
    groups, windows, errors = defaultdict(list), {}, []
    for row in rows:
        if row.get('event') in TASK_EVENTS and type(row.get('pid')) is int:
            groups[row['pid']].append(row)
    for pid, records in groups.items():
        records.sort(key=lambda r: timestamp(r) or 0)
        steps = [r for r in records if r.get('event')=='optimizer_step']
        valid_steps, previous_step, previous_samples = [], 0, 0
        for row in steps:
            if (type(row.get('step')) is not int or row['step']<=previous_step
                    or type(row.get('samples')) is not int or row['samples']<=previous_samples
                    or type(row.get('loss')) not in (float,int) or not math.isfinite(row['loss'])):
                errors.append(f'{origin(row)}: invalid effective training progress'); continue
            valid_steps.append(row); previous_step=row['step']; previous_samples=row['samples']
        holds = [r for r in records if r.get('event')=='first_step_ready']
        releases = [r for r in records if r.get('event')=='first_step_released']
        completes = [r for r in records if r.get('event')=='complete']
        failures = [r for r in records if r.get('event')=='failure']
        if holds and not releases: steady_start, start_reason = None, 'first_step_held_without_release'
        elif releases: steady_start, start_reason = timestamp(releases[0]), 'first_step_released'
        elif valid_steps: steady_start, start_reason = timestamp(valid_steps[0]), 'first_optimizer_step_completed'
        else: steady_start, start_reason = None, 'no_completed_first_step'
        train_end = timestamp(valid_steps[-1]) if completes and valid_steps else min([timestamp(r) for r in failures]+[observation_end])
        windows[pid] = dict(pid=pid, job=next((r.get('job') or r.get('kind') for r in records if r.get('job') or r.get('kind')), str(pid)),
            kind=next((r.get('kind') for r in records if r.get('kind')), 'unknown'),
            steady_start_ns=steady_start, start_reason=start_reason, training_end_ns=train_end,
            end_evidence='last_completed_optimizer_step' if completes and valid_steps else 'failure_or_observation_censor',
            completed=bool(completes), failure=bool(failures), valid_steps=valid_steps,
            first_observation_ns=min(timestamp(r) for r in records if timestamp(r) is not None))
    return windows, errors


def analyze_records(rows, meta, result, *, arrivals=()):
    rows = sorted(rows, key=lambda r: timestamp(r) if timestamp(r) is not None else -1)
    observed_end = max([timestamp(r) for r in rows if timestamp(r) is not None]
                       +[result.get('controller_finished_ns') or 0])
    intervals, quiescence, errors = pair_trace(rows, observed_end)
    windows, task_errors = task_windows(rows, observed_end); errors.extend(task_errors)
    daemon = [r for r in rows if r.get('event_type') and r.get('source')!='sidecar']
    stops = [r for r in daemon if r.get('event_type')=='hybrid_stop_start']
    switches = [r for r in daemon if r.get('event_type')=='schedule_switch_start']
    cycles = []
    for index, stop in enumerate(stops):
        left = timestamp(stop)
        prior = [r for r in switches if timestamp(r)<=left]
        switch = prior[-1] if prior else None
        incoming = switch.get('pid') if switch else None
        next_switch = next((timestamp(r) for r in switches if timestamp(r)>left), observed_end)
        next_stop = timestamp(stops[index+1]) if index+1<len(stops) else observed_end
        bound = min(next_switch, next_stop, observed_end)
        stop_acks = [r for r in daemon if left<=timestamp(r)<bound and r.get('event_type')=='hybrid_active_set' and r.get('reason')=='all_live_stopped']
        enables = [r for r in daemon if left<=timestamp(r)<bound and r.get('event_type')=='hybrid_active_set' and r.get('reason')=='enable' and r.get('enabled_pid')==incoming]
        ack = stop_acks[0] if len(stop_acks)==1 else None
        enable = enables[0] if len(enables)==1 else None
        if len(stop_acks)>1 or len(enables)>1: errors.append(f'{origin(stop)}: ambiguous stop/enable match')
        control_end = timestamp(enable) if enable else bound
        window = windows.get(incoming, {})
        phase = 'unknown_incoming_or_workload'
        if window.get('kind')=='train':
            steady = window.get('steady_start_ns')
            if steady is None: phase=window.get('start_reason')
            elif left<steady: phase='initialization_or_first_step_or_hold'
            elif left>=window['training_end_ns']: phase='post_training_evaluation_or_exit'
            else: phase='steady_training'
        first_progress = next((r for r in window.get('valid_steps',[]) if enable and timestamp(r)>timestamp(enable)), None)
        progress_end = timestamp(first_progress) if first_progress else min(window.get('training_end_ns',observed_end),observed_end)
        progress_end = max(left, progress_end)
        local = [i for i in intervals if i['end_ns']>left and i['start_ns']<control_end]
        copy_spans=[(i['start_ns'],i['end_ns']) for i in local if i['stage'].startswith('copy_')]
        success_spans=[(i['start_ns'],i['end_ns']) for i in local if i['stage'].startswith('copy_') and i['status']=='success']
        censor_spans=[(i['start_ns'],i['end_ns']) for i in local if i['stage'].startswith('copy_') and i['status']=='right_censored_no_terminal']
        task_spans=[(i['start_ns'],i['end_ns']) for i in local if i['stage']=='migration_task_envelope']
        partitions=partition(local,left,control_end)
        stage_times=Counter()
        for atom in partitions: stage_times[' + '.join(atom['labels'])] += atom['duration_ns']
        q = [dict(a, role='stop_ack' if ack and a['start_ns']<timestamp(ack) else 'post_stop_capability_probe')
             for a in quiescence if left<=a['start_ns']<control_end]
        status = 'stop_without_enable_right_censored' if not enable else 'enabled_without_progress_right_censored' if not first_progress else 'progress_observed'
        if any(a['status']=='failed' for a in q) or any(i['status']=='failed_or_cancelled' for i in local): status='observed_failure'
        runtime_failures=[r for r in daemon if left<=timestamp(r)<=control_end and
                          r.get('event_type') in {'hybrid_failure','hybrid_stop_failed','migration_task_failed'}]
        if runtime_failures: status='observed_runtime_failure'
        cycles.append(dict(cycle=index, incoming_pid=incoming, stop_epoch=stop.get('epoch'),
            ack_epoch=ack.get('epoch') if ack else None, target_pids=stop.get('target_pids',[]),
            stop_ns=left, stop_ack_ns=timestamp(ack) if ack else None,
            enable_ns=timestamp(enable) if enable else None, control_observed_end_ns=control_end,
            first_progress_ns=timestamp(first_progress) if first_progress else None,
            first_progress_step=first_progress.get('step') if first_progress else None,
            progress_observed_end_ns=progress_end, phase=phase, primary_eligible=phase=='steady_training',
            status=status, stop_to_enable_ns=timestamp(enable)-left if enable else None,
            control_observed_ns=control_end-left,
            stop_to_progress_ns=timestamp(first_progress)-left if first_progress else None,
            enable_to_progress_ns=timestamp(first_progress)-timestamp(enable) if first_progress and enable else None,
            intervening_stops_before_progress=sum(left<timestamp(r)<progress_end for r in stops),
            copy_union_ns=union_ns(clipped(copy_spans,left,control_end)),
            successful_copy_envelope_union_ns=union_ns(clipped(success_spans,left,control_end)),
            censored_copy_observation_union_ns=union_ns(clipped(censor_spans,left,control_end)),
            migration_task_envelope_union_ns=union_ns(clipped(task_spans,left,control_end)),
            copy_attempts=sum(i['stage'].startswith('copy_') for i in local),
            failed_or_incomplete_copy_attempts=sum(i['stage'].startswith('copy_') and i['status']!='success' for i in local),
            runtime_failures=[dict(r) for r in runtime_failures],
            stage_partition_ns=dict(stage_times), stage_partition=partitions, quiescence=q,
            source=dict(stop=origin(stop), ack=origin(ack) if ack else None, enable=origin(enable) if enable else None,
                        progress=origin(first_progress) if first_progress else None)))
    stop_spans=[(c['stop_ns'],c['control_observed_end_ns']) for c in cycles]
    copy_spans=[(i['start_ns'],i['end_ns']) for i in intervals if i['stage'].startswith('copy_')]
    requests, request_errors = request_exposures(rows, arrivals, observed_end, stop_spans, copy_spans)
    errors.extend(request_errors)
    primary=[c for c in cycles if c['primary_eligible']]
    return dict(schema=SCHEMA, source_status=result.get('status','UNKNOWN'),
        analysis_status='INVALID_INPUT' if errors else 'DESCRIPTIVE_ONLY', errors=errors,
        observed_end_ns=observed_end, cycles=cycles, intervals=intervals, quiescence=quiescence,
        terminal_observations=[dict(r) for r in rows if r.get('event_type') in {
            'migration_response_failure','migration_process_exit_cancelled','migration_workers_drained',
            'migration_cuda_failure','gpu_space_token','hybrid_failure','hybrid_stop_failed'}],
        training_windows=[{k:v for k,v in value.items() if k!='valid_steps'} for value in windows.values()],
        requests=requests,
        summary=dict(all_stop_cycles=len(cycles), primary_steady_training_cycles=len(primary),
            phases=dict(Counter(c['phase'] for c in cycles)), outcomes=dict(Counter(c['status'] for c in cycles)),
            primary_control_union_ns=union_ns((c['stop_ns'],c['control_observed_end_ns']) for c in primary),
            primary_stop_to_progress_observed_union_ns=union_ns((c['stop_ns'],c['progress_observed_end_ns']) for c in primary),
            copy_attempts=sum(i['stage'].startswith('copy_') for i in intervals),
            incomplete_copy_attempts=sum(i['stage'].startswith('copy_') and i['status']=='right_censored_no_terminal' for i in intervals),
            unsubmitted_transfer_cancellations=sum(i['stage']=='unsubmitted_transfer_cancellation' for i in intervals),
            copied_bytes=sum(i.get('bytes') or 0 for i in intervals if i['stage'].startswith('copy_') and i['status']=='success'),
            process_exit_capacity_token_bytes=sum(r.get('released_bytes') or 0 for r in rows
                if r.get('event_type')=='gpu_space_token' and r.get('reason')=='ProcessExited'),
            explicit_lease_drain_attempts=sum(q.get('lease_drain_ns') is not None for q in quiescence),
            legacy_unmeasured_lease_drain_attempts=sum(q.get('lease_drain_ns') is None for q in quiescence),
            completed_requests=sum(r['status']=='completed' for r in requests),
            censored_requests=sum(r['status']!='completed' for r in requests),
            declared_requests=meta.get('requests')),
        limitations=[
            'This is a host-observed temporal envelope, not a device critical-path DAG or causal slowdown estimate.',
            'Primary training starts after the first optimizer step and any explicit hold release; initialization, first-step Adam allocation and evaluation/exit remain separate rows.',
            'No leases-drained event in legacy traces means drain and device enumeration cannot be separated.',
            'CUDA stage completion brackets include instrumentation/setup overhead; copy RPC envelopes include waiting and are not CUPTI activity.',
            'Unfinished copy intervals end at observation censoring, not a measured copy completion. Successful and censored envelope unions are reported separately.',
            'migration_task_end is emitted before checking the task Result and therefore does not encode success.',
            'HostMem-to-Storage and Storage-to-HostMem direct execution paths have no per-copy events in this build; missing spans remain unattributed.',
            'Intervals within and across cycles overlap. Only interval unions and exclusive label partitions are additive.',
            'A successful progress observation does not retire a failed run or replace numerical/protocol validation.',
            'A completed optimizer step can follow multiple intervening Stop cycles; its recovery envelope cannot be assigned solely to one Stop.',
        ])


def request_exposures(rows, arrivals, observed_end, stop_spans, copy_spans):
    done, errors = {}, []
    for row in rows:
        if row.get('event')=='request_done':
            key=row.get('request_id')
            if key in done: errors.append(f'duplicate completed request {key}')
            else: done[key]=row
    published={}
    for row in arrivals:
        key=row.get('request_id')
        if key in published: errors.append(f'duplicate arrival request {key}')
        else: published[key]=row
    for key,row in done.items(): published.setdefault(key,row)
    output=[]
    for key,arrival in sorted(published.items(),key=lambda item:str(item[0])):
        row=done.get(key); left=arrival.get('arrival_ns')
        right=row.get('done_ns') if row else observed_end
        if type(left) is not int or type(right) is not int or right<left:
            errors.append(f'invalid request time bounds {key}'); continue
        if row and row.get('arrival_ns')!=left: errors.append(f'arrival mismatch for request {key}')
        service=row.get('service_start_ns') if row else None
        output.append(dict(request_id=key,status='completed' if row else 'right_censored_not_completed',
            arrival_ns=left,service_start_ns=service,done_ns=right if row else None,observed_end_ns=right,
            e2e_ns=right-left if row else None,observed_lower_bound_ns=right-left,
            ttft_ms=row.get('ttft_ms') if row else None,tpot_ms=row.get('tpot_ms') if row else None,
            stop_control_exposure_union_ns=union_ns(clipped(stop_spans,left,right)),
            copy_exposure_union_ns=union_ns(clipped(copy_spans,left,right)),
            source=dict(arrival=origin(arrival),complete=origin(row) if row else None)))
    return output, errors


def analyze_folder(folder):
    folder=Path(folder); inputs=[]; rows=[]; errors=[]
    def document(name):
        path=folder/name
        if not path.exists(): return {}
        data=path.read_bytes(); inputs.append(dict(path=str(path),bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
        return json.loads(data)
    meta,result=document('metadata.json'),document('results.json')
    daemon=folder/'daemon.trace.log'
    if not daemon.exists(): daemon=folder/'daemon.stdout.log'
    paths=([daemon] if daemon.exists() else [])+sorted({p for pattern in ['train*.log','llm*.log','pressure*.log','task*.log'] for p in folder.glob(pattern)})
    for path in paths:
        records,receipt,problems=read_rows(path)
        rows.extend(records); inputs.append(receipt); errors.extend(problems)
    arrivals=[]
    if (folder/'arrivals.jsonl').exists():
        arrivals,receipt,problems=read_rows(folder/'arrivals.jsonl',filtered=False)
        inputs.append(receipt); errors.extend(problems)
    report=analyze_records(rows,meta,result,arrivals=arrivals)
    report.update(run_id=folder.name,input_files=inputs,daemon_stream=daemon.name if daemon.exists() else None)
    report['errors'].extend(errors)
    if errors: report['analysis_status']='INVALID_INPUT'
    return report


def write_outputs(report, destination):
    destination=Path(destination); destination.mkdir(parents=True,exist_ok=False)
    (destination/'critical-path.json').write_text(json.dumps(report,indent=2)+'\n')
    for name,records in [('cycles',report['cycles']),('requests',report['requests']),('intervals',report['intervals'])]:
        fields=sorted({key for row in records for key,value in row.items() if not isinstance(value,(dict,list))})
        with (destination/(name+'.csv')).open('w',newline='') as handle:
            writer=csv.DictWriter(handle,fields,extrasaction='ignore'); writer.writeheader(); writer.writerows(records)
    with (destination/'exclusive-stage-partitions.csv').open('w',newline='') as handle:
        writer=csv.DictWriter(handle,['cycle','phase','start_ns','end_ns','duration_ns','labels']);writer.writeheader()
        for cycle in report['cycles']:
            for atom in cycle['stage_partition']:
                writer.writerow(dict(cycle=cycle['cycle'],phase=cycle['phase'],**dict(atom,labels=' + '.join(atom['labels']))))
    (destination/'summary.json').write_text(json.dumps(dict(run_id=report['run_id'],source_status=report['source_status'],
        analysis_status=report['analysis_status'],**report['summary']),indent=2)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir',type=Path); parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.resolve()==args.run_dir.resolve() or args.run_dir.resolve() in args.output.resolve().parents:
        parser.error('derived output must be outside the immutable run directory')
    report=analyze_folder(args.run_dir); write_outputs(report,args.output)
    print(json.dumps(dict(run_id=report['run_id'],analysis_status=report['analysis_status'],**report['summary'])))
    if report['errors']: raise SystemExit(2)


if __name__=='__main__': main()
