"""Plan-specified interval intersection/union ratio; CPU-only, raw clock semantics."""
import csv,hashlib,json,time
from pathlib import Path
from overlap_analyze import merged

base=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
folder=base/'overlap-analysis/final';folder.mkdir(parents=True,exist_ok=False);rows=[]
for p in sorted((base/'cupti-runs').glob('*/payload/cupti-overlap.json')):
    r=json.loads(p.read_text());ranges=[[k['cupti_start_ns'],k['cupti_end_ns']] for k in r['kernels']]
    union=sum(b-a for a,b in merged(ranges));intersection=r['cupti_activity_envelope_overlap_ns']
    status='UNKNOWN' if r['mode']=='two-process' and intersection else ('VERIFIED_SAME_PROCESS_INTERVAL_OVERLAP' if intersection else 'NOT_OBSERVED')
    rows.append(dict(run_id=p.parent.parent.name,backend=r['backend'],mode=r['mode'],tool='CUPTI13.3.75/API130301',
        trace_status='MEASURED',data_status=r['data_status'],kernel_count=r['kernel_count'],
        window_first_kernel_start_ns=min(a for a,b in ranges),window_last_kernel_end_ns=max(b for a,b in ranges),
        raw_activity_intersection_ns=intersection,raw_any_group_activity_union_ns=union,
        raw_interval_overlap_ratio=intersection/union if union else None,overlap_status=status,
        cross_process_error_bound_ns=None,sm_simultaneous_execution='UNKNOWN',
        internal_envelope_intersection_ns=r['internal_globaltimer_envelope_overlap_ns'],
        internal_short_progress_span_intersection_ns=r['internal_short_progress_span_overlap_ns'],
        original_report_sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
with (folder/'device_overlap.csv').open('w',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
record=dict(timestamp_ns=time.time_ns(),gpu_actions=False,definitions={
    'ratio':'Duration of intersection of the two lane/PID groups divided by duration of union of either group, in the recorded CUPTI timestamp domain.',
    'timing':'Kernel activity envelope includes possible preemption; this is not SM busy time. Profiling is a separate cohort from performance measurements.',
    'cross_process':'Nominal raw ratios only; no independently bounded GPU clock interpolation error was established. Positive cross-process intervals remain UNKNOWN under plan 4.2.',
    'zero':'NOT_OBSERVED in the recorded trace, not a proof of architectural absence.',
    'control':'Same-process two-stream positive control verifies collector sensitivity to kernel interval overlap, not SM co-residency.'},rows=rows)
(folder/'device_overlap.json').write_text(json.dumps(record,indent=2)+'\n')
print(json.dumps(dict(runs=len(rows),file=str(folder/'device_overlap.csv'))))
