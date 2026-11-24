"""Predeclared equal tuning budgets, then disjoint-seed capacity screening."""
import argparse,json,random
import launcher as h
from run_capacity import case
from run_capacity_hostfix_gates import start_bounded,restore
from validate_capacity import validate
from backend_order_gate import run as backend_order_gate

def checked(width,limit,quantum,seed,steps,policy):
    start_bounded(4096,limit,quantum,'2048m')
    d,r=case(width,'nixie',2,policy,seed=seed,steps=steps,limit=limit,quantum=quantum,
             fixed_priority='interactive')
    v=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8)
    h.save_json(d/'independent-capacity-validation.json',v)
    b=backend_order_gate(d);h.save_json(d/'backend-order-gate.json',b);h.mirror(d)
    row=dict(path=str(d),width=width,max_active=limit,quantum_ms=quantum,seed=seed,steps=steps,
             policy=policy,status=r['status'],validation_status=v['status'],
             makespan_s=v.get('workload',{}).get('application_makespan_s'),
             observed_quantum_ms=v.get('observed_research_quantum_ms'))
    row.update(backend_order_status=b['status'],backend_order_gate_pass=b['gate_pass'])
    print('CAPACITY_SCREENING '+json.dumps(row),flush=True)
    return row

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['tuning','screening'])
    p.add_argument('--tune-width',type=int,default=10240)
    p.add_argument('--widths',type=int,nargs='+',default=[8192,10240,12288]);a=p.parse_args()
    rows=[]
    try:
        if a.phase=='tuning':
            design=dict(cohort='CAPACITY_QUANTUM_TUNING_V1',width=a.tune_width,steps=32,seeds=[20,21],
                quantum_candidates_ms=[10,50,100,250],max_active=[1,2],fixed_priority='interactive',
                repeats=1,random_order_seed=2026102401,
                selection_rule='For each slot count separately, minimize arrival-to-all-complete. Among candidates within 5 percent of minimum choose largest quantum. All must pass exact correctness/protocol/resource gates.',
                boundary='One paired tuning trace per candidate, exploratory parameter selection; final test seeds 41..46 are disjoint. Same tuning budget for both policies.',
                shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0,managed_mib=4096)
            order=[(limit,q) for limit in [1,2] for q in design['quantum_candidates_ms']]
            random.Random(design['random_order_seed']).shuffle(order);design['order']=order
            h.save_json(h.ROOT/'capacity-quantum-tuning-design.json',design)
            for limit,q in order:
                row=checked(a.tune_width,limit,q,20,32,'quantum-tuning')
                rows.append(row);h.save_json(h.ROOT/'capacity-quantum-tuning-summary.json',rows)
                assert row['validation_status']=='PASS',row
                assert row['backend_order_gate_pass'],row
                assert row['observed_quantum_ms']==[q],row
            selected={}
            for limit in [1,2]:
                candidates=[r for r in rows if r['max_active']==limit]
                minimum=min(r['makespan_s'] for r in candidates)
                best=max((r for r in candidates if r['makespan_s']<=minimum*1.05),key=lambda r:r['quantum_ms'])
                selected[str(limit)]=dict(quantum_ms=best['quantum_ms'],minimum_observed_s=minimum,
                    selected_tuning_run=best['path'],selected_tuning_s=best['makespan_s'])
            h.save_json(h.ROOT/'capacity-selected-quantum.json',selected)
            print('SELECTED_QUANTUM '+json.dumps(selected),flush=True)
        else:
            selected=json.loads((h.ROOT/'capacity-selected-quantum.json').read_text())
            design=dict(cohort='CAPACITY_SCREENING_NIXIE_V1',widths=a.widths,seeds=[41,43,45],steps=64,
                selected=selected,max_active=[1,2],minimum_accuracy=.8,repeats=3,fixed_priority='interactive',
                random_order_seed=2026102402,managed_mib=4096,shmem_mib=2048,hostmem_burst_mib=0,
                scope='All instrumented arrival/staging/queue/hash overhead included; no production throughput/significance claim')
            order=[(width,seed,limit) for width in a.widths for seed in [41,43,45] for limit in [1,2]]
            random.Random(design['random_order_seed']).shuffle(order);design['order']=order
            h.save_json(h.ROOT/'capacity-nixie-screening-design.json',design)
            for width,seed,limit in order:
                q=selected[str(limit)]['quantum_ms']
                row=checked(width,limit,q,seed,64,'temporal-tuned' if limit==1 else 'hybrid-tuned')
                rows.append(row);h.save_json(h.ROOT/'capacity-nixie-screening-summary.json',rows)
                assert row['validation_status']=='PASS',row
                assert row['backend_order_gate_pass'],row
            print('NIXIE_MATRIX_COMPLETE '+str(len(rows)),flush=True)
    finally:restore()
