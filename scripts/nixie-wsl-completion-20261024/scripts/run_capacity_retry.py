import json
import launcher as h
import run_hybrid as hybrid
from run_capacity import case,start_runtime
from run_capacity_gates import protocols,compare_job
from validate_capacity import validate

if __name__=='__main__':
    h.save_json(h.ROOT/'capacity-smaller-shm-design.json',dict(width=12288,jobs=2,steps=32,seeds=[20,21],shmem_mib=2048,hostmem_mib=256,
        prior_failure='3072MiB pinned SHM plus two workers crossed1536MiB RAM floor; stopped with GPU floor intact',
        change='Reduce pinned pool by1024MiB, keep same app/managedcap/safety floors; record any lower-tier spill',gpu_floor_mib=1024,ram_floor_mib=1536))
    try:
        start_runtime(4096,2,250,'2048m')
        d,r=case(12288,'nixie',2,'hybrid-shm2048-gate',steps=32)
        assert r['status']=='PASS',(str(d),r['errors'])
        protocols(d,r)
        report=validate(d,h.ROOT/'capacity-runs',require_migration=True,min_accuracy=.8)
        h.save_json(d/'independent-capacity-validation.json',report);h.mirror(d)
        assert report['status']=='PASS',report
        print('CAPACITY_RETRY_COMPLETED '+str(d),flush=True)
    finally:hybrid.start(None,False,False)
