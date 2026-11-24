"""Optional, narrowly proven post-completion OS-death exception.

The strict validator stays unchanged. Failed synchronization is never converted
to successful synchronization or migration authority. A separate report may
classify an exact failed teardown attempt as terminated by observed OS death.
"""
import argparse
import collections
import hashlib
import json
from pathlib import Path

from validate_cublas_trace import validate as strict_validate,read_records

SYNC_ERROR='Quiescence did not acknowledge zero leases and successful raw context sync'


def positive(value):return type(value) is int and value>0


def assess_exit_exceptions(records,daemon_events,exit_codes_by_pid):
    """Pure proof; zero leases + completed work + exit0 + exact later OS-dead ACK."""
    errors=[];exceptions=[];approved_errors=[]
    failed=[e for e in records if e.get('event_type')=='quiesce_end' and e.get('sync_success') is False]
    failure_count=collections.Counter(e.get('pid') for e in failed)
    for end in failed:
        pid=end.get('pid');sequence=end.get('sequence');finish=end.get('monotonic_ns')
        context=f'PID {pid} sequence {sequence}'
        local=[]
        if not all(positive(v) for v in (pid,sequence,finish)):
            errors.append(context+': malformed failed synchronization identity');continue
        if failure_count[pid]!=1:local.append('multiple failed synchronization attempts are outside this narrow exception')
        if type(exit_codes_by_pid.get(pid)) is not int or exit_codes_by_pid[pid]!=0:
            local.append('actual zero exit code for this PID is absent')
        completed=[e for e in records if e.get('pid')==pid and e.get('event_type',e.get('event'))=='complete']
        if (len(completed)!=1 or completed[0].get('success') is not True
                or not positive(completed[0].get('monotonic_ns'))):
            local.append('one actual successful completion event is required');completion=None
        else:completion=completed[0]['monotonic_ns']
        begins=[e for e in records if e.get('pid')==pid and e.get('event_type')=='quiesce_begin' and e.get('sequence')==sequence]
        if (len(begins)!=1 or not positive(begins[0].get('monotonic_ns'))
                or begins[0].get('in_flight')!=0 or type(begins[0].get('in_flight')) is not int
                or end.get('in_flight')!=0 or type(end.get('in_flight')) is not int):
            local.append('failed attempt lacks one matching zero-lease begin/end pair');begin=None
        else:begin=begins[0]['monotonic_ns']
        if completion is not None and begin is not None and not(completion<begin<=finish):
            local.append('failed quiescence did not begin strictly after successful work completion')
        for e in records:
            if e.get('pid')!=pid:continue
            stamp=e.get('monotonic_ns');kind=e.get('event_type')
            if not positive(stamp):continue
            if kind in ('cublas_enter','cublas_exit') and completion is not None and stamp>=completion:
                local.append('cuBLAS submission/return was observed after declared work completion')
            if kind in ('quiesce_begin','quiesce_end') and stamp>finish:
                local.append('later quiescence attempt prevents treating this failure as terminal')
            if kind=='launch_resume' and stamp>=finish:
                local.append('submission gate resumed after synchronization failure')
        starts=[e for e in daemon_events if e.get('event_type')=='hybrid_stop_start'
                and pid in e.get('target_pids',[]) and positive(e.get('monotonic_ns'))
                and begin is not None and e['monotonic_ns']<=begin]
        stop=max(starts,key=lambda e:e['monotonic_ns']) if starts else None
        if stop is None:local.append('failed attempt lacks a preceding matching daemon Stop token')
        ack_candidates=[]
        for e in daemon_events:
            stamp=e.get('monotonic_ns');kind=e.get('event_type')
            if not positive(stamp) or stamp<finish:continue
            if (kind=='hybrid_active_set' and (pid in e.get('active_pids',[])
                    or e.get('enabled_pid')==pid)):
                local.append('daemon permission for this PID appeared after failed synchronization')
            if kind=='hybrid_admission' and (e.get('pid')==pid or pid in e.get('candidate_pids',[])):
                local.append('daemon admission for this PID appeared after failed synchronization')
            if kind=='residency_admitted' and e.get('pid')==pid:
                local.append('residency admission for this PID appeared after failed synchronization')
            if kind=='hybrid_evict_quiesced' and pid in e.get('target_pids',[]):
                local.append('eviction authorization for this PID appeared after failed synchronization')
            if kind in ('migration_start','migration_end','migration_cancelled') and e.get('pid')==pid:
                local.append('migration event for this PID appeared after failed synchronization')
            if kind=='hybrid_active_set' and e.get('reason')=='all_live_stopped' and pid in e.get('acknowledged_pids',[]):
                if pid not in e.get('os_confirmed_dead_pids',[]):
                    local.append('failed synchronization was followed by a non-OS-death acknowledgement')
                elif (stop is not None and e.get('active_pids')==[] and e.get('all_quiesced') is True
                      and pid in e.get('target_pids',[])
                      and set(e.get('target_pids',[]))==set(stop.get('target_pids',[]))
                      and set(e.get('target_pids',[])).issubset(set(e.get('acknowledged_pids',[])))
                      and type(e.get('epoch')) is int and type(stop.get('epoch')) is int
                      and e['epoch']>stop['epoch'] and stamp>finish):
                    ack_candidates.append(e)
        if len(ack_candidates)!=1:
            local.append('exactly one later matching actual OS-death acknowledgement is required')
        if local:
            errors.extend(context+': '+message for message in sorted(set(local)))
            continue
        ack=ack_candidates[0]
        origin=end.get('_origin')
        if not isinstance(origin,str):
            errors.append(context+': original log location is required for exact error selection');continue
        approved_errors.append(origin+': '+SYNC_ERROR)
        exceptions.append(dict(pid=pid,sequence=sequence,completion_ns=completion,exit_code=0,
            failed_begin_ns=begin,failed_end_ns=finish,in_flight=0,sync_success=False,
            stop_start_ns=stop['monotonic_ns'],stop_epoch=stop['epoch'],
            os_death_ack_ns=ack['monotonic_ns'],os_death_ack_epoch=ack['epoch'],
            original_log_location=origin,
            disposition='Terminal failed attempt after successful application completion; later explicit OS death replaces synchronization for process removal only. No subsequent permission, admission or migration for this PID.'))
    return dict(status='PASS' if not errors else 'FAIL',errors=sorted(set(errors)),
                exceptions=exceptions,approved_strict_errors=approved_errors)


