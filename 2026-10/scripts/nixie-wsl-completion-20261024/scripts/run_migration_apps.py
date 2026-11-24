"""Real state migration cohort; low managed budget, not physical capacity pressure."""
import json
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import app_case,compare,records
from validate_hybrid import read_events,validate_real_app_protocol

def baseline(seed):
    matches=[]
    for d in (h.ROOT/'real-app-runs').iterdir():
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['steps']==4096 and m['requests']==24 and m['seed']==seed and r['status']=='PASS':matches.append((d,r))
    assert len(matches)==1,(seed,len(matches));return matches[0]

def verify(d,r,cap,max_active):
    assert r['status']=='PASS'
    report=validate_real_app_protocol(daemon_events=read_events(d/'daemon.stdout.log'),
        task_records_by_pid={r[k]['pid']:(d/(k+'.log')).read_text() for k in ['llm','train']},
        completed_by_pid={r[k]['pid']:r[k] for k in ['llm','train']},backend='nixie',budget_bytes=cap*h.MIB,
        max_active=max_active,measurement_start_ns=r['start_ns'],measurement_end_ns=r['end_ns'],
        require_migration=True,require_migration_pids=[r[k]['pid'] for k in ['llm','train']])
    h.save_json(d/'migration-protocol-validation.json',report);h.mirror(d)
    assert report['status']=='PASS',report

if __name__=='__main__':
    design=dict(cohort='CUBLAS_REAL_STATE_MIGRATION_CORRECTNESS',seeds=[20,21,22],steps=4096,requests=24,
        cap_mib=112,max_active=[1,2],checkpoint_resume_seeds=[20,21,22],physical_pressure=False,
        selection='Prior all-resident measured managed peak132MiB;112MiB exceeds each application individually but not both. No allocation padding.',
        checks='Identical every loss, final model+Adam, token IDs+all logits hashes; strict call/quiescence and matched DMA; map model and optimizer storage IDs.',
        performance_claim=False)
    h.save_json(h.ROOT/'migration-app-design.json',design)
    summary=[]
    try:
        for seed in design['seeds']:
            n=baseline(seed)
            for limit in design['max_active']:
                hybrid.start(112,limit==2)
                d,r=app_case('nixie',seed=seed,steps=4096,requests=24)
                verify(d,r,112,limit);check=compare(n,(d,r));assert check['status']=='PASS'
                summary.append(dict(path=str(d),seed=seed,max_active=limit,comparison=check))
                h.save_json(h.ROOT/'migration-app-summary.json',summary)
        for seed in design['checkpoint_resume_seeds']:
            hybrid.start(112,True)
            d,r=app_case('nixie',seed=seed,steps=4096,requests=24,resume=True)
            verify(d,r,112,2);check=compare(baseline(seed),(d,r));assert check['status']=='PASS' and r['train']['resumed_half']
            summary.append(dict(path=str(d),seed=seed,max_active=2,resume=True,comparison=check))
            h.save_json(h.ROOT/'migration-app-summary.json',summary)
    finally:hybrid.start(None,False,False)
