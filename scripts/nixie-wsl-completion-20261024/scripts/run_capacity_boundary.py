import json
import launcher as h
import run_hybrid as hybrid
from run_capacity import case,start_runtime
from run_capacity_gates import protocols
from validate_capacity import validate

if __name__=='__main__':
    rows=[]
    h.save_json(h.ROOT/'capacity-boundary-design.json',dict(width=10240,steps=32,seeds=[20,21],
        reason='W12288 two-job host pressure crossed safety floor twice. Do not decrease safety margins or use more host spill.',
        next_gate='10240 represents the intermediate real-state demand; existing512MiB SHM bounds pinning but lower tiers require audit'))
    for seed in [20,21]:
        d,r=case(10240,seed=seed)
        assert r['status']=='PASS',r
        report=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8);h.save_json(d/'independent-capacity-validation.json',report);h.mirror(d)
        assert report['status']=='PASS',report
        rows.append(dict(path=str(d),seed=seed,solo_increment=r['sampled_solo_physical_increment_bytes']))
    h.save_json(h.ROOT/'capacity-boundary-solo-summary.json',rows)
