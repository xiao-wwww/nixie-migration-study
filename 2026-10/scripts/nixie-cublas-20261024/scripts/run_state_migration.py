"""Force full managed eviction with a 100MiB bounded companion; no capacity claim."""
import json
import launcher as h
import run_hybrid as hybrid
from run_cublas import app_case,compare
from run_migration_apps import baseline
from validate_app_storage import validate_folder

if __name__=='__main__':
    cases=[(20,2,False),(21,2,False),(22,2,False),(20,1,False),(20,2,True)]
    design=dict(cohort='BOUNDED_FULL_STATE_EVICTION_V1',cases=cases,cap_mib=100,companion_mib=100,
        steps=4096,requests=24,physical_pressure=False,performance_claim=False,
        rationale='cap112 copied only non-model/non-Adam handles. Companion fills whole100MiB managedbudget and thus requires other managed allocations to vacate. Individual application measured peak <=100MiB.',
        stop_on='Any exit, full data/state comparison, protocol or full per-storage bidirectional coverage failure')
    h.save_json(h.ROOT/'state-migration-design.json',design);summary=[]
    try:
        for seed,limit,resume in cases:
            hybrid.start(100,limit==2)
            d,r=app_case('nixie',seed=seed,steps=4096,requests=24,resume=resume,pressure=True)
            assert r['status']=='PASS',r['errors']
            assert compare(baseline(seed),(d,r))['status']=='PASS'
            storage=validate_folder(d);h.save_json(d/'application-storage-validation.json',storage);h.mirror(d)
            assert storage['status']=='PASS',storage
            assert r['protocol_validation']['migration_completion']['successful_matched_gpu_migrations']>0
            summary.append(dict(path=str(d),seed=seed,max_active=limit,resume=resume,status='PASS',storage=storage['status']))
            h.save_json(h.ROOT/'state-migration-summary.json',summary)
            print('STATE_MIGRATION_PASS '+str(d),flush=True)
    finally:hybrid.start(None,False,False)
