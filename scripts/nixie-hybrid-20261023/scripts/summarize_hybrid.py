"""Read saved evidence only; no subprocesses, daemon or GPU operations."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics

from validate_hybrid import read_events


def percentile(values,p):
    if not values:return None
    ordered=sorted(values)
    return ordered[max(0,math.ceil(p*len(ordered))-1)]


def csv_file(path,rows):
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ['run_id'])
        w.writeheader();w.writerows(rows)


def summarize(root):
    root=Path(root);rows=[]
    for folder in sorted((root/'runs').glob('*')):
        if not all((folder/n).exists() for n in ('metadata.json','results.json')):continue
        meta=json.loads((folder/'metadata.json').read_text())
        result=json.loads((folder/'results.json').read_text())
        verification=json.loads((folder/'hybrid-validation.json').read_text()) if (folder/'hybrid-validation.json').exists() else {}
        traces=json.loads((folder/'device-overlap.json').read_text()) if (folder/'device-overlap.json').exists() else {}
        records=[e for task in meta['task_ids'] for e in read_events(folder/f'task{task}.log')]
        complete=[e for e in records if e.get('event_type')=='complete' and e.get('success')]
        latencies=[e['iteration_elapsed_ns'] for e in records if e.get('event_type')=='iteration_complete']
        waits=[e['duration_ns'] for e in records if e.get('event_type')=='launch_resume' and e.get('duration_ns') is not None]
        go=result.get('go_monotonic_ns')
        makespan=(max(e['monotonic_ns'] for e in complete)-go)/1e9 if go and len(complete)==len(meta['task_ids']) else None
        throughput=sum(e['iterations'] for e in complete)/makespan if makespan else None
        rates=[e['iterations']/((e['monotonic_ns']-go)/1e9) for e in complete] if makespan else []
        jain=sum(rates)**2/(len(rates)*sum(r*r for r in rates)) if rates else None
        migration=verification.get('migration_bytes_by_direction',{})
        policy='native' if meta['backend']=='native' else 'hybrid-fifo' if meta.get('hybrid_max_active')==2 else 'temporal-fifo' if meta.get('hybrid_max_active')==1 else 'default-disabled'
        rows.append(dict(run_id=folder.name,status=result['status'],evidence_validation=verification.get('status'),
            policy=policy,tasks=len(meta['task_ids']),budget_bytes=meta.get('global_residency_budget_bytes'),
            budget_enforced_by_nixie=meta['backend']=='nixie' and meta.get('global_residency_budget_bytes') is not None,
            cohort=meta.get('hybrid_design',{}).get('cohort'),
            daemon_sha256=meta.get('binary_sha256',{}).get('nixie'),
            sidecar_sha256=meta.get('binary_sha256',{}).get('libnixiesidecar.so'),
            repeat=meta.get('repeat'),instrumented_profile=meta.get('hybrid_design',{}).get('profiler',False),
            makespan_s=makespan,aggregate_iterations_s=throughput,
            host_iteration_p50_ms=percentile(latencies,.5)/1e6 if latencies else None,
            host_iteration_p95_ms=percentile(latencies,.95)/1e6 if latencies else None,
            host_iteration_max_ms=max(latencies)/1e6 if latencies else None,
            longest_cpu_launch_pause_ms=max(waits)/1e6 if waits else None,
            finite_job_completion_rate_jain=jain,cpu_two_pid_permission_ms=verification.get('two_active_cpu_permission_ns',0)/1e6,
            max_active_permissions=verification.get('max_active_permissions'),
            max_coherent_admitted_bytes=verification.get('max_coherent_admitted_bytes'),
            gpu_to_shm_bytes=migration.get('gpu->shm',0),shm_to_gpu_bytes=migration.get('shm->gpu',0),
            total_migration_bytes=sum(migration.values()),
            device_overlap_status=traces.get('status','UNMEASURED'),
            device_cross_pid_overlap_ns=traces.get('cross_pid_kernel_overlap_ns')))
    out=root/'analysis';out.mkdir(parents=True,exist_ok=True)
    csv_file(out/'all-runs.csv',rows)
    comparison=[r for r in rows if 'comparison-' in r['run_id'] and r['status']=='PASS' and r['evidence_validation']=='PASS' and not r['instrumented_profile']]
    comparison_identities={(r['cohort'],r['daemon_sha256'],r['sidecar_sha256']) for r in comparison}
    assert len(comparison_identities)<=1,'Comparison unexpectedly mixes source/binary cohorts'
    grouped={}
    for row in comparison:grouped.setdefault(row['policy'],[]).append(row)
    summaries=[]
    for policy,runs in sorted(grouped.items()):
        row=dict(policy=policy,n=len(runs))
        for key in ['makespan_s','aggregate_iterations_s','host_iteration_p95_ms','host_iteration_max_ms',
                    'longest_cpu_launch_pause_ms','finite_job_completion_rate_jain','total_migration_bytes']:
            values=[r[key] for r in runs if r[key] is not None]
            row[key+'_median']=statistics.median(values) if values else None
            row[key+'_min']=min(values) if values else None
            row[key+'_max']=max(values) if values else None
        summaries.append(row)
    csv_file(out/'comparison-summary.csv',summaries)
    report=dict(data_status='MEASURED',runs=len(rows),passed=sum(r['status']=='PASS' for r in rows),
        failed=sum(r['status']!='PASS' for r in rows),comparison_runs=len(comparison),comparison_summary=summaries,
        limitations=['CPU permissions and launch pause durations are not device kernel concurrency measurements.',
            'Host iteration latency includes scheduler waiting and synchronization; it is not isolated kernel service time.',
            'Finite-job completion-rate Jain is not steady-state SM-share fairness.',
            'Final min/max/checksum verification is included in makespan; startup and profiler export are excluded.',
            'Profiled cohort is separate from uninstrumented performance comparisons.',
            'Active budget covers large managed VMM handles and excludes CUDA context and small native allocations.',
            'Native is an uncapped reference; the matching managed-residency budget applies only to temporal and hybrid policies.',
            'No original/default Nixie natural-pressure or unrelated CUDA API coverage claim.'])
    (out/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path)
    a=p.parse_args();print(json.dumps(summarize(a.root)))
