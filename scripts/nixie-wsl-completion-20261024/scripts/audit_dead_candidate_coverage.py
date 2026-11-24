"""Read-only CPU coverage audit; does not promote interrupted runs to PASS."""
import argparse,hashlib,json
from collections import Counter
from pathlib import Path
from validate_backend_order import rows

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    trace=a.folder/'daemon.trace.log';events,bad=rows(trace);source=json.loads((a.folder/'results.json').read_text());gate=json.loads((a.folder/'backend-order-gate.json').read_text())
    deaths={};cancellations=[e for e in events if e.get('event_type')=='migration_process_exit_cancelled']
    for e in cancellations:deaths[e['pid']]=min(deaths.get(e['pid'],e['os_death_observed_ns']),e['os_death_observed_ns'])
    guards=[e for e in events if e.get('event_type')=='hybrid_admission_cancelled_os_dead']
    for e in guards:deaths[e['pid']]=min(deaths.get(e['pid'],e['os_death_observed_ns']),e['os_death_observed_ns'])
    for e in events:
        if e.get('event_type')=='hybrid_active_set' and e.get('reason')=='confirmed_exit':
            pid=e['exited_pid'];deaths[pid]=min(deaths.get(pid,e['monotonic_ns']),e['monotonic_ns'])
    forbidden=[]
    for e in events:
        pid=e.get('enabled_pid',e.get('pid'))
        if pid not in deaths or e.get('monotonic_ns',0)<deaths[pid]:continue
        if (e.get('event_type')=='hybrid_admission'
            or (e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable')
            or (e.get('event_type')=='migration_start' and 'gpu' in (e.get('source'),e.get('destination')))):forbidden.append(e)
    result=dict(run_id=a.folder.name,source_status=source['status'],source_errors=source.get('errors'),exit_codes=source.get('exit_codes'),
        backend_gate_status=gate['status'],terminal_status=gate['report']['terminal_migration_audit']['status'],
        scheduler_cancel_guard_count=len(guards),scheduler_guard_events=guards,
        scheduler_new_guard_gpu_coverage='OBSERVED' if guards else 'NOT_TRIGGERED',
        migration_os_dead_cancellations_by_pid=dict(Counter(e['pid'] for e in cancellations)),
        first_os_death_observation_ns=deaths,forbidden_events_after_observed_death=forbidden,
        malformed_json_lines=bad,source_trace_sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),
        interpretation='A backend/terminal ordering PASS does not make the interrupted application run PASS. Zero new scheduler cancellation events means its branch remains CPU-tested only. Absence claims concern this trace after explicit OS-death observations, not unknown earlier actual death times.')
    with a.output.open('x') as f:json.dump(result,f,indent=2);f.write('\n')
    print(json.dumps({k:result[k] for k in ('run_id','source_status','backend_gate_status','scheduler_cancel_guard_count','scheduler_new_guard_gpu_coverage','migration_os_dead_cancellations_by_pid')}))

if __name__=='__main__':main()
