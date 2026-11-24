"""Analyze captured evidence only, never launch GPU workloads."""
import csv,json,shutil
import launcher as h
from device_overlap import analyze
from summarize_hybrid import summarize
from validate_hybrid import read_events
profiles=[]
for folder in sorted((h.ROOT/'runs').iterdir()):
    meta=json.loads((folder/'metadata.json').read_text())
    if meta.get('hybrid_design',{}).get('profiler'):
        report=analyze(folder);profiles.append(dict(run_id=folder.name,**report))
        for name in ('device-overlap.json','device-kernels.csv','device-overlap-intervals.csv'):
            shutil.copy2(folder/name,h.MIRROR/'runs'/folder.name/name)
summary=summarize(h.ROOT)
final=[];nonzero=[];free=[];all_versions={}
for folder in sorted((h.ROOT/'runs').iterdir()):
    meta=json.loads((folder/'metadata.json').read_text());result=json.loads((folder/'results.json').read_text())
    cohort=meta.get('hybrid_design',{}).get('cohort','unknown')
    all_versions.setdefault(cohort,dict(passed=0,failed=0,runs=[]))
    all_versions[cohort]['passed' if result['status']=='PASS' else 'failed']+=1
    all_versions[cohort]['runs'].append(folder.name)
    if cohort!='hybrid-v3-atomic-evidence':continue
    v=json.loads((folder/'hybrid-validation.json').read_text())
    final.append(dict(run_id=folder.name,**v))
    for task in meta['task_ids']:
        records=read_events(folder/f'task{task}.log')
        starts={e['sequence']:e for e in records if e.get('event_type')=='quiesce_begin'}
        for e in records:
            if e.get('event_type')!='quiesce_end':continue
            b=starts.get(e['sequence'])
            if b and b.get('in_flight',0)>0:
                nonzero.append(dict(run_id=folder.name,pid=e['pid'],sequence=e['sequence'],in_flight_begin=b['in_flight'],in_flight_end=e['in_flight'],sync_success=e['sync_success'],duration_ns=e['monotonic_ns']-b['monotonic_ns']))
    p=folder/'status.csv'
    if p.exists():
        for row in csv.DictReader(p.open()):
            if row.get('gpu_free_bytes'):free.append(int(row['gpu_free_bytes']))
record=dict(cohorts=all_versions,final_runs=len(final),final_passed=sum(x['status']=='PASS' for x in final),
    positive_migration_operations=sum(x['positive_migration_operations'] for x in final),
    whole_group_stops=sum(x['quiescence_evidence']['whole_group_stops'] for x in final),
    sidecar_sync_acknowledgements=sum(x['quiescence_evidence']['sidecar_sync_acknowledgements'] for x in final),
    os_dead_acknowledgements=sum(x['quiescence_evidence']['os_dead_acknowledgements'] for x in final),
    nonzero_host_submission_drains=nonzero,minimum_sampled_gpu_free_bytes=min(free) if free else None,
    profiles=profiles)
h.save_json(h.ROOT/'analysis/final-evidence-audit.json',record)
h.mirror(h.ROOT/'analysis')
print(json.dumps(summary),flush=True)
print(json.dumps({k:v for k,v in record.items() if k not in ('profiles','cohorts','nonzero_host_submission_drains')}),flush=True)
