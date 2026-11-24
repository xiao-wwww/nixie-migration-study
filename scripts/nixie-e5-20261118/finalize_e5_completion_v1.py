"""Write the final E5 evidence index only after actual execution and batch checks pass."""
import hashlib,json
from datetime import datetime,timezone
from pathlib import Path
HERE=Path(__file__).resolve().parent
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
files={
 'formal_manifest':'e5-formal-manifest-v1.json',
 'preformal_gates':'e5-batch03-preformal-gates-v1.json',
 'batch_reconciliation':'e5-formal18-final-audit-01/reconciliation.json',
 'raw_integrity':'e5-formal18-final-audit-01/raw-integrity.json',
 'results':'e5-formal18-results-v1.json',
 'descriptive_check':'e5-formal18-descriptive-check-v1.json',
 'paired_results_png':'e5-formal18-figures-v1/paired-results.png',
 'steady_timeline_png':'e5-formal18-figures-v1/timeline-steady.png',
 'burst_timeline_png':'e5-formal18-figures-v1/timeline-burst.png',
 'paired_results_svg':'e5-formal18-figures-v1/paired-results.svg',
 'steady_timeline_svg':'e5-formal18-figures-v1/timeline-steady.svg',
 'burst_timeline_svg':'e5-formal18-figures-v1/timeline-burst.svg',
 'figure_receipt':'e5-formal18-figures-v1/figure-receipt.json',
 'prior_batch01':'e5-final6-batch01-outcome-v1.json',
 'prior_batch02':'e5-final6-batch02-outcome-v1.json'}
recon=load(HERE/files['batch_reconciliation']);integrity=load(HERE/files['raw_integrity']);descriptive=load(HERE/files['descriptive_check'])
if recon['status']!='PASS' or integrity['status']!='PASS':raise RuntimeError('Final reconciliation and raw integrity must actually PASS')
if descriptive['planned']!=18 or descriptive['PASS']!=18 or descriptive['complete_paired_triplets']!=6 or descriptive['requests_crosschecked']!=864 or not descriptive['all_measurement_issues_empty']:raise RuntimeError('Exact formal denominator and measurements required')
plan=load(HERE/files['formal_manifest']);rows=[]
for case in plan['cases']:
    root=HERE/Path(case['root']).name;report=load(root/'independent-cohort-audit-v10.json');completion=load(root/'completion.json')
    if report['status']!='PASS' or not report['formal_eligible'] or report['scene_missing'] or completion['cleanup']['status']!='PASS':raise RuntimeError('Every original formal case must pass')
    rows.append(report['observations']['resources']['minima_bytes'])
if len(rows)!=18:raise RuntimeError('Original formal count differs')
record=dict(schema='e5-verified-completion-v1',status='COMPLETE',completed_utc=datetime.now(timezone.utc).isoformat(),
    experiment='E5 constructed real-application group switching',platform='RTX 5060 Laptop / WSL2',
    formal=dict(planned=18,attempted=18,PASS=18,FAIL=0,NOT_COVERED=0,UNEXECUTED=0,complete_paired_triplets=6,
        A_requests=864,A_generated_tokens=13824,B_total_optimizer_steps=1152,C_total_optimizer_steps=1152),
    final_pilots=dict(batch_id='batch03',planned=6,PASS=6,raw_budget_gate='PASS'),
    historical_pilot_denominators_preserved=dict(batch01=dict(planned=6,PASS=1,FAIL=1,UNEXECUTED=4),batch02=dict(planned=6,PASS=3,FAIL=1,UNEXECUTED=2)),
    measurement_mode='correctness_instrumented_v1',managed_budget_mib=192,role_quotas_mib=dict(A=104,B=88,C=88),
    resource_sample_minima_bytes={key:min(row[key] for row in rows) for key in ('windows','wsl','gpu')},
    limits=['Constructed cooperative B checkpoint and managed residency budget.',
      'Full verification remains in measured service and training timelines.',
      '48 requests per case and three repeats describe this workload; no stable P95/P99 or overall-optimum claim.',
      'Counterfactual managed residency pressure is not physical GPU OOM or actual simultaneous ABC execution.'],
    artifacts={key:dict(file=value,sha256=sha(HERE/value)) for key,value in files.items()},
    all_GPU_work_finished=True,host_monitor06_stopped=True,extra_experiments_started=False,writer_sha256=sha(__file__))
out=HERE/'e5-completion-20261119-v1.json'
with out.open('x',encoding='utf-8') as f:json.dump(record,f,indent=2);f.write('\n')
progress=load(HERE/'execution-progress.json');progress.update(status='E5_COMPLETE_FORMAL18_AND_FINAL_RAW_AUDIT_PASS',active_gpu_run=None,
    completion_record=out.name,next_action='E5 complete; no further experiment launched.')
progress['active_host_monitor']['status']='STOPPED_EXIT0_ALL_GPU_WORK_FINISHED'
progress['planned_formal'].update(attempted=18,unexecuted=0,independently_passed=18)
with (HERE/'execution-progress.json').open('w',encoding='utf-8') as f:json.dump(progress,f,indent=2);f.write('\n')
print(json.dumps(dict(status='COMPLETE',file=str(out),sha256=sha(out),formal_PASS=18)))