def validate_with_completion_exceptions(folder,exit_codes_by_pid=None,log_names=None,
                                       require_quiescence=True):
    """Create a NEW in-memory report; never modifies strict logs/results.

    Controller may pass observed integer PID->exitcode before writing results.
    Standalone forensic use may read recorded results.json exit codes instead.
    A separate independently checked whole-group protocol PASS remains required.
    """
    folder=Path(folder)
    selected=log_names or [name for name in ('llm.log','train.log','pressure.log') if (folder/name).exists()]
    strict=strict_validate(folder,log_names=selected,require_quiescence=require_quiescence)
    parse_errors=[]
    records,receipts=read_records([folder/name for name in selected],parse_errors)
    daemon=folder/'daemon.trace.log'
    if daemon.exists():
        events,daemon_receipts=read_records([daemon],parse_errors);receipts+=daemon_receipts
    else:events=[];parse_errors.append('Missing raw daemon.trace.log')
    exit_receipt=None
    if exit_codes_by_pid is None:
        path=folder/'results.json';raw=path.read_bytes();results=json.loads(raw)
        exit_codes_by_pid={}
        for kind,code in results.get('exit_codes',{}).items():
            item=results.get(kind)
            if isinstance(item,dict) and positive(item.get('pid')):exit_codes_by_pid[item['pid']]=code
        exit_receipt=dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    proof=assess_exit_exceptions(records,events,exit_codes_by_pid)
    approved=set(proof['approved_strict_errors'])
    original=set(strict['errors'])
    # Only exact located strict errors actually observed in this invocation can
    # be retired; unrelated failures always survive unchanged.
    remaining=sorted((original-approved)|set(parse_errors)|set(proof['errors']))
    if not approved.issubset(original):remaining.append('Exception selection did not match the unchanged strict validator errors')
    report=dict(strict,status='PASS' if not remaining else 'FAIL',errors=remaining,
        schema='cublas-post-completion-exit-exception-v1',strict_report=strict,
        completion_exit_proof=proof,exit_codes_by_pid={str(pid):code for pid,code in sorted(exit_codes_by_pid.items())},
        exit_code_receipt=exit_receipt,additional_input_receipts=receipts,
        classification=('PASS_WITH_PROVEN_POST_COMPLETION_OS_DEATH' if not remaining and proof['exceptions']
                        else 'STRICT_PASS' if not remaining else 'FAIL'),
        scope='Observed cuBLAS host-call evidence with an optional narrowly proven terminal exit exception. The failed sync remains false and cannot authorize DMA. Independent whole-group protocol and numerical/state validation are still required.')
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path);p.add_argument('--output',type=Path)
    a=p.parse_args();report=validate_with_completion_exceptions(a.run_dir)
    if a.output:
        with a.output.open('x') as f:json.dump(report,f,indent=2);f.write('\n')
    print(json.dumps(dict(status=report['status'],classification=report['classification'],errors=report['errors'],
        strict_status=report['strict_report']['status'],exceptions=report['completion_exit_proof']['exceptions'],
        report=str(a.output) if a.output else None),indent=2))
    return 0 if report['status']=='PASS' else 1


if __name__=='__main__':raise SystemExit(main())
