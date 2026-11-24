"""Allocation-aware migration cost predictor; predictions are separate from measurements."""
import collections
import csv
import json
import math
from pathlib import Path
import statistics
import sys

BASE=Path(__file__).resolve().parent.parent
ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
OLD=Path('/home/biubiu/nixie-experiments/research-20261023')
OUT=ROOT/'research-a';OUT.mkdir(parents=True,exist_ok=True)

def fit(rows,aware):
    xx=sum(r['mib']**2 for r in rows)
    xy=sum(r['mib']*r['actual_ms'] for r in rows)
    candidates=[(max(0,xy/xx) if xx else 0,0)]
    if aware:
        zz=sum(r['count']**2 for r in rows)
        xz=sum(r['mib']*r['count'] for r in rows)
        zy=sum(r['count']*r['actual_ms'] for r in rows)
        candidates.append((0,max(0,zy/zz) if zz else 0))
        det=xx*zz-xz*xz
        if abs(det)>1e-12:
            a=(xy*zz-zy*xz)/det;b=(zy*xx-xy*xz)/det
            if a>=0 and b>=0:candidates.append((a,b))
    return min(candidates,key=lambda c:sum((c[0]*r['mib']+c[1]*r['count']-r['actual_ms'])**2 for r in rows))

def collect(root,diagnostic):
    groups=collections.defaultdict(lambda:dict(bytes=0,count=0,actual_ns=0))
    excluded=[]
    for run in sorted((root/'runs').iterdir()):
        if not (run/'results.json').exists():continue
        result=json.loads((run/'results.json').read_text())
        meta=json.loads((run/'metadata.json').read_text())
        daemon=meta.get('daemon') or {}
        eligible=daemon.get('diagnostic_eviction') if diagnostic else daemon.get('residency_budget_mib')
        if not eligible:continue
        if result.get('status')!='PASS':
            excluded.append(dict(run_id=run.name,reason='run failed; raw evidence retained'));continue
        for line in (run/'daemon.trace.log').read_text().splitlines():
            if 'NIXIE_EVENT ' not in line:continue
            event=json.loads(line.split('NIXIE_EVENT ',1)[1])
            if event.get('event_type')!='migration_end' or event.get('success') is not True:
                continue
            size=event.get('bytes');duration=event.get('duration_ns')
            if not size or not duration or duration<=0:continue
            key=(run.name,event['pid'],event['source']+'->'+event['destination'])
            groups[key]['bytes']+=size;groups[key]['actual_ns']+=duration;groups[key]['count']+=1
            task=next((r['task'] for r in result.get('task_results',[]) if r and r['pid']==event['pid']),None)
            arguments=(meta.get('task_arguments') or {}).get(str(task),[])
            groups[key]['pattern']=arguments[arguments.index('--pattern')+1] if '--pattern' in arguments else meta.get('pattern','unknown')
            groups[key]['research_b']=bool(meta.get('research_b'))
            groups[key]['binary_sha256']=meta['binary_sha256']['nixie']
    rows=[]
    for (run,pid,direction),value in groups.items():
        rows.append(dict(run_id=run,pid=pid,direction=direction,**value,
            mib=value['bytes']/1024**2,actual_ms=value['actual_ns']/1e6,
            actual_target='sum of successful per-buffer operation/RPC intervals; not end-to-end critical path'))
    return rows,excluded

def write_csv(name,rows):
    if not rows:return
    with (OUT/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def score(rows,field):
    errors=[abs(r[field]-r['actual_ms']) for r in rows]
    return dict(N=len(rows),mae_ms=statistics.mean(errors) if errors else None,
        wape=sum(errors)/sum(r['actual_ms'] for r in rows) if rows else None)

# Pure algebraic correctness check; synthetic values never enter saved datasets.
test=[dict(mib=x,count=n,actual_ms=2*x+3*n) for x,n in [(1,1),(2,1),(1,2),(3,2)]]
a,b=fit(test,True)
assert math.isclose(a,2,abs_tol=1e-10) and math.isclose(b,3,abs_tol=1e-10)

training,excluded=collect(OLD,True)
test_rows,excluded_auto=collect(ROOT,False)
models={};loo=[];holdout=[]
for direction in sorted({r['direction'] for r in training}):
    rows=[r for r in training if r['direction']==direction]
    size_model=fit(rows,False);allocation_model=fit(rows,True)
    models[direction]=dict(bytes_only=dict(ms_per_mib=size_model[0]),
        allocation_aware=dict(ms_per_mib=allocation_model[0],ms_per_buffer=allocation_model[1]),
        training_runs=len({r['run_id'] for r in rows}),status='FITTED_MODEL_FROM_MEASURED_DATA')
    for heldout in sorted({r['run_id'] for r in rows}):
        train=[r for r in rows if r['run_id']!=heldout]
        simple=fit(train,False);aware=fit(train,True)
        for row in rows:
            if row['run_id']==heldout:
                loo.append(dict(run_id=row['run_id'],direction=direction,pattern=row['pattern'],
                     mib=row['mib'],count=row['count'],actual_ms=row['actual_ms'],
                     bytes_only_predicted_ms=simple[0]*row['mib'],
                     allocation_aware_predicted_ms=aware[0]*row['mib']+aware[1]*row['count'],
                     protocol='leave-one-entire-run-out; predictions are not measurements'))
    for row in test_rows:
        if row['direction']==direction:
            holdout.append(dict(run_id=row['run_id'],pid=row['pid'],direction=direction,
                research_b=row['research_b'],pattern=row['pattern'],
                mib=row['mib'],count=row['count'],actual_ms=row['actual_ms'],
                bytes_only_predicted_ms=size_model[0]*row['mib'],
                allocation_aware_predicted_ms=allocation_model[0]*row['mib']+allocation_model[1]*row['count'],
                protocol='train only older diagnostic runs; test later automatic prototype; no refit'))
scores=[]
for split,rows in [('leave_run_out',loo),('automatic_domain_holdout',holdout),
                   ('automatic_before_policy', [r for r in holdout if not r['research_b']]),
                   ('research_b_policy_holdout', [r for r in holdout if r['research_b']])]:
    for direction in sorted({r['direction'] for r in rows}):
        selected=[r for r in rows if r['direction']==direction]
        for name in ('bytes_only','allocation_aware'):
            scores.append(dict(split=split,direction=direction,model=name,
                               **score(selected,name+'_predicted_ms')))
write_csv('measured_calibration.csv',training)
write_csv('leave_run_out_predictions.csv',loo)
write_csv('automatic_holdout_predictions.csv',holdout)
write_csv('model_scores.csv',scores)
summary=dict(models=models,scores=scores,excluded_runs=excluded+excluded_auto,
    status='RESEARCH_A_PREDICTOR_PROTOTYPE_ONLY',
    limitations=['No hotness or lifetime feature; not an eviction/scheduling policy.',
       'Target sums per-buffer operation intervals, not application critical-path latency.',
       'Cross-domain evaluation changes forced/automatic overlap and source revision; failures are diagnostic information.',
       'Input features use physical handle count and actual bytes, not Python tensor count.',
       'No claim of policy benefit, generalization, or Gate A completion without examining held-out errors.'])
if (OUT/'model.json').exists() and not (OUT/'model-before-research-b.json').exists():
    (OUT/'model-before-research-b.json').write_bytes((OUT/'model.json').read_bytes())
(OUT/'model.json').write_text(json.dumps(summary,indent=2))
print(json.dumps(dict(training_observations=len(training),automatic_holdout_observations=len(holdout),scores=scores),indent=2))
