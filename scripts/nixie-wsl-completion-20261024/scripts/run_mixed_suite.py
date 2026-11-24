"""Fixed-arrival Pythia foreground plus two real training jobs; pilot cohorts."""
import argparse,json,random
import launcher as h
from run_mixed_capacity import case
from validate_mixed_capacity import validate
from run_capacity_hostfix_gates import start_bounded,restore
from backend_order_gate import run as backend_order_gate

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['native','nixie'])
    p.add_argument('--width',type=int,default=10240);p.add_argument('--repeats',type=int,default=3);a=p.parse_args()
    selected=json.loads((h.ROOT/'capacity-selected-quantum.json').read_text()) if a.phase=='nixie' else None
    design=dict(cohort='MIXED_REAL_STATE_SCREENING_V1',phase=a.phase,width=a.width,steps=32,seed=20,
        requests=24,repeats=a.repeats,arrivals=[dict(pattern='uniform',interval_ms=1000),dict(pattern='burst',interval_ms=4000)],
        policies=['native-llm-solo','native-admission'] if a.phase=='native' else ['temporal','hybrid'],
        selected_quantum=selected,random_seed=2026102403,
        repetition_scope='Fresh process repetitions of fixed seed/data/arrival trace; no independent-data or stable P99 claim',
        scope='All background cold-start/staging/queue time included; foreground warmed before common external arrivals. Instrumented pilot, not production performance.',
        resources=dict(managed_mib=4096,shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0,gpu_floor_mib=1024,ram_floor_mib=1536))
    refs=[]
    for d in (h.ROOT/'capacity-runs').iterdir():
        if not (d/'results.json').exists():continue
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['jobs']==1 and m['width']==a.width and m['steps']==32 and m['seed'] in [20,21] and r['status']=='PASS':
            refs.append(r['sampled_solo_physical_increment_bytes'])
    assert len(refs)>=2;demand=max(refs);rows=[]
    design['native_solo_demand_each_bytes']=demand
    h.save_json(h.ROOT/f'mixed-{a.phase}-screening-design.json',design)
    try:
        for arrival in design['arrivals']:
            order=[(repeat,policy) for repeat in range(a.repeats) for policy in design['policies']]
            if a.phase=='nixie':random.Random(design['random_seed']+arrival['interval_ms']).shuffle(order)
            for repeat,policy in order:
                if a.phase=='nixie':
                    limit=1 if policy=='temporal' else 2
                    start_bounded(4096,limit,selected[str(limit)]['quantum_ms'],'2048m')
                d,r=case(policy,width=a.width,steps=32,requests=24,seed=20,arrival_pattern=arrival['pattern'],
                         interval_ms=arrival['interval_ms'],solo_increment=demand)
                v=validate(d,h.ROOT/'capacity-runs',h.ROOT/'mixed-capacity-runs')
                h.save_json(d/'independent-mixed-validation.json',v)
                b=backend_order_gate(d) if a.phase=='nixie' else None
                if b:h.save_json(d/'backend-order-gate.json',b)
                h.mirror(d)
                row=dict(path=str(d),phase=a.phase,policy=policy,repeat=repeat,arrival=arrival,status=r['status'],validation_status=v['status'])
                if b:row.update(backend_order_status=b['status'],backend_order_gate_pass=b['gate_pass'])
                rows.append(row);h.save_json(h.ROOT/f'mixed-{a.phase}-screening-summary.json',rows)
                print('MIXED_SCREENING '+json.dumps(row),flush=True)
                assert v['status']=='PASS',dict(row=row,errors=v['errors'],missing=v['missing_evidence'])
                if b:assert b['gate_pass'],b
    finally:
        if a.phase=='nixie':restore()
