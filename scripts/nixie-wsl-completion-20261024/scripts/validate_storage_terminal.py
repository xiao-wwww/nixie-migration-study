"""Strict storage evidence plus independently proved no-RPC death cancellations."""
from validate_app_storage import validate_storage_records
from validate_terminal_d2h import audit,stamp

def validate_storage_with_terminal_cancellation(task_records_by_pid,daemon_events,*,exit_codes_by_pid):
    strict=validate_storage_records(task_records_by_pid,daemon_events)
    terminal=audit(daemon_events,task_records_by_pid)
    errors=[]
    for item in terminal['accepted_cancellations']:
        pid=item['identity'][0]
        originals=[e for e in task_records_by_pid.get(pid,[]) if e.get('event_type',e.get('event'))=='complete']
        if (len(originals)!=1 or originals[0].get('success') is not True
                or not 0 <= stamp(originals[0]) <= item['os_death_observed_ns']):
            errors.append('Terminal storage cancellation lacks unique earlier successful original completion for PID '+str(pid))
        if type(exit_codes_by_pid.get(pid)) is not int or exit_codes_by_pid[pid]!=0:
            errors.append('Terminal storage cancellation owner exit code is not zero for PID '+str(pid))
    errors += [e['code']+': '+e['detail'] for e in terminal['errors']]
    excluded=set(terminal['accepted_unsubmitted_endpoint_indices']) if not errors else set()
    result=validate_storage_records(task_records_by_pid,[e for i,e in enumerate(daemon_events) if i not in excluded]) if excluded else dict(strict)
    result=dict(result,strict_report=strict,terminal_migration_audit=terminal,
        excluded_unsubmitted_no_copy_endpoints=sorted(excluded),errors=sorted(set(result['errors']+errors)),
        terminal_rule='Only independently proved no-RPC OS-dead no-copy endpoints are excluded from migration pairing. All successful transfers, incomplete coverage and original strict report are preserved.')
    if result['errors']:result['status']='FAIL'
    return result
