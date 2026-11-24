"""Validate CUDA driver shutdown cancellation from raw OS-death protocol evidence.

Never uses an application `complete` marker as a synchronization substitute.
Keeps the original strict report, and only classifies an exactly located failed
quiescence with code 4 and a separately logged OS-death cancellation.
"""
import json
from pathlib import Path
from validate_cublas_trace import read_records, validate as strict_validate


def validate_shutdown_cancellations(folder, *, log_names=None, exit_codes_by_pid=None,
                                    require_quiescence=True, allow_empty=False):
    folder = Path(folder)
    # The daemon writes each structured event to both its trace file and
    # stdout. Pick one authoritative stream; never deduplicate away genuine
    # duplicate events within a stream. Explicitly asking for both is an input
    # error, not extra evidence.
    excluded = {'git-diff.log'}
    if (folder / 'daemon.trace.log').exists():
        excluded.add('daemon.stdout.log')
    logs = log_names or [p.name for p in folder.glob('*.log') if p.name not in excluded]
    strict = strict_validate(folder, log_names=logs, require_quiescence=require_quiescence,
                             allow_empty=allow_empty)
    errors = []
    if {'daemon.trace.log', 'daemon.stdout.log'}.issubset(set(logs)):
        errors.append('Duplicate daemon event streams selected: use daemon.trace.log; archive daemon.stdout.log without parsing it twice')
    records, receipts = read_records([folder / name for name in logs], errors)
    if exit_codes_by_pid is None:
        exit_codes_by_pid = {}
        path = folder / 'results.json'
        if path.exists():
            result = json.loads(path.read_text())
            for task, code in result.get('exit_codes', {}).items():
                event = result.get(task)
                if isinstance(event, dict) and type(event.get('pid')) is int:
                    exit_codes_by_pid[event['pid']] = code
    failures = [e for e in records if e.get('event_type') == 'quiesce_end' and e.get('sync_success') is False]
    retired = []
    allowed_errors = set()
    for end in failures:
        start_error_count = len(errors)
        pid, seq, finish = end.get('pid'), end.get('sequence'), end.get('monotonic_ns')
        label = f'PID {pid} sequence {seq}'
        matching = lambda kind: [e for e in records if e.get('event_type') == kind
                                and e.get('pid') == pid and e.get('sequence') == seq]
        begins = matching('quiesce_begin')
        if len(begins) != 1 or type(finish) is not int:
            errors.append(label + ': missing unique begin/end evidence')
            continue
        begin = begins[0]
        start = begin.get('monotonic_ns')
        if type(start) is not int or not start <= finish or begin.get('in_flight') != 0 or end.get('in_flight') != 0:
            errors.append(label + ': failed attempt did not have ordered timestamps and zero leases')
            continue
        stages = matching('quiesce_cuda_stage')
        bad_stages = [e for e in stages if e.get('cuda_result') != 0]
        if (not bad_stages or any(e.get('cuda_result') != 4 or e.get('cuda_result_name') != 'CUDA_ERROR_DEINITIALIZED'
                                 for e in bad_stages)
                or any(type(e.get('monotonic_ns')) is not int or not start <= e['monotonic_ns'] <= finish
                       or type(e.get('tid')) is not int or e['tid'] <= 0 for e in stages)):
            errors.append(label + ': lacks exact driver-shutdown code 4 at an observed CUDA stage')
        elif bad_stages[0].get('stage') not in {'device_enumeration', 'primary_context_retain',
                                               'context_select', 'context_synchronize', 'primary_context_release'}:
            errors.append(label + ': unknown failed CUDA stage')
        if exit_codes_by_pid.get(pid) != 0 or type(exit_codes_by_pid.get(pid)) is not int:
            errors.append(label + ': real process exit code was not zero')
        waits = [e for e in records if e.get('event_type') == 'hybrid_schedule_wait_for_exit'
                 and e.get('pid') == pid and type(e.get('monotonic_ns')) is int and e['monotonic_ns'] >= finish]
        cancellations = [e for e in records if e.get('event_type') == 'hybrid_schedule_cancelled_os_dead'
                         and e.get('pid') == pid and type(e.get('monotonic_ns')) is int and e['monotonic_ns'] >= finish]
        if len(waits) != 1 or len(cancellations) != 1:
            errors.append(label + ': missing unique daemon wait and OS-death cancellation')
            continue
        wait, cancel = waits[0], cancellations[0]
        cancelled_at = cancel['monotonic_ns']
        if (not finish <= wait['monotonic_ns'] <= cancelled_at
                or cancel.get('wait_started_ns') != wait['monotonic_ns']
                or cancel.get('os_confirmed_dead') is not True
                or any(e.get('synchronized') is not False or e.get('migration_authorized') is not False
                       for e in (wait, cancel))
                or wait.get('original_error') != cancel.get('original_error')
                or 'CUDA_ERROR_DEINITIALIZED' not in str(wait.get('original_error'))
                or '(code 4)' not in str(wait.get('original_error'))):
            errors.append(label + ': cancellation is not linked to the failed request or falsely asserts synchronization')
        stops = [e for e in records if e.get('event_type') == 'hybrid_stop_start'
                 and pid in e.get('target_pids', []) and type(e.get('monotonic_ns')) is int
                 and e['monotonic_ns'] <= start]
        acknowledgements = [e for e in records if e.get('event_type') == 'hybrid_active_set'
                            and e.get('reason') == 'all_live_stopped'
                            and pid in e.get('os_confirmed_dead_pids', [])
                            and type(e.get('monotonic_ns')) is int and e['monotonic_ns'] >= cancelled_at]
        if not stops or len(acknowledgements) != 1:
            errors.append(label + ': no unique matching stop resolution after OS death')
        else:
            stop = max(stops, key=lambda e: e['monotonic_ns'])
            ack = acknowledgements[0]
            if (set(stop.get('target_pids', [])) != set(ack.get('target_pids', []))
                    or not set(ack.get('target_pids', [])).issubset(set(ack.get('acknowledged_pids', [])))
                    or type(ack.get('epoch')) is not int or type(stop.get('epoch')) is not int
                    or ack['epoch'] <= stop['epoch'] or ack.get('active_pids') != []
                    or not isinstance(ack.get('quiesced_pids'), list)
                    or set(ack['quiesced_pids']) != set(ack['acknowledged_pids']) - set(ack['os_confirmed_dead_pids'])):
                errors.append(label + ': stop resolution confuses OS-dead cancellation with DMA authorization')
        for event in records:
            stamp = event.get('monotonic_ns')
            if type(stamp) is not int or stamp <= finish:
                continue
            kind = event.get('event_type')
            if event.get('pid') == pid and kind in {'cublas_enter', 'cublas_exit', 'allocation_map',
                    'quiesce_begin', 'quiesce_end', 'launch_resume', 'migration_start', 'migration_end'}:
                errors.append(label + ': CUDA submission, retry, allocation, or DMA occurred after failed shutdown')
            if kind == 'hybrid_admission' and (event.get('pid') == pid or pid in event.get('candidate_pids', [])):
                errors.append(label + ': failed process was admitted again')
            if kind == 'hybrid_active_set' and (event.get('enabled_pid') == pid or pid in event.get('active_pids', [])):
                errors.append(label + ': failed process was enabled again')
            if kind == 'hybrid_evict_quiesced' and pid in event.get('target_pids', []):
                errors.append(label + ': dead process was included in DMA authority')
        if len(errors) == start_error_count:
            exact = end['_origin'] + ': Quiescence did not acknowledge zero leases and successful raw context sync'
            allowed_errors.add(exact)
            retired.append(dict(pid=pid, sequence=seq, failed_stage=bad_stages[0]['stage'], cuda_result=4,
                                failure_ns=finish, os_dead_ns=cancelled_at,
                                failure_origin=end['_origin'], synchronized=False, migration_authorized=False))
    errors.extend(error for error in strict['errors'] if error not in allowed_errors)
    return dict(strict, status='PASS' if not errors else 'FAIL',
                classification='OS_CONFIRMED_DRIVER_SHUTDOWN_CANCELLATION' if retired else 'STRICT_ONLY',
                errors=sorted(set(errors)), terminal_cancellations=retired,
                terminal_cancellation_count=len(retired), strict_report=strict, input_files=receipts,
                complete_marker_used=False,
                scope='Exact code-4 terminal cancellation only; failed CUDA sync remains failed. Numerical correctness, other protocol ordering, and DMA integrity must pass independent checks.')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('--log', action='append')
    parser.add_argument('--allow-empty', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = validate_shutdown_cancellations(args.run_dir, log_names=args.log, allow_empty=args.allow_empty)
    payload = json.dumps(report, indent=2) + '\n'
    if args.output:
        if args.output.exists():
            raise FileExistsError(args.output)
        args.output.write_text(payload)
    print(payload, end='')
    raise SystemExit(0 if report['status'] == 'PASS' else 1)
