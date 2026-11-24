from pathlib import Path
import csv,json,statistics
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
ROOT=Path(__file__).resolve().parent.parent;OUT=ROOT/'analysis'
def save(name,v):(OUT/name).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def csvwrite(name,rows):
    with (OUT/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def quantile(v,q):
    s=sorted(v);x=(len(s)-1)*q;i=int(x);return s[i]+(s[min(i+1,len(s)-1)]-s[i])*(x-i)
rows=[];requests=[]
for d in sorted((ROOT/'real-app-runs').iterdir()):
    m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
    row=dict(run_id=d.name,mode=m['mode'],seed=m['seed'],status=r['status'],nixie=False,physical_pressure=False)
    row.update(llm_requests=None,ttft_p50_ms=None,ttft_p95_ms=None,tpot_p95_ms=None,e2e_p95_ms=None,arrival_jitter_p95_ms=None,
        llm_peak_reserved_mib=None,slo2_met=None,slo4_met=None,train_steps=None,train_samples_per_s=None,train_max_gap_ms=None,train_accuracy=None,train_peak_reserved_mib=None,
        sampled_min_free_mib=min(x['free_mib'] for x in r.get('resources',[])) if r.get('resources') else None,foreground_training_overlap_ms=None)
    if 'llm' in r:
        llm=r['llm'];rr=llm['requests'];row.update(llm_requests=len(rr),ttft_p50_ms=quantile([x['ttft_ms'] for x in rr],.5),
            ttft_p95_ms=quantile([x['ttft_ms'] for x in rr],.95),tpot_p95_ms=quantile([x['tpot_ms'] for x in rr],.95),
            e2e_p95_ms=quantile([x['e2e_ms'] for x in rr],.95),arrival_jitter_p95_ms=quantile([(x['arrival_ns']-x['scheduled_ns'])/1e6 for x in rr],.95),
            llm_peak_reserved_mib=llm['peak_reserved_bytes']/2**20,slo2_met=llm['slo_met'].get('relative_2x_calibration_p95_ms'),slo4_met=llm['slo_met'].get('relative_4x_calibration_p95_ms'))
        requests.extend(dict(run_id=d.name,mode=m['mode'],seed=m['seed'],request_id=x['request_id'],arrival_ns=x['arrival_ns'],scheduled_ns=x['scheduled_ns'],
            ttft_ms=x['ttft_ms'],tpot_ms=x['tpot_ms'],e2e_ms=x['e2e_ms'],queue_ms=x['queue_ms'],output_tokens=x['output_tokens']) for x in rr)
    if 'train' in r:
        tr=r['train'];row.update(train_steps=tr['steps'],train_samples_per_s=tr['samples_per_s'],train_max_gap_ms=tr['max_no_progress_ms'],train_accuracy=tr['test_accuracy'],train_peak_reserved_mib=tr['peak_reserved_bytes']/2**20)
    if 'llm' in r and 'train' in r:
        row['foreground_training_overlap_ms']=sum(max(0,min(x['done_ns'],tr['end_ns'])-max(x['service_start_ns'],tr['start_ns'])) for x in rr)/1e6
    rows.append(row)
assert len(rows)==13 and all(x['status']=='PASS' for x in rows)
validation=json.loads((ROOT/'real-app-validation.json').read_text());assert len(validation)==3
assert all(v['train_full_model_optimizer_state_identical'] and v['llm_all_generated_tokens_identical'] and v['checkpoint_restored'] for v in validation)
csvwrite('real_app_runs.csv',rows);csvwrite('real_app_requests.csv',requests)
comparisons=[]
for seed in (20,21,22):
    lookup={r['mode']:r for r in rows if r['seed']==seed};llm=lookup['llm-solo'];train=lookup['train-solo'];pair=lookup['pair']
    comparisons.append(dict(seed=seed,solo_ttft_p95_ms=llm['ttft_p95_ms'],pair_ttft_p95_ms=pair['ttft_p95_ms'],
        pair_over_solo_ttft_p95=pair['ttft_p95_ms']/llm['ttft_p95_ms'],solo_train_samples_s=train['train_samples_per_s'],
        pair_train_samples_s=pair['train_samples_per_s'],pair_over_solo_train_throughput=pair['train_samples_per_s']/train['train_samples_per_s'],
        pair_completed_requests=pair['llm_requests'],pair_slo2_met=pair['slo2_met'],pair_slo4_met=pair['slo4_met'],
        foreground_training_overlap_ms=pair['foreground_training_overlap_ms']))
csvwrite('real_app_comparisons.csv',comparisons)
summary=dict(status='MEASURED_NATIVE_FEASIBILITY_PILOT',runs=len(rows),calibration_runs=1,performance_runs=9,checkpoint_correctness_runs=3,
    eval_seeds=3,eval_requests_per_mode=72,training_steps_per_run=4096,comparisons=comparisons,
    min_test_accuracy=min(r['train_accuracy'] for r in rows if r['train_accuracy'] is not None),
    min_sampled_free_mib=min(r['sampled_min_free_mib'] for r in rows),
    all_generation_tokens_equal=True,all_final_model_optimizer_states_equal=True,checkpoint_resume_validated=True,
    p99_status='NOT_REPORTED_INSUFFICIENT_TAIL_SAMPLES',physical_pressure=False,nixie_real_app_support='UNMEASURED_API_COVERAGE_GATE',
    caveats=['Single small pretrained model and small MLP; pilot not representative serving or physical memory pressure.',
        'Actual external arrival timestamps include controller scheduling jitter; scheduled and actual times are both saved.',
        'Whole-run training throughput includes training after foreground completes; not a stationary interference estimate.',
        'Train-resume is correctness-only and excluded from solo-versus-pair throughput comparisons.',
        'No device trace: host service/training interval intersection does not establish simultaneous GPU kernels.'])
save('real_app_summary.json',summary)
fig,axes=plt.subplots(1,2,figsize=(9,3.8))
for c in comparisons:
    axes[0].plot(['LLM solo','Native pair'],[c['solo_ttft_p95_ms'],c['pair_ttft_p95_ms']],marker='o',label=f'seed {c["seed"]}')
    axes[1].plot(['Train solo','Native pair'],[c['solo_train_samples_s'],c['pair_train_samples_s']],marker='o',label=f'seed {c["seed"]}')
axes[0].set_ylabel('Per-run P95 TTFT (ms), 24 requests');axes[1].set_ylabel('Effective training samples/s, whole run')
axes[0].legend();fig.suptitle('Native small real-application pilot: Pythia-14m + MNIST MLP')
fig.text(.5,.01,'No Nixie, no MPS, no physical-pressure claim. Checkpoint-resume runs excluded from this performance plot.',ha='center',fontsize=8)
fig.tight_layout(rect=[0,.04,1,.94])
for ext in ('png','pdf'):fig.savefig(OUT/f'real_app_pilot.{ext}',dpi=160)
plt.close(fig)
# Choose the predeclared first clean repetition, 0 ms sleep, managed pressure.
d=next(p for p in sorted((ROOT/'runs').iterdir()) if p.name.endswith('g1clean-hybrid-cap288-sleep0-r1'))
rr=json.loads((d/'results.json').read_text());go=rr['go_monotonic_ns'];end=max(x['monotonic_ns'] for x in rr['task_results'])
events=[json.loads(x) for x in (d/'events.jsonl').read_text().splitlines()]
pids={x['pid']:x['task'] for x in rr['ready']};intervals=[];stops=[]
for e in events:
    et=e['event_type'];t=e.get('monotonic_ns');dur=e.get('duration_ns');rec=e.get('evidence',{}).get('record',{})
    if t is None:continue
    if et in ('workload_launch_resume','migration_end') and dur and (et!='migration_end' or rec.get('success')):
        lo=max(go,t-dur);hi=min(end,t)
        if hi<=lo:continue
        lane=('host_gate_task'+str(pids.get(e.get('pid'),'?'))) if et=='workload_launch_resume' else 'host_observed_migration_operation'
        intervals.append(dict(run_id=d.name,lane=lane,pid=e.get('pid'),begin_ns=lo,end_ns=hi,duration_ns=hi-lo,
            source_event=et,bytes=e.get('bytes'),source=rec.get('source'),destination=rec.get('destination'),evidence_status='MEASURED_HOST',
            device_kernel_activity='UNMEASURED',mapping_phase_duration_ns=None))
    if et=='hybrid_stop_start' and go<=t<=end:stops.append(t)
csvwrite('reclaim_timeline_intervals.csv',intervals)
fig,ax=plt.subplots(figsize=(11,4));lanes=['host_gate_task1','host_gate_task2','host_gate_task3','host_observed_migration_operation']
for y,lane in enumerate(lanes):
    ranges=[((r['begin_ns']-go)/1e9,r['duration_ns']/1e9) for r in intervals if r['lane']==lane]
    ax.broken_barh(ranges,(y-.3,.6),facecolors='#497cb5' if y<3 else '#ce8746')
for t in stops:ax.axvline((t-go)/1e9,color='gray',alpha=.15,lw=.8)
ax.set_yticks(range(4),['Task 1 host gate','Task 2 host gate','Task 3 host gate','Host migration operation'])
ax.set_xlim(0,(end-go)/1e9);ax.set_xlabel('Seconds from GO, common host monotonic clock')
ax.set_title('0 ms sleep / 288 MiB managed budget: measured host intervals')
fig.text(.5,.01,'Device activity / first kernel / map-only timing: UNMEASURED. Vertical lines: whole-group Stop begins.',ha='center',fontsize=8)
fig.tight_layout(rect=[0,.04,1,1])
for ext in ('png','pdf'):fig.savefig(OUT/f'reclaim_timeline.{ext}',dpi=160)
save('reclaim_timeline_scope.json',dict(run_id=d.name,selection='First independent clean repetition, hybrid cap288 sleep0; fixed before inspecting timeline',
    measured=['host submission blocked duration','host-observed migration operation completion duration','whole-group Stop starts'],
    unmeasured=['device kernel activity','first kernel after admission','copy-only DMA duration','map-only duration','unrelated-A causally attributable penalty'],
    warning='Intervals overlap. Do not sum phases into critical-path latency; no synthetic device timeline is drawn.'))
for name,reason in [('pressure_frontier','NOT RUN: matched real physical-capacity pressure baselines are missing'),('simple_vs_candidate','NOT RUN: G4 is INCONCLUSIVE; no G5 candidate experiment')]:
    fig,ax=plt.subplots(figsize=(8,3));ax.axis('off');ax.text(.5,.55,name,ha='center',fontsize=17);ax.text(.5,.35,reason,ha='center',fontsize=10)
    for ext in ('png','pdf'):fig.savefig(OUT/f'{name}.{ext}',dpi=120)
print(json.dumps(summary,indent=2))
