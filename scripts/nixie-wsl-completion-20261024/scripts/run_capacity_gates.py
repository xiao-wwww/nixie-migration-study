"""Numeric/protocol gates before scaling or interpreting capacity."""
import json
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_capacity import case,start_runtime
from run_cublas import records
from validate_hybrid import read_events,validate_real_app_protocol
from validate_shutdown_cancellation import validate_shutdown_cancellations

def protocols(d,r):
    meta=json.loads((d/'metadata.json').read_text());workers=r['workers']
    c=meta['daemon'];logs=[job+'.log' for job in workers]
    call=validate_shutdown_cancellations(d,log_names=logs+['daemon.trace.log'],
        exit_codes_by_pid={value['pid']:r['exit_codes'][job] for job,value in workers.items()},require_quiescence=len(workers)>1)
    proto=validate_real_app_protocol(daemon_events=read_events(d/'daemon.stdout.log'),
        task_records_by_pid={value['pid']:records(d/(job+'.log')) for job,value in workers.items()},
        completed_by_pid={value['pid']:value for value in workers.values()},backend='nixie',
        budget_bytes=c['global_residency_budget_bytes'],max_active=c['hybrid_max_active'],
        measurement_start_ns=meta['arrival_ns'],measurement_end_ns=r['controller_finished_ns'])
    h.save_json(d/'calls-validation.json',call);h.save_json(d/'protocol-validation.json',proto);h.mirror(d)
    assert call['status']==proto['status']=='PASS',(call['errors'],proto['errors'])
    return call,proto

def compare_job(reference,test):
    fields=['steps','batch','width','seed','initial_state_sha256','final_state_sha256','loss_sha256','test_accuracy','effective_samples']
    checks={f:reference[f]==test[f] for f in fields}
    assert all(checks.values()),checks
    return checks

if __name__=='__main__':
    rows=[]
    try:
        # Small wide-shape gate, then a two-job resident gate, then the high-demand candidate.
        for width,jobs in [(4096,1),(8192,2),(12288,2)]:
            baselines={}
            for seed in range(20,20+jobs):
                matches=[]
                for d in (h.ROOT/'capacity-runs').iterdir():
                    m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
                    if m['backend']=='native' and m['width']==width and m['seed']==seed and m['steps']==32 and m['jobs']==1 and r['status']=='PASS':matches.append((d,r))
                if not matches:matches=[case(width,seed=seed)]
                assert matches[-1][1]['status']=='PASS'
                baselines[seed]=matches[-1][1]['workers']['train0']
            start_runtime(4096,2,250,'512m' if width<=8192 else '3072m')
            d,r=case(width,'nixie',jobs,'hybrid-gate',steps=32)
            assert r['status']=='PASS',(str(d),r['errors'])
            call,proto=protocols(d,r)
            comparison={job:compare_job(baselines[value['seed']],value) for job,value in r['workers'].items()}
            h.save_json(d/'native-comparison.json',dict(status='PASS',checks=comparison));h.mirror(d)
            row=dict(path=str(d),width=width,jobs=jobs,status='PASS',migration=proto['migration_completion']);rows.append(row)
            h.save_json(h.ROOT/'capacity-gates-summary.json',rows);print('CAPACITY_GATE '+json.dumps(row),flush=True)
            hybrid.start(None,False,False)
    finally:hybrid.start(None,False,False)
