"""Independent evidence audit of OS-dead migration cancellation, never copy success.

Daemon OS-death observations are the evidence boundary; this cannot prove kernel
liveness independently or numerical correctness. Legacy reports are preserved.
"""
import argparse, hashlib, json
from collections import Counter
from pathlib import Path
from validate_backend_order import identity, rows


def stamp(e):
    return e.get('monotonic_ns') if type(e.get('monotonic_ns')) is int else -1


def key(e):
    return identity(e), e.get('migration_cycle_id'), e.get('source'), e.get('destination')


def audit(events, task_records_by_pid=None):
    events = [dict(e, _index=i) for i, e in enumerate(events)]
    ordered = sorted(events, key=lambda e: (stamp(e), e['_index']))
    cancellations = [e for e in ordered if e.get('event_type') == 'migration_process_exit_cancelled']
    failures = [e for e in ordered if e.get('event_type') == 'migration_response_failure']
    errors = []; accepted = []; used_ends = set(); used_failures = set(); counts = Counter()
    def error(code, e, detail):
        errors.append(dict(code=code, index=e.get('_index'), line=e.get('_line'),
                           identity=identity(e), migration_cycle_id=e.get('migration_cycle_id'), detail=detail))
    for c in cancellations:
        before = len(errors); ck = key(c); cid, cycle, source, destination = ck
        t = stamp(c); dead = c.get('os_death_observed_ns'); size = c.get('planned_bytes')
        if (cid is None or type(cycle) is not int or cycle <= 0 or t < 0
                or type(size) is not int or size <= 0
                or (source, destination) not in {('gpu','shm'), ('shm','gpu')}):
            error('INVALID_CANCEL_IDENTITY', c, 'Need complete generated identity, cycle, size, time and GPU direction'); continue
        if (c.get('os_confirmed_dead') is not True or type(dead) is not int or not 0 <= dead <= t
                or c.get('copy_success') is not False or c.get('data_ready') is not False
                or type(c.get('rpc_submitted')) is not bool):
            error('INVALID_DEATH_OR_NO_COPY_PROOF', c, 'OS death must precede no-copy/no-ready cancellation')
        cutoff=dead if type(dead) is int and 0 <= dead <= t else t
        ends = [e for e in ordered if e.get('event_type') == 'migration_cancelled' and key(e) == ck
                and stamp(e) >= t and e.get('error') == c.get('reason') and e['_index'] not in used_ends]
        if len(ends) != 1:
            error('NO_UNIQUE_CANCEL_ENDPOINT', c, str(len(ends))); continue
        end = ends[0]; used_ends.add(end['_index']); end_t = stamp(end)
        if end.get('success') is not False or end.get('bytes') != 0 or end.get('planned_bytes') != size:
            error('CANCELLATION_REPORTED_AS_COPY', end, 'Exact zero bytes, false success and unchanged size required')
        starts = [e for e in ordered if e.get('event_type') == 'migration_start' and key(e) == ck and stamp(e) <= t]
        start_t = cutoff
        if c.get('rpc_submitted') is True:
            duration = end.get('duration_ns')
            matched = [e for e in starts if type(duration) is int and duration >= 0 and stamp(e) == end_t-duration]
            if len(matched) != 1:
                error('SUBMITTED_CANCEL_WITHOUT_UNIQUE_START', c, 'Duration must identify one original start')
            else:
                start_t = stamp(matched[0])
                if matched[0].get('planned_bytes') != size or type(dead) is not int or dead < start_t:
                    error('SUBMITTED_CANCEL_ORDER_OR_SIZE', c, 'Observed death must follow submission; size unchanged')
            relevant_failure = [e for e in failures if identity(e) == cid and e.get('migration_cycle_id') == cycle
                                and start_t <= stamp(e) <= t]
            reason = str(c.get('reason', ''))
            if reason.startswith('Failed '):
                if len(relevant_failure) != 1:
                    error('NO_UNIQUE_TYPED_FAILURE', c, 'A wrong-identity Success/AlreadyFreed must not be cancelled')
                else:
                    f = relevant_failure[0]; used_failures.add(f['_index'])
                    if (f.get('policy') != 'typed_failure_requires_os_death' or f.get('copy_success') is not False
                            or f.get('planned_bytes') != size or type(dead) is not int or stamp(f) > dead
                            or type(f.get('quiescent')) is not bool or not isinstance(f.get('reason'),str) or not f['reason']):
                        error('INVALID_TYPED_FAILURE_PROOF', f, 'Typed Failure remains failed and precedes OS-death proof')
            elif not reason.startswith(('D2H transport error cancelled after OS-confirmed exit:',
                                         'H2D transport error cancelled after OS-confirmed exit:')):
                error('UNRECOGNIZED_SUBMITTED_CANCEL_PATH', c, reason)
        else:
            if starts or end.get('duration_ns') is not None:
                error('UNSUBMITTED_CANCEL_HAS_START', c, 'Unsubmitted no-copy cancellation cannot contain a GPU start/duration')
        # The exact cancelled D2H never becomes backend-readable data. H2D may
        # have a pre-existing or still-finishing backend producer; it is not D2H.
        for e in ordered:
            kind = e.get('event_type'); et = stamp(e)
            if identity(e) == cid and e.get('migration_cycle_id') == cycle and et >= start_t:
                if source == 'gpu' and kind in {'shm_ready_publish','shm_ready_acquire'}:
                    error('CANCELLED_D2H_BECAME_READY', e, 'Cancelled D2H is not a data producer')
                if source == 'gpu' and kind == 'migration_start' and e.get('source') == 'shm':
                    error('CANCELLED_D2H_BACKEND_READ', e, 'No backend/GPU consumer may read cancelled D2H bytes')
                if kind == 'migration_end' and e.get('success') is True:
                    # H2D input fill may legitimately finish after owner exit.
                    if source == 'gpu' or e.get('destination') == 'gpu':
                        error('DEAD_CANCEL_BECAME_COPY_SUCCESS', e, 'No successful copy for cancelled GPU operation')
            if et >= cutoff:
                if e.get('pid') == cid[0] and kind == 'migration_start' and 'gpu' in (e.get('source'),e.get('destination')):
                    error('GPU_SUBMISSION_AFTER_DEATH', e, 'Dead owner cannot receive a new GPU RPC')
                if kind == 'hybrid_active_set' and (e.get('enabled_pid') == cid[0] or cid[0] in e.get('active_pids', [])):
                    error('DEAD_OWNER_ENABLED', e, 'Dead owner cannot receive execution permission')
                if kind == 'hybrid_admission' and (e.get('pid') == cid[0] or cid[0] in e.get('candidate_pids', [])):
                    error('DEAD_OWNER_ADMITTED', e, 'Dead owner cannot be readmitted')
        tokens = [e for e in ordered if e.get('event_type') == 'gpu_space_token' and identity(e) == cid
                  and e.get('migration_cycle_id') == cycle]
        if source == 'gpu':
            if len(tokens) != 1:
                error('NO_UNIQUE_EXIT_SPACE_TOKEN', c, str(len(tokens)))
            elif (tokens[0].get('reason') != 'ProcessExited' or tokens[0].get('copy_success') is not False
                  or tokens[0].get('released_bytes') != size or stamp(tokens[0]) < end_t):
                error('EXIT_CAPACITY_TOKEN_FALSE_COPY', tokens[0], 'Reclaimed capacity is not copied/readable data')
        drains = [e for e in ordered if e.get('event_type') == 'migration_workers_drained' and e.get('migration_cycle_id') == cycle]
        if len(drains) != 1 or drains[0].get('active_workers') != 0 or stamp(drains[0]) < max([end_t]+[stamp(e) for e in tokens]):
            error('NO_ORDERED_WORKER_DRAIN', c, 'One complete cycle drain must follow cancellation/token')
        else:
            for e in ordered:
                if e.get('event_type') == 'hybrid_active_set' and e.get('reason') == 'enable' and cutoff <= stamp(e) < stamp(drains[0]):
                    error('ENABLE_BEFORE_CANCELLED_CYCLE_DRAIN', e, 'All workers must settle before any next Enable')
        if task_records_by_pid:
            task_records=task_records_by_pid.get(cid[0], [])
            if isinstance(task_records,str):
                parsed=[]
                for line in task_records.splitlines():
                    if 'NIXIE_EVENT ' in line:line=line.split('NIXIE_EVENT ',1)[1]
                    elif not line.lstrip().startswith('{'):continue
                    try:record=json.loads(line)
                    except ValueError:continue  # Strict application adapter rejects malformed records.
                    if isinstance(record,dict):parsed.append(record)
                task_records=parsed
            for e in task_records:
                if not isinstance(e,dict):continue
                if stamp(e) >= cutoff and e.get('event_type') in {'cublas_enter','cublas_exit','allocation_map','launch_resume','quiesce_begin','quiesce_end',
                        'migration_cuda_failure','quiesce_cuda_stage','cuda_driver_shutdown_quarantined'}:
                    error('SIDECAR_ACTIVITY_AFTER_OS_DEATH', e, 'Task evidence contradicts terminal owner death')
        if len(errors) == before:
            accepted.append(dict(identity=cid, migration_cycle_id=cycle, direction=source+'->'+destination,
                cancel_index=c['_index'], endpoint_index=end['_index'], rpc_submitted=c['rpc_submitted'],
                os_death_observed_ns=dead, cancelled_ns=t, copied_bytes=0, data_ready=False))
            counts['submitted' if c['rpc_submitted'] else 'unsubmitted'] += 1
    for f in failures:
        if f['_index'] not in used_failures:
            error('FAILURE_NOT_VALIDATED_AS_OS_DEAD', f, 'Live failure or unmatched failure remains fail-closed')
    # A ProcessExited token without its exact death-cancel proof is not accepted.
    for e in ordered:
        if e.get('event_type') == 'gpu_space_token' and e.get('reason') == 'ProcessExited':
            if not any(identity(c) == identity(e) and c.get('migration_cycle_id') == e.get('migration_cycle_id')
                       and c.get('source') == 'gpu' and stamp(c) <= stamp(e) for c in cancellations):
                error('ORPHAN_EXIT_SPACE_TOKEN', e, 'No exact OS-death cancellation for reclaimed capacity')
    status = 'FAIL' if errors else ('PASS_OS_DEAD_NO_COPY' if cancellations else 'NOT_APPLICABLE_NO_TERMINAL_CANCELLATION')
    return dict(status=status, errors=errors, accepted_cancellations=accepted,
        accepted_unsubmitted_endpoint_indices=[a['endpoint_index'] for a in accepted if not a['rpc_submitted']],
        counts=dict(counts), successful_copy_bytes=0, scope='OS-death/no-copy evidence only. No numerical, physical-page lifetime, CUDA synchronization-success or migration-coverage claim.')


