"""Prespecified repeated original workload, diagnostic-only runtime, no failure exemptions."""
import json
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import app_case,numerical_checks,records

if __name__=='__main__':
    previous=Path('/home/biubiu/nixie-experiments/cublas-20261024/real-app-runs')
    baselines={}
    for d in previous.iterdir():
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['steps']==4096 and m['requests']==24 and r['status']=='PASS':baselines[m['seed']]=(d,r)
    summary=[]
    h.save_json(h.ROOT/'exit-diagnosis-design.json',dict(max_runs=10,seeds=[21,20,22],steps=4096,requests=24,
        stop='After first concrete nonzero CUDA return at quiescence, or ten complete rounds',
        source='Diagnostic events only; all preexisting runtime control semantics retained',
        original_strict_failure_preserved=True))
    try:
        for i in range(10):
            seed=[21,20,22][i%3]
            hybrid.start(100,True)
            d,r=app_case('nixie',seed=seed,steps=4096,requests=24,pressure=True)
            if all(k in r for k in ['llm','train']):
                num=numerical_checks(baselines[seed],(d,r));h.save_json(d/'native-comparison.json',num)
            failures=[x for k in ['llm','train','pressure'] for x in records(d/(k+'.log'))
                if x.get('event_type')=='quiesce_cuda_stage' and x.get('cuda_result',0)!=0]
            strict=r.get('strict_call_validation',r.get('call_validation'))
            row=dict(path=str(d),reported_status=r['status'],strict_status=strict['status'],failures=failures,exit_codes=r['exit_codes'])
            h.save_json(d/'diagnostic-outcome.json',row);h.mirror(d);summary.append(row)
            h.save_json(h.ROOT/'exit-diagnosis-summary.json',summary)
            print('DIAGNOSTIC '+json.dumps(row),flush=True)
            if failures:break
            if r['status']!='PASS':break
    finally:hybrid.start(None,False,False)
