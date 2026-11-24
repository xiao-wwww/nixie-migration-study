import json
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import app_case,compare
from validate_app_storage import validate_folder

if __name__=='__main__':
    old=Path('/home/biubiu/nixie-experiments/cublas-20261024/real-app-runs');baselines={}
    for d in old.iterdir():
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['steps']==4096 and m['requests']==24 and r['status']=='PASS':baselines[m['seed']]=(d,r)
    cases=[(20,2,False),(21,2,False),(22,2,False),(20,1,False),(20,2,True),(21,2,False),(22,2,False),(20,2,False)]
    h.save_json(h.ROOT/'exit-fix-verification-design.json',dict(required_cases=cases[:5],maximum_cases=cases,
        extension_rule='Only extend beyond five if no OS-confirmed driver-shutdown cancellation has been exercised',
        legacy_complete_exceptions_disabled=True,checks='Full numeric equivalence, call+terminal-cancellation semantics, independent protocol and storage ranges'))
    rows=[];cancellations=0
    try:
        for index,(seed,limit,resume) in enumerate(cases):
            hybrid.start(100,limit==2)
            d,r=app_case('nixie',seed=seed,steps=4096,requests=24,resume=resume,pressure=True)
            if r['status']!='PASS':raise RuntimeError(str((d,r['errors'])))
            comparison=compare(baselines[seed],(d,r));assert comparison['status']=='PASS'
            storage=validate_folder(d);h.save_json(d/'application-storage-validation.json',storage);assert storage['status']=='PASS',storage
            count=r['call_validation'].get('terminal_cancellation_count',0);cancellations+=count
            rows.append(dict(path=str(d),seed=seed,limit=limit,resume=resume,terminal_cancellations=count,status='PASS'))
            h.save_json(h.ROOT/'exit-fix-verification-summary.json',rows);h.mirror(d)
            print('EXIT_FIX_PASS '+json.dumps(rows[-1]),flush=True)
            if index>=4 and cancellations:break
    finally:hybrid.start(None,False,False)
