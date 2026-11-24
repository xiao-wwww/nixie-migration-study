"""CPU-only exact-cohort terminal counts and new scheduler guard coverage.

This audit preserves every source/validation/cohort result. It never turns
cancelled bytes into copy success, or a failed run into a successful experiment.
"""
import argparse,hashlib,json
from collections import Counter
from pathlib import Path
from validate_backend_order import rows

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read(path):return json.loads(Path(path).read_text())

def guard_audit(events):
    guards=[e for e in events if e.get('event_type')=='hybrid_admission_cancelled_os_dead'];errors=[];unknown=[];proofs=[]
    for g in guards:
        pid=g.get('pid');dead=g.get('os_death_observed_ns');stamp=g.get('monotonic_ns')
        valid=(type(pid) is int and pid>0 and type(dead) is int and type(stamp) is int and 0<=dead<=stamp
            and g.get('os_confirmed_dead') is True and g.get('enable_submitted') is False
            and g.get('migration_authorized') is False and g.get('copy_success') is False and g.get('data_ready') is False
            and g.get('reason') in {'before_admission','after_client_lookup','after_disable'}
            and isinstance(g.get('active_pids'),list) and pid not in g['active_pids'])
        if not valid:errors.append(dict(code='INVALID_GUARD_PROOF',event=g));continue
        switches=[e for e in events if e.get('event_type')=='schedule_switch_start' and e.get('pid')==pid and e.get('monotonic_ns',-1)<=stamp]
        switch=max(switches,key=lambda e:e['monotonic_ns']) if switches else None
        drains=[]
        if not switch:unknown.append(dict(code='GUARD_WITHOUT_SWITCH_BOUNDARY',event=g))
        else:
            starts=[e for e in events if e.get('event_type')=='migration_start' and switch['monotonic_ns']<=e.get('monotonic_ns',-1)<=stamp]
            cycles={e.get('migration_cycle_id') for e in starts}
            for cycle in cycles:
                found=[e for e in events if e.get('event_type')=='migration_workers_drained' and e.get('migration_cycle_id')==cycle and e.get('active_workers')==0 and switch['monotonic_ns']<=e.get('monotonic_ns',-1)<=stamp]
                if len(found)!=1:errors.append(dict(code='GUARD_BEFORE_UNIQUE_WORKER_DRAIN',cycle=cycle,event=g))
                else:drains.append(found[0])
        for e in events:
            if type(e.get('monotonic_ns')) is not int or e['monotonic_ns']<dead:continue
            kind=e.get('event_type')
            forbidden=(kind=='hybrid_admission' and (e.get('pid')==pid or pid in e.get('candidate_pids',[])))
            forbidden|=(kind=='hybrid_active_set' and (e.get('enabled_pid')==pid or pid in e.get('active_pids',[])))
            forbidden|=(kind=='migration_start' and e.get('pid')==pid and 'gpu' in (e.get('source'),e.get('destination')))
            if forbidden:errors.append(dict(code='ADMISSION_ENABLE_OR_GPU_START_AFTER_GUARD_DEATH',guard=g,event=e))
        proofs.append(dict(event=g,current_switch=switch,ordered_worker_drains=drains))
    return dict(status='FAIL' if errors else 'UNMEASURED' if unknown else 'OBSERVED_ORDERED_NO_ENABLE' if guards else 'NOT_TRIGGERED',
        count=len(guards),proofs=proofs,errors=errors,unmeasured=unknown,
        scope='Trace-schema/order coverage of scheduler cancellation, separately from D2H cancellation. Zero events means CPU-only guard coverage; no successful run or GPU computation is inferred.')

def run(summaries,output):
    runs=[];errors=[];seen=set();totals=Counter()
    for summary in summaries:
        completion=read(summary.parent/'completion.json') if (summary.parent/'completion.json').exists() else {'status':'UNKNOWN'}
        for entry in read(summary):
            folder=Path(entry['path']);key=str(folder.resolve())
            if key in seen:raise ValueError('Duplicate run '+key)
            seen.add(key);source=read(folder/'results.json');meta=read(folder/'metadata.json');name=entry.get('validation_filename')
            if not name or Path(name).name!=name:raise ValueError('Exact named validation filename required')
            report=read(folder/name);digest=sha(folder/name)
            if digest!=entry.get('validation_sha256'):errors.append(folder.name+': validation hash mismatch')
            if report.get('status')!=entry.get('validation_status'):errors.append(folder.name+': validation status mismatch')
            events,bad=rows(folder/'daemon.trace.log') if (folder/'daemon.trace.log').exists() else ([],[])
            guard=guard_audit(events)
            if bad or guard['errors'] or guard['unmeasured']:errors.append(folder.name+': malformed or unproved guard evidence')
            backend=read(folder/'backend-order-gate.json') if (folder/'backend-order-gate.json').exists() else None
            terminal=(backend or {}).get('report',{}).get('terminal_migration_audit') or report.get('protocol',{}).get('terminal_migration_audit')
            if meta.get('backend')=='nixie' and terminal is None:errors.append(folder.name+': missing Nixie terminal audit')
            terminal=terminal or {'status':'NOT_APPLICABLE_NATIVE','counts':{}}
            if terminal['status']=='FAIL':errors.append(folder.name+': terminal audit failure retained')
            explicit=[e for e in events if e.get('event_type')=='migration_process_exit_cancelled']
            counts=Counter('submitted' if e.get('rpc_submitted') is True else 'unsubmitted' if e.get('rpc_submitted') is False else 'invalid' for e in explicit)
            totals['runs']+=1;totals['scheduler_guards']+=guard['count'];totals['runs_with_scheduler_guard']+=bool(guard['count'])
            totals['migration_death_cancellations']+=len(explicit);totals['runs_with_migration_death_cancel']+=bool(explicit)
            row=dict(run_id=folder.name,cohort_status=completion.get('status'),source_status=source.get('status'),validation_status=report.get('status'),
                validation_filename=name,validation_sha256=digest,terminal_status=terminal['status'],terminal_report_counts=terminal.get('counts'),
                explicit_migration_cancel_counts=dict(counts),scheduler_guard=guard,
                trace_sha256=sha(folder/'daemon.trace.log') if (folder/'daemon.trace.log').exists() else None)
            runs.append(row)
    result=dict(status='AUDIT_ERRORS_RETAINED' if errors else 'PASS_RECEIPTS_AND_COVERAGE_AUDIT',runs=runs,errors=errors,totals=dict(totals),
        summaries=[dict(path=str(s),sha256=sha(s)) for s in summaries],
        scope='Independent count/order audit only. Individual FAIL/INCONCLUSIVE and phase failures remain unchanged. Migration cancellation and new scheduler guard coverage are separate.')
    with output.open('x') as f:json.dump(result,f,indent=2);f.write('\n')
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('summaries',nargs='+',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    r=run(a.summaries,a.output);print(json.dumps(dict(status=r['status'],totals=r['totals'],errors=r['errors'])));return int(bool(r['errors']))

if __name__=='__main__':raise SystemExit(main())
