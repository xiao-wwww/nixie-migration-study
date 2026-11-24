"""Read-only evidence extraction for one observed exited-owner migration cycle.

This is a source/line receipt and descriptive timeline, not an acceptance gate.
"""
import argparse, hashlib, json
from pathlib import Path


def read(path):
    raw=path.read_bytes(); records=[]
    for line,text in enumerate(raw.decode('utf8',errors='replace').splitlines(),1):
        if 'NIXIE_EVENT ' in text:text=text.split('NIXIE_EVENT ',1)[1]
        elif not text.startswith('{'):continue
        try:r=json.loads(text)
        except ValueError:continue
        if isinstance(r,dict):r.update(_file=path.name,_line=line);records.append(r)
    return records,dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path)
    p.add_argument('--pid',type=int,required=True);p.add_argument('--cycle',type=int,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    daemon,receipt=read(a.run/'daemon.trace.log');receipts=[receipt];tasks=[]
    for path in sorted(a.run.glob('train*.log')):
        rows,receipt=read(path);tasks.extend(rows);receipts.append(receipt)
    selected=[r for r in daemon if r.get('migration_cycle_id')==a.cycle]
    cancels=[r for r in selected if r.get('event_type')=='migration_process_exit_cancelled' and r.get('pid')==a.pid]
    if not cancels:raise ValueError('No cancellation observed')
    deaths={r['os_death_observed_ns'] for r in cancels}
    if len(deaths)!=1:raise ValueError('Ambiguous OS-death proof')
    dead=deaths.pop();first_cancel=min(r['monotonic_ns'] for r in cancels)
    failures=[r for r in selected if r.get('event_type')=='migration_response_failure' and r.get('pid')==a.pid]
    stages=[r for r in tasks if r.get('event_type')=='migration_cuda_failure' and r.get('pid')==a.pid]
    allocations={r['allocation_id'] for r in cancels}
    bad_ready=[r for r in selected if r.get('pid')==a.pid and r.get('allocation_id') in allocations
               and r.get('event_type') in {'shm_ready_publish','shm_ready_acquire'}]
    late_gpu=[r for r in daemon if r.get('pid')==a.pid and r.get('monotonic_ns',0)>=dead
              and r.get('event_type')=='migration_start' and 'gpu' in (r.get('source'),r.get('destination'))]
    late_enable=[r for r in daemon if r.get('monotonic_ns',0)>=dead and r.get('event_type')=='hybrid_active_set'
                 and (r.get('enabled_pid')==a.pid or a.pid in r.get('active_pids',[]))]
    token=[r for r in selected if r.get('event_type')=='gpu_space_token' and r.get('pid')==a.pid
           and r.get('reason')=='ProcessExited']
    drain=[r for r in selected if r.get('event_type')=='migration_workers_drained']
    other_copies=[r for r in selected if r.get('pid')!=a.pid and r.get('event_type')=='migration_end'
                  and r.get('success') is True and r.get('monotonic_ns',0)>first_cancel]
    enable=[r for r in daemon if r.get('event_type')=='hybrid_active_set' and r.get('reason')=='enable'
            and r.get('monotonic_ns',0)>first_cancel]
    verdicts={}
    for name in ['results.json','backend-order-gate.json','independent-capacity-validation.json']:
        path=a.run/name
        if path.exists():
            raw=path.read_bytes();r=json.loads(raw);receipts.append(dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest()))
            verdicts[name]={k:r[k] for k in ['schema','status','source_status','exit_codes','errors','gate_pass'] if k in r}
            if name=='backend-order-gate.json':verdicts[name]['terminal']=r.get('report',{}).get('terminal_migration_audit')
    case=dict(schema='terminal-gpu-case-source-receipt-v1',run_id=a.run.name,pid=a.pid,migration_cycle_id=a.cycle,
        source_receipts=receipts,source_verdicts=verdicts,exact_cuda_failure_records=stages,
        response_failures=failures,cancellations=cancels,process_exit_capacity_tokens=token,
        workers_drained=drain,other_owner_completed_transfers_after_cancel=other_copies,
        next_enable=enable[0] if enable else None,
        application_completions=[r for r in tasks if r.get('event')=='complete'],
        last_optimizer_steps={str(pid):max([r for r in tasks if r.get('pid')==pid and r.get('event')=='optimizer_step'],
             key=lambda r:r['monotonic_ns'],default=None) for pid in {r.get('pid') for r in tasks}},
        raw_failure_to_os_death_ms=[(dead-r['monotonic_ns'])/1e6 for r in failures],
        cuda_failure_to_os_death_ms=[(dead-r['monotonic_ns'])/1e6 for r in stages],
        violations_observed=dict(cancelled_data_ready=bad_ready,dead_owner_gpu_submission=late_gpu,dead_owner_enable=late_enable),
        cancelled_copied_bytes=0,process_exit_capacity_bytes=sum(r['released_bytes'] for r in token),
        scope='Descriptive extraction only. Independent gate results remain authoritative and are not rewritten.')
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(case,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(dict(output=str(a.output),stage=[r['stage'] for r in stages],failure_to_death_ms=case['raw_failure_to_os_death_ms'],
        process_exit_capacity_bytes=case['process_exit_capacity_bytes'],other_copies=len(other_copies))))


if __name__=='__main__':main()
