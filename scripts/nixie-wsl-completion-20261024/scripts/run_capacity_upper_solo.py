"""One predeclared bounded upper Native solo, after 12288 calibration succeeds."""
import json
import launcher as h
from capacity_math import mlp_sizes,safety_admission
from run_capacity import case,physical
from validate_capacity import validate

if __name__=='__main__':
    refs=[]
    for d in (h.ROOT/'capacity-runs').iterdir():
        if not (d/'results.json').exists():continue
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['width']==12288 and m['jobs']==1 and r['status']=='PASS':refs.append(r['sampled_solo_physical_increment_bytes'])
    assert refs
    # Scale the observed largest lower-point peak, retaining another 128MiB.
    predicted=int(max(refs)*mlp_sizes(13312)['estimated_peak_bytes']/mlp_sizes(12288)['estimated_peak_bytes'])+128*h.MIB
    res=physical();gate=safety_admission(res['gpu_free_bytes'],res['mem_available_bytes'],predicted,1024*h.MIB)
    design=dict(cohort='UPPER_SOLO_BOUNDARY_CHARACTERIZATION',width=13312,steps=32,seed=20,
                projected_gpu_increment_bytes=predicted,resources=res,preflight=gate,
                stop='One point only. No hard OOM, no extrapolated Nixie success beyond managed limit.')
    h.save_json(h.ROOT/'capacity-upper-solo-design.json',design)
    if gate['admit']:
        d,r=case(13312,steps=32,seed=20,solo_increment=predicted)
        v=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8)
        h.save_json(d/'independent-capacity-validation.json',v);h.mirror(d)
        h.save_json(h.ROOT/'capacity-upper-solo-summary.json',dict(path=str(d),status=r['status'],validation_status=v['status']))
        print('UPPER_SOLO '+json.dumps(dict(path=str(d),status=r['status'],validation_status=v['status'])),flush=True)
    else:
        h.save_json(h.ROOT/'capacity-upper-solo-summary.json',dict(status='NOT_RUN_SAFETY',preflight=gate))
        print('UPPER_SOLO NOT_RUN_SAFETY',flush=True)
