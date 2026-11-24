"""Measured host timeline and mixed-workload summaries; no GPU first-kernel claims."""
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import statistics

ROOT = Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
REPORT = ROOT/'reports'
REPORT.mkdir(exist_ok=True)

def read(path): return json.loads(path.read_text())

def records(path, daemon=False):
    output=[]
    for line in path.read_text().splitlines():
        if daemon:
            if 'NIXIE_EVENT ' not in line: continue
            line=line.split('NIXIE_EVENT ',1)[1]
        if not line.startswith('{'): continue
        try: output.append(json.loads(line))
        except ValueError: pass
    return output

def save(name, rows):
    fields=list(dict.fromkeys(k for r in rows for k in r)) or ['run_id']
    with (REPORT/name).open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader(); writer.writerows(rows)

def percentile(values,p):
    return sorted(values)[max(0,math.ceil(p*len(values))-1)] if values else None

def stats(values):
    return dict(N=len(values),median=statistics.median(values) if values else None,
                p95=percentile(values,.95),max=max(values) if values else None)

mixed=[]; switches=[]; waits=[]; issues=[];trace_run_ids=set()
for folder in sorted((ROOT/'runs').iterdir()):
    if not (folder/'results.json').exists(): continue
    meta=read(folder/'metadata.json'); result=read(folder/'results.json')
    if meta['name'].startswith('switch-trace-cap224-r'):
        trace_run_ids.add(folder.name)
    task_logs={task:records(folder/f'task{task}.log') for task in meta['task_ids']}
    complete={t['pid']:t['monotonic_ns'] for t in result.get('task_results',[]) if t and t.get('success')}
    if meta.get('mixed_fixed_inputs'):
        requests=[r['request_latency_ns']/1e6 for r in task_logs[1] if r.get('event_type')=='request_complete']
        batch=next(t for t in result['task_results'] if t['task']==2)
        interactive=next(t for t in result['task_results'] if t['task']==1)
        go=result['go_monotonic_ns']
        batch_seconds=(batch['monotonic_ns']-go)/1e9
        mixed.append(dict(run_id=folder.name,group=meta['name'].rsplit('-r',1)[0],
            status=result['status'],request_count=len(requests),
            request_p50_ms=percentile(requests,.5),request_p95_ms=percentile(requests,.95),
            request_max_ms=max(requests),interactive_completion_seconds=(interactive['monotonic_ns']-go)/1e9,
            batch_completion_seconds=batch_seconds,batch_iterations=batch['iterations'],
            batch_iterations_per_second=batch['iterations']/batch_seconds,
            makespan_seconds=(max(complete.values())-go)/1e9,
            priorities=json.dumps(result.get('fixed_priorities')),workload_sha256=meta['workload_sha256'],
            binary_sha256=meta['binary_sha256']['nixie']))
    events=records(folder/'daemon.trace.log',True)
    timeline=[e for e in events if e.get('event_type','').startswith('schedule_') or e.get('event_type') in ('migration_task_start','migration_task_end')]
    if not any(e.get('event_type')=='schedule_switch_start' for e in timeline): continue
    timeline.sort(key=lambda e:e['monotonic_ns'])
    windows=[]; active=None
    for event in timeline:
        kind=event['event_type']
        if kind=='schedule_switch_start':
            if active is not None:
                issues.append(dict(run_id=folder.name,issue='unclosed_switch',monotonic_ns=active['start']['monotonic_ns']))
            active={'start':event,'events':[]}
        elif active is not None:
            active['events'].append(event)
            if kind=='schedule_switch_end':
                if event['pid']!=active['start']['pid']: raise RuntimeError('Switch PID mismatch')
                active['end']=event;windows.append(active);active=None
    if active: issues.append(dict(run_id=folder.name,issue='unclosed_switch_at_log_end',monotonic_ns=active['start']['monotonic_ns']))
    for i,window in enumerate(windows):
        start=window['start']; end=window['end']; pid=start['pid']
        lower=start['monotonic_ns'];upper=end['monotonic_ns']
        if upper-lower != end['duration_ns']: raise RuntimeError('Clock/duration mismatch')
        inside=[e for e in events if lower<=e['monotonic_ns']<=upper]
        copies=[e for e in inside if e.get('event_type')=='migration_end' and e.get('success') is True]
        migration=sum(e['duration_ns'] for e in window['events'] if e['event_type']=='migration_task_end')/1e6
        phase='initialization' if lower<result['go_monotonic_ns'] else ('after_complete' if lower>max(complete.values()) else 'workload')
        row=dict(run_id=folder.name,switch_index=i,pid=pid,phase=phase,
            start_monotonic_ns=lower,end_monotonic_ns=upper,
            switch_cpu_ms=(upper-lower)/1e6,
            disable_rpc_ms=sum(e['duration_ns'] for e in window['events'] if e['event_type']=='schedule_disable_end')/1e6,
            migration_task_ms=migration,
            enable_rpc_ms=sum(e['duration_ns'] for e in window['events'] if e['event_type']=='schedule_enable_end')/1e6,
            copied_buffers=len(copies),
            gpu_to_shm_bytes=sum(e['bytes'] for e in copies if e.get('source')=='gpu'),
            shm_to_gpu_bytes=sum(e['bytes'] for e in copies if e.get('destination')=='gpu'),
            device_first_kernel_ms=None,
            phases_may_overlap=True)
        switches.append(row);window['row']=row
    for task,logs in task_logs.items():
        for event in logs:
            if event.get('event_type')!='launch_resume': continue
            upper=event['monotonic_ns'];lower=upper-event['duration_ns'];pid=event['pid']
            candidates=[w for w in windows if w['start']['pid']==pid and w['start']['monotonic_ns']<=upper<=w['end']['monotonic_ns']]
            if len(candidates)>1: raise RuntimeError('Nonunique handoff window')
            window=candidates[0] if candidates else None
            switch_start=window['start']['monotonic_ns'] if window else None
            phase='initialization' if lower<result['go_monotonic_ns'] else ('after_complete' if lower>complete[pid] else 'workload')
            waits.append(dict(run_id=folder.name,task=task,pid=pid,kind=event['kind'],phase=phase,
                blocked_monotonic_ns=lower,resume_monotonic_ns=upper,blocked_ms=event['duration_ns']/1e6,
                matched_switch_index=window['row']['switch_index'] if window else None,
                wait_before_switch_start_ms=max(0,switch_start-lower)/1e6 if window else None,
                switch_start_to_cpu_resume_ms=(upper-max(switch_start,lower))/1e6 if window else None,
                device_first_kernel_ms=None))

