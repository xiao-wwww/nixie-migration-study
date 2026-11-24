"""Evaluate measured Research B cases independently of launcher success."""
import collections
import csv
import json
import math
from pathlib import Path
import statistics

ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
OUT=ROOT/'research-b';OUT.mkdir(exist_ok=True)

def percentile(values,p):
    return sorted(values)[max(0,math.ceil(p*len(values))-1)] if values else None

def write(name,rows):
    fields=list(dict.fromkeys(k for row in rows for k in row)) or ['run_id']
    with (OUT/name).open('w',newline='') as file:
        w=csv.DictWriter(file,fieldnames=fields);w.writeheader();w.writerows(rows)

raw=[];decisions=[];waits=[]
for folder in sorted((ROOT/'runs').iterdir()):
    if not (folder/'results.json').exists():continue
    meta=json.loads((folder/'metadata.json').read_text())
    if not meta.get('research_b'):continue
    result=json.loads((folder/'results.json').read_text())
    if not all(r and r.get('success') for r in result['task_results']):continue
    go=result['go_monotonic_ns'];done={r['pid']:r['monotonic_ns'] for r in result['task_results']}
    end=max(done.values());duration=(end-go)/1e9
    events=[]
    for line in (folder/'daemon.trace.log').read_text().splitlines():
        if 'NIXIE_EVENT ' in line:events.append(json.loads(line.split('NIXIE_EVENT ',1)[1]))
    errors=list(result.get('errors',[]));operations=[];rates=[];all_waits=[];task_max=[]
    for task in meta['task_ids']:
        task_records=[];text=(folder/f'task{task}.log').read_text()
        if 'panicked at ' in text or 'CUDA error from ' in text:errors.append('background CUDA error/panic')
        for line in text.splitlines():
            if line.startswith('{'):
                try:task_records.append(json.loads(line))
                except ValueError:pass
        operations += [r['iteration_elapsed_ns']/1e6 for r in task_records if r.get('event_type')=='iteration_complete']
        completion=next(r for r in result['task_results'] if r['task']==task)
        rates.append(completion['iterations']/((completion['monotonic_ns']-go)/1e9))
        current=[]
        for event in task_records:
            if event.get('event_type')=='launch_resume' and event['kind']=='Kernel':
                start=event['monotonic_ns']-event['duration_ns']
                if start<go or start>done[event['pid']]:continue
                elapsed=event['duration_ns']/1e6;all_waits.append(elapsed);current.append(elapsed)
                waits.append(dict(run_id=folder.name,policy=meta['research_policy'],task=task,
                    wait_ms=elapsed,monotonic_ns=event['monotonic_ns']))
        task_max.append(max(current,default=0))
    copied=[e for e in events if e.get('event_type')=='migration_end' and e.get('success') is True and go<=e['monotonic_ns']<=end]
    for event in events:
        kind=event.get('event_type')
        if kind=='migration_end' and event.get('success') is False:errors.append('failed copy')
        if kind=='residency_admitted' and event['bytes']+event.get('pending_bytes',0)>event['budget_bytes']:errors.append('budget violation')
        if kind=='migration_cancelled' and (event['pid'] not in done or event['monotonic_ns']<done[event['pid']]):errors.append('early cancellation')
        if kind!='research_policy_selection' or not event.get('pid') or not go<=event['monotonic_ns']<=end:continue
        if event['quantum_ms']!=250:errors.append('quantum mismatch')
        if event['policy']!=meta['research_policy']:errors.append('policy mismatch')
        selected=next(c for c in event['candidates'] if c['pid']==event['pid'])
        for candidate in event['candidates']:
            mib=candidate['off_gpu_bytes']/1024**2
            expected=0 if event['policy']=='fifo' else (.26944584185136894*mib if event['policy']=='bytes' else .10854823409131359*mib+.6789638267603565*candidate['off_gpu_physical_buffers'])
            if abs(expected-candidate['predicted_h2d_ms'])>1e-6:errors.append('prediction coefficient mismatch')
        decisions.append(dict(run_id=folder.name,policy=event['policy'],pid=event['pid'],
            monotonic_ns=event['monotonic_ns'],candidate_count=len(event['candidates']),
            selected_wait_ms=selected['wait_ms'],selected_predicted_h2d_ms=selected['predicted_h2d_ms'],
            aged_selection=event['aging_enabled'] and selected['overdue'],yield_exempt=event['yield_exempt']))
    own_decisions=[r for r in decisions if r['run_id']==folder.name]
    raw.append(dict(run_id=folder.name,cohort=meta.get('research_cohort','v1-incomplete'),policy=meta['research_policy'],repeat=meta['repeat'],
        many_small_task=meta['many_small_task'],status='PASS' if result['status']=='PASS' and not errors else 'FAIL',
        errors=';'.join(errors),makespan_seconds=duration,
        aggregate_iterations_per_second=sum(r['iterations'] for r in result['task_results'])/duration,
        operation_p95_ms=percentile(operations,.95),operation_max_ms=max(operations),
        kernel_block_p95_ms=percentile(all_waits,.95),kernel_block_max_ms=max(all_waits,default=0),
        per_task_max_kernel_block_ms=json.dumps(task_max),
        migration_bytes=sum(e['bytes'] for e in copied),
        migration_operations=len(copied),
        migration_bytes_per_logical_wss=sum(e['bytes'] for e in copied)/sum(r['logical_wss_bytes'] for r in result['task_results']),
        switching_events=sum(e.get('event_type')=='schedule_switch_end' and go<=e['monotonic_ns']<=end for e in events),
        multi_candidate_selections=sum(r['candidate_count']>1 and not r['yield_exempt'] for r in own_decisions),
        aged_selections=sum(r['aged_selection'] and not r['yield_exempt'] for r in own_decisions),
        finite_job_jain=sum(rates)**2/(len(rates)*sum(r*r for r in rates)),
        binary_sha256=meta['binary_sha256']['nixie'],workload_sha256=meta['workload_sha256']))
