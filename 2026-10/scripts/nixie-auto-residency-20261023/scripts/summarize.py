"""Independent evidence checks and fixed-input baseline statistics."""
import collections
import csv
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys

BASE=Path(__file__).resolve().parent.parent
ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
REPORTS=ROOT/'reports';REPORTS.mkdir(parents=True,exist_ok=True)
def read(p):return json.loads(p.read_text())
def records(path):
    if not path.exists():return []
    result=[]
    for line in path.read_text().splitlines():
        if line.startswith('{'):
            try:result.append(json.loads(line))
            except ValueError:pass
    return result
def csv_out(name,rows,fields):
    with (REPORTS/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
def quantile(values,p):return sorted(values)[max(0,math.ceil(p*len(values))-1)] if values else None

validation=[];fixed=[];pressure=[]
for folder in sorted((ROOT/'runs').iterdir()):
    if not (folder/'results.json').exists():continue
    result=read(folder/'results.json');meta=read(folder/'metadata.json')
    end_by_pid={t['pid']:t['monotonic_ns'] for t in result.get('task_results',[]) if t and t.get('success')}
    events=[]
    for line in (folder/'daemon.trace.log').read_text().splitlines():
        if 'NIXIE_EVENT ' in line:events.append(json.loads(line.split('NIXIE_EVENT ',1)[1]))
    failed=[e for e in events if e.get('event_type')=='migration_end' and e.get('success') is False]
    cancelled=[e for e in events if e.get('event_type')=='migration_cancelled']
    unsafe_cancel=[e for e in cancelled if e.get('pid') not in end_by_pid or e['monotonic_ns']<end_by_pid[e['pid']]]
    admissions=[e for e in events if e.get('event_type')=='residency_admitted']
    invalid_admit=[e for e in admissions if e['bytes']+e.get('pending_bytes',0)>e['budget_bytes']]
    child_errors=[];all_workload=[]
    for task in meta['task_ids']:
        log=folder/f'task{task}.log';text=log.read_text();all_workload+=records(log)
        if 'panicked at ' in text or 'CUDA error from ' in text:child_errors.append(task)
    errors=[]
    for label,values in [('failed_copy',failed),('cancellation_before_complete',unsafe_cancel),
                         ('invalid_admission',invalid_admit),('background_cuda_error_or_panic',child_errors)]:
        if values:errors.append(label)
    assessed='PASS' if result['status']=='PASS' and not errors else 'FAIL'
    validation.append(dict(run_id=folder.name,reported_status=result['status'],assessed_status=assessed,
        errors=';'.join(errors+result.get('errors',[])),exit_codes=json.dumps(result['exit_codes']),
        successful_buffer_copies=sum(e.get('event_type')=='migration_end' and e.get('success') is True for e in events),
        cancelled_after_complete=len(cancelled)-len(unsafe_cancel),admission_checks=len(admissions),
        max_admitted_bytes=max((e['bytes']+e.get('pending_bytes',0) for e in admissions),default=None)))
    cap=meta.get('global_residency_budget_bytes')
    if cap:
        pressure.append(dict(run_id=folder.name,budget_bytes=cap,
           logical_wss_bytes=sum(t.get('logical_wss_bytes',0) for t in result.get('task_results',[]) if t),
           osr=sum(t.get('logical_wss_bytes',0) for t in result.get('task_results',[]) if t)/cap,
           gpu_to_shm_bytes=sum(e.get('bytes') or 0 for e in events if e.get('source')=='gpu' and e.get('destination')=='shm' and e.get('success') is True),
           shm_to_gpu_bytes=sum(e.get('bytes') or 0 for e in events if e.get('source')=='shm' and e.get('destination')=='gpu' and e.get('success') is True),
           status=assessed))
    if meta.get('fixed_inputs'):
        go=result['go_monotonic_ns'];completed=[t for t in result['task_results'] if t]
        makespan=(max(t['monotonic_ns'] for t in completed)-go)/1e9
        times=[];rates=[]
        for task in meta['task_ids']:
            iteration=[r['iteration_elapsed_ns']/1e6 for r in all_workload
                       if r.get('task')==task and r.get('event_type')=='iteration_complete']
            times+=iteration
            done=next(t for t in completed if t['task']==task)
            rates.append(done['iterations']/((done['monotonic_ns']-go)/1e9))
        name=meta['name'].rsplit('-r',1)[0]
        fixed.append(dict(run_id=folder.name,group=name,status=assessed,backend=meta['backend'],
             task_count=len(completed),iterations_each=meta['fixed_iterations_each'],
             makespan_seconds=makespan,aggregate_iterations_per_second=sum(t['iterations'] for t in completed)/makespan,
             host_operation_p50_ms=quantile(times,.5),host_operation_p95_ms=quantile(times,.95),
             host_operation_max_ms=max(times) if times else None,
             finite_job_jain=(sum(rates)**2)/(len(rates)*sum(r*r for r in rates)),
             workload_sha256=meta.get('workload_sha256'),binary_sha256=meta['binary_sha256']['nixie']))
csv_out('evidence_validation.csv',validation,list(validation[0]) if validation else ['run_id'])
csv_out('automatic_pressure.csv',pressure,list(pressure[0]) if pressure else ['run_id'])
csv_out('fixed_work_raw.csv',fixed,list(fixed[0]) if fixed else ['run_id'])
groups=collections.defaultdict(list)
for row in fixed:groups[row['group']].append(row)
summaries=[]
for group,rows in groups.items():
    successful=[r for r in rows if r['status']=='PASS']
    summary=dict(group=group,N_total=len(rows),N_pass=len(successful))
    for field in ('makespan_seconds','aggregate_iterations_per_second','host_operation_p50_ms','host_operation_p95_ms','host_operation_max_ms','finite_job_jain'):
        values=[r[field] for r in successful if r[field] is not None]
        for stat,fn in [('median',statistics.median),('min',min),('max',max)]:
            summary[field+'_'+stat]=fn(values) if values else None
    summaries.append(summary)
csv_out('fixed_work_summary.csv',summaries,list(summaries[0]) if summaries else ['group'])
subprocess.run([sys.executable,str(BASE/'scripts/analyze.py'),'--root',str(ROOT)],check=True,stdout=subprocess.DEVNULL)
summary=dict(runs=len(validation),pass_runs=sum(r['assessed_status']=='PASS' for r in validation),
             fail_runs=sum(r['assessed_status']!='PASS' for r in validation),fixed_cases=len(fixed),
             groups=summaries,limitations=['Status snapshots across processes are not atomic.',
                 'Finite-job Jain uses per-job observed completion rates, not steady-state SM shares.',
                 'Host operation latency includes scheduling and synchronize; no isolated device kernel timing.',
                 'Native single and dual have different total work; compare makespan within equal task-count groups.'])
(REPORTS/'current-summary.json').write_text(json.dumps(summary,indent=2))
print(json.dumps(summary,indent=2))
