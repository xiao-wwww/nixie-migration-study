"""New cohorts with isolated 3-second NVML control. Never replaces old results."""
import argparse,json,random,traceback
from pathlib import Path
import launcher as h
from monitor_cohort import sha
from monitor_cohort_v2 import installed,identity
from run_capacity import case
from run_capacity_hostfix_gates import start_bounded,restore
from validate_capacity import validate
from backend_order_gate import run as backend_gate
from run_mixed_capacity import case as mixed_case
from validate_mixed_capacity import validate as mixed_validate

def solo_demand(width,seed,steps):
    found={}
    for d in sorted((h.ROOT/'capacity-runs').iterdir()):
        if not (d/'results.json').exists():continue
        m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
        if m['backend']=='native' and m['jobs']==1 and m['width']==width and m['steps']==steps and m['seed'] in (seed,seed+1) and r['status']=='PASS':
            found[m['seed']]=dict(path=str(d),demand=r['sampled_solo_physical_increment_bytes'])
    assert set(found)=={seed,seed+1},found
    return max(r['demand'] for r in found.values()),list(found.values())

def main():
    ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['pilot','native','nixie','mixed-native','mixed-nixie']);ap.add_argument('--widths',type=int,nargs='+',choices=[8192,10240,12288],default=[8192,10240,12288]);a=ap.parse_args()
    directory=h.ROOT/'direct-monitor-cohorts'/(h.stamp()+'-'+a.phase);directory.mkdir(parents=True)
    selected=json.loads((h.ROOT/'capacity-selected-quantum.json').read_text())
    design=dict(cohort='PERSISTENT_NVML_V2',phase=a.phase,monitor_identity=identity(),selected_quantum=selected,
        parameter_boundary='250ms preselected by old-monitor equal-budget exploratory tuning; held fixed, not newly optimized.',
        comparison_boundary='Timing only compared within this new monitor cohort; old native solos remain numerical truth and conservative preflight estimates only.',
        stop_rule='First executed FAIL aborts this phase; original record preserved. No within-cohort retry.',
        gpu_floor_mib=1024,ram_floor_mib=1536,query_deadline_seconds=3.0,
        managed_mib=4096,shmem_mib=2048,hostmem_mib=256,hostmem_burst_mib=0,
        runner_sha256=sha(Path(__file__)),repeats=3,random_seed=2026102402)
    if a.phase=='pilot':order=[dict(width=12288,seed=41,limit=2,policy='direct-monitor-gate',backend='nixie')]
    elif a.phase=='native':
        order=[dict(width=w,seed=s,policy=p,backend='native') for w in a.widths for s in (41,43,45) for p in ('native-admission','native-concurrent')]
        random.Random(2026102404).shuffle(order)
    elif a.phase=='nixie':
        order=[dict(width=w,seed=s,limit=n,policy='temporal-tuned' if n==1 else 'hybrid-tuned',backend='nixie') for w in a.widths for s in (41,43,45) for n in (1,2)]
        random.Random(2026102402).shuffle(order)
    else:
        policies=['native-llm-solo','native-admission'] if a.phase=='mixed-native' else ['temporal','hybrid']
        order=[dict(arrival=pattern,interval_ms=interval,repeat=r,policy=p,width=10240,seed=20) for pattern,interval in [('uniform',1000),('burst',4000)] for r in range(3) for p in policies]
        if a.phase=='mixed-nixie':random.Random(2026102403).shuffle(order)
    design['requested_widths']=a.widths;design['order']=order;h.save_json(directory/'design.json',design);rows=[]
    status='FAIL'
    try:
        with installed(directory) as ident:
            for item in order:
                if a.phase.startswith('mixed'):
                    is_nixie=a.phase=='mixed-nixie';demand,refs=solo_demand(item['width'],20,32)
                    if is_nixie:
                        n=1 if item['policy']=='temporal' else 2
                        start_bounded(4096,n,selected[str(n)]['quantum_ms'],'2048m')
                    d,r=mixed_case(item['policy'],width=item['width'],steps=32,requests=24,seed=20,
                        arrival_pattern=item['arrival'],interval_ms=item['interval_ms'],solo_increment=demand)
                    v=mixed_validate(d,h.ROOT/'capacity-runs',h.ROOT/'mixed-capacity-runs')
                    filename='independent-mixed-validation.json'
                else:
                    is_nixie=item['backend']=='nixie';demand,refs=solo_demand(item['width'],item['seed'],64)
                    n=item.get('limit',2);q=selected[str(n)]['quantum_ms']
                    if is_nixie:start_bounded(4096,n,q,'2048m')
                    d,r=case(item['width'],item['backend'],2,item['policy'],seed=item['seed'],steps=64,
                        solo_increment=demand,limit=n,quantum=q,fixed_priority='interactive' if is_nixie else None)
                    v=validate(d,h.ROOT/'capacity-runs',min_accuracy=.8)
                    filename='independent-capacity-validation.json'
                h.save_json(d/filename,v)
                b=backend_gate(d) if is_nixie else None
                if b:h.save_json(d/'backend-order-gate.json',b)
                row=dict(**item,path=str(d),status=r['status'],validation_status=v['status'],
                    validation_filename=filename,validation_sha256=sha(d/filename),monitor_identity=ident,
                    numerical_reference_candidates=refs,
                    makespan_s=v.get('workload',{}).get('application_makespan_s'),
                    errors=v.get('errors'),missing_evidence=v.get('missing_evidence'))
                if b:row.update(backend_order_status=b['status'],backend_order_gate_pass=b['gate_pass'])
                rows.append(row);h.save_json(directory/'summary.json',rows);h.mirror(d);h.mirror(directory)
                print('DIRECT_MONITOR_RUN '+json.dumps(row),flush=True)
                assert r['status'] in ('PASS','NOT_RUN_SAFETY') and v['status']==r['status'],row
                if b:assert b['gate_pass'],b
        # Provider shutdown is part of the cohort gate, so commit PASS only
        # after the installed context has exited successfully.
        status='PASS'
    except BaseException:
        status='FAIL'
        (directory/'error.log').write_text(traceback.format_exc());raise
    finally:
        try:
            if a.phase in ('pilot','nixie','mixed-nixie'):restore()
        except BaseException:
            status='FAIL';(directory/'cleanup-error.log').write_text(traceback.format_exc());raise
        finally:
            h.save_json(directory/'completion.json',dict(status=status,attempted=len(rows),planned=len(order)))
            h.mirror(directory)
    print('DIRECT_MONITOR_COHORT_COMPLETE '+str(directory),flush=True)

if __name__=='__main__':main()