def validate_protocol_with_terminal_cancellation(*, exit_codes_by_pid=None, **kwargs):
    """Preserve strict protocol report, exempt only independently proved no-RPC endpoints.

The regular protocol adapter still validates original completion provenance and
all successful byte coverage. Submitted cancellation events are never removed.
"""
    from validate_hybrid import validate_real_app_protocol
    strict = validate_real_app_protocol(**kwargs)
    events = kwargs['daemon_events']
    terminal = audit(events, kwargs.get('task_records_by_pid'))
    acceptable = terminal['status'] in {'PASS_OS_DEAD_NO_COPY','NOT_APPLICABLE_NO_TERMINAL_CANCELLATION'}
    excluded = set(terminal['accepted_unsubmitted_endpoint_indices']) if acceptable else set()
    eligibility = []
    for item in terminal['accepted_cancellations']:
        pid = item['identity'][0]; complete = kwargs['completed_by_pid'].get(pid, {})
        if complete.get('success') is not True or not 0 <= stamp(complete) <= item['os_death_observed_ns']:
            eligibility.append('OS-dead cancellation lacks earlier original successful application completion for PID '+str(pid))
        if exit_codes_by_pid is not None and exit_codes_by_pid.get(pid) != 0:
            eligibility.append('OS-dead cancellation owner exit code is not zero for PID '+str(pid))
    if eligibility: excluded = set()
    adjusted = dict(kwargs, daemon_events=[e for i,e in enumerate(events) if i not in excluded])
    result = validate_real_app_protocol(**adjusted) if excluded else dict(strict)
    extra = eligibility + [e['code']+': '+e['detail'] for e in terminal['errors']]
    result = dict(result, errors=sorted(set(result['errors']+extra)), strict_report=strict,
                  terminal_migration_audit=terminal, excluded_unsubmitted_no_copy_endpoints=sorted(excluded))
    result['status'] = 'FAIL' if result['errors'] else 'PASS'
    result['terminal_rule'] = 'Only exact independently validated no-RPC OS-dead cancellation endpoints are excluded from start/end pairing. Strict original report preserved; no bytes or coverage added.'
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('trace',type=Path);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();events,bad=rows(a.trace);r=audit(events)
    if bad:r['status']='FAIL';r['malformed_json_lines']=bad
    r.update(input_file=str(a.trace),input_sha256=hashlib.sha256(a.trace.read_bytes()).hexdigest(),
             validator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    if a.output.exists():raise FileExistsError(a.output)
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(r,indent=2)+'\n')
    print(json.dumps(r));return int(r['status']=='FAIL')

if __name__=='__main__':raise SystemExit(main())