write('measured_raw.csv',raw);write('selection_raw.csv',decisions);write('kernel_wait_raw.csv',waits)
grouped=collections.defaultdict(list)
for row in raw:grouped[(row['cohort'],row['policy'])].append(row)
summary=[]
for (cohort,policy),rows in grouped.items():
    entry=dict(cohort=cohort,policy=policy,N_total=len(rows),N_pass=sum(r['status']=='PASS' for r in rows))
    good=[r for r in rows if r['status']=='PASS']
    for key in ('makespan_seconds','aggregate_iterations_per_second','operation_p95_ms','operation_max_ms',
                'kernel_block_max_ms','migration_bytes','migration_operations','migration_bytes_per_logical_wss',
                'switching_events','multi_candidate_selections','aged_selections','finite_job_jain'):
        values=[r[key] for r in good]
        for label,fn in [('median',statistics.median),('min',min),('max',max)]:entry[key+'_'+label]=fn(values) if values else None
    summary.append(entry)
write('measured_summary.csv',summary)
(OUT/'summary.json').write_text(json.dumps(dict(data_status='MEASURED_PILOT',cases=len(raw),groups=summary,
    limitations=['Six rotated repeats per final configuration characterize this local fixed-work experiment; no general performance conclusion.',
      'Operation latency is host-observed and includes scheduling; no isolated GPU-kernel duration.',
      'Finite-job Jain is based on observed per-job completion rates and is not steady-state SM fairness.',
      'The model predicts incoming H2D service only, not outgoing eviction or the complete switch.',
      'The 1500ms aging threshold is conditional on bounded RPC/CUDA response, not a hard real-time guarantee.',
      'Only original versus FIFO includes a quantum change; compare bytes/allocation/no-aging against FIFO to isolate cost ranking.']),indent=2))
print(json.dumps(dict(cases=len(raw),groups=summary),indent=2))