save('mixed_work_raw.csv',mixed)
grouped=defaultdict(list)
for row in mixed: grouped[row['group']].append(row)
mixed_summary=[]
for group,rows in grouped.items():
    summary=dict(group=group,N_total=len(rows),N_pass=sum(r['status']=='PASS' for r in rows))
    for field in ('request_p50_ms','request_p95_ms','request_max_ms','interactive_completion_seconds','batch_completion_seconds','batch_iterations_per_second','makespan_seconds'):
        values=[r[field] for r in rows if r['status']=='PASS']
        for label,fn in [('median',statistics.median),('min',min),('max',max)]:summary[field+'_'+label]=fn(values)
    mixed_summary.append(summary)
save('mixed_work_summary.csv',mixed_summary)
save('switch_cpu_raw.csv',switches);save('launch_wait_raw.csv',waits);save('switch_parse_issues.csv',issues)
primary_switches=[r for r in switches if r['run_id'] in trace_run_ids]
primary_waits=[r for r in waits if r['run_id'] in trace_run_ids]
summary=dict(measurement='CPU CLOCK_MONOTONIC, not device kernel timeline',
    analysis_cohort='three dedicated switch-trace-cap224 dual-task runs',cohort_run_ids=sorted(trace_run_ids),
    switch_count=len(primary_switches),all_instrumented_switch_count=len(switches),
    parse_issues=[r for r in issues if r['run_id'] in trace_run_ids],
    migration_workload_switches={field:stats([r[field] for r in primary_switches if r['phase']=='workload' and r['copied_buffers']])
        for field in ('switch_cpu_ms','disable_rpc_ms','migration_task_ms','enable_rpc_ms')},
    workload_launch_wait_by_kind={kind:{field:stats([r[field] for r in primary_waits if r['phase']=='workload' and r['kind']==kind and r[field] is not None])
        for field in ('blocked_ms','wait_before_switch_start_ms','switch_start_to_cpu_resume_ms')}
        for kind in sorted({r['kind'] for r in primary_waits})},
    matched_launch_waits=sum(r['matched_switch_index'] is not None for r in primary_waits),total_launch_waits=len(primary_waits),
    limitations=['Switch start follows queue selection, not initial request arrival.',
                'Disable RPC and migration preparation may overlap; do not add phase durations.',
                'Migration task time includes execution and synchronization, not isolated DMA.',
                'Launch resume is a host permission wakeup, not the first device kernel.',
                'Mixed request p95 uses only 20 requests per run; 3 repeats are pilot data.'])
(REPORT/'switch_cpu_summary.json').write_text(json.dumps(summary,indent=2))
print(json.dumps(dict(mixed=mixed_summary,switch=summary),indent=2))
