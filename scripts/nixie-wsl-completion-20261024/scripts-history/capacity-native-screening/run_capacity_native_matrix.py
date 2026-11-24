"""Frozen independent-seed native controls; no forced OOM and no GPU overlap claims."""
import json,random
import launcher as h
from run_capacity import case
from validate_capacity import validate

if __name__=='__main__':
    design=dict(cohort='CAPACITY_SCREENING_NATIVE_V1',widths=[8192,10240,12288],seed_pairs=[[41,42],[43,44],[45,46]],
        steps=64,batch=128,minimum_accuracy=.80,seed=20261024,
        repetitions='Three independent paired runs per point; exploratory, no statistical significance/P99 claim',
        arrival_contract='Two jobs arrive together; FIFO admission queues second job until first complete. Concurrent variant stages first-step state for capacity proof; all preparation/hold time included.',
        no_forced_oom=True,gpu_floor_mib=1024,ram_floor_mib=1536)
    h.save_json(h.ROOT/'capacity-native-screening-design.json',design)
    rows=[]
    for width in design['widths']:
        solos={}
        for seed in [41,42,43,44,45,46]:
            found=[]
            for old in (h.ROOT/'capacity-runs').iterdir():
                if not (old/'results.json').exists():continue
                m=json.loads((old/'metadata.json').read_text());v=json.loads((old/'results.json').read_text())
                if m['backend']=='native' and m['jobs']==1 and m['seed']==seed and m['steps']==64 and m['width']==width and v['status']=='PASS':found.append((old,v))
            d,r=found[-1] if found else case(width,seed=seed,steps=64,policy='solo')
            assert r['status']=='PASS',(d,r['errors'])
            v=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8);h.save_json(d/'screening-capacity-validation.json',v);h.mirror(d)
            assert v['status']=='PASS',v
            solos[seed]=r;rows.append(dict(path=str(d),width=width,seed=seed,policy='solo',status=v['status']))
            h.save_json(h.ROOT/'capacity-native-screening-summary.json',rows)
        order=[(s,p) for s in [41,43,45] for p in ['native-admission','native-concurrent']]
        random.Random(design['seed']+width).shuffle(order)
        h.save_json(h.ROOT/f'capacity-native-order-w{width}.json',order)
        for seed,policy in order:
            demand=max(solos[seed]['sampled_solo_physical_increment_bytes'],solos[seed+1]['sampled_solo_physical_increment_bytes'])
            d,r=case(width,jobs=2,policy=policy,seed=seed,steps=64,solo_increment=demand)
            v=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8);h.save_json(d/'independent-capacity-validation.json',v);h.mirror(d)
            assert v['status'] in ['PASS','NOT_RUN_SAFETY'],v
            rows.append(dict(path=str(d),width=width,seed=seed,policy=policy,status=r['status'],validation_status=v['status']))
            h.save_json(h.ROOT/'capacity-native-screening-summary.json',rows)
    print('NATIVE_MATRIX_COMPLETE '+str(len(rows)),flush=True)
