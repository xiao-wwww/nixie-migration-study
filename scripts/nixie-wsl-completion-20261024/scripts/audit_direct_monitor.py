"""Read-only direct-monitor latency/failure evidence. Never rejudge source runs."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics


def distribution(values):
    if not values:return dict(count=0)
    ordered=sorted(values)
    def percentile(p):
        position=(len(ordered)-1)*p;lo=int(position);hi=min(lo+1,len(ordered)-1)
        return ordered[lo]+(ordered[hi]-ordered[lo])*(position-lo)
    return dict(count=len(values),min_ns=min(values),median_ns=statistics.median(values),
                p95_ns=percentile(.95),p99_ns=percentile(.99),max_ns=max(values))


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('run',type=Path)
    parser.add_argument('monitor',type=Path);parser.add_argument('--output',type=Path,required=True);a=parser.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    result=json.loads((a.run/'results.json').read_text())
    rows=[json.loads(x) for x in (a.monitor/'monitor-queries.jsonl').read_text().splitlines()]
    samples=[r['observation']['monitor'] for r in rows if r['success']]
    failures=[r for r in rows if not r['success']]
    phases_path=a.monitor/'persistent-probe/persistent-probe-stages.jsonl'
    phases=[];phase_parse_errors=[]
    if phases_path.exists():
        for i,line in enumerate(phases_path.read_text().splitlines(),1):
            try:phases.append(json.loads(line))
            except ValueError:phase_parse_errors.append(dict(line=i,raw=line))
    phase_diagnosis=[]
    for failure in failures:
        receipt=failure.get('receipt') or {};request=receipt.get('request') or {}
        if not request and isinstance(receipt.get('monitor'),dict):
            request={k:receipt['monitor'].get(k) for k in ('session','seq','nonce','kind')}
        observed=[p for p in phases if p.get('seq')==request.get('seq') and p.get('nonce')==request.get('nonce')]
        post_receive_ns=(failure['end_ns']-receipt['monitor']['parent_end_ns']) if isinstance(receipt.get('monitor'),dict) else None
        phase_diagnosis.append(dict(request=request or None,matching_phases=observed,
            parent_receive_to_wrapper_error_ns=post_receive_ns,
            conclusion='Last observed stage is evidence of entry/completion only; absence of a later stage cannot distinguish API blocking from process descheduling.' if observed else 'UNKNOWN_STAGE: no per-stage evidence for this failed request.'))
    pending={};intervals=[];unmatched=[]
    for phase in phases:
        if phase.get('event')!='nvml_stage':continue
        key=(phase.get('session'),phase.get('seq'),phase.get('nonce'),phase.get('stage'))
        if phase.get('phase')=='begin':
            if key in pending:unmatched.append(dict(reason='duplicate_begin',event=pending[key]))
            pending[key]=phase
        elif phase.get('phase')=='end':
            begin=pending.pop(key,None)
            if begin is None:unmatched.append(dict(reason='end_without_begin',event=phase))
            elif phase['monotonic_ns']<begin['monotonic_ns']:unmatched.append(dict(reason='reversed_time',begin=begin,end=phase))
            else:intervals.append(dict(stage=phase['stage'],seq=phase['seq'],nonce=phase['nonce'],
                start_ns=begin['monotonic_ns'],end_ns=phase['monotonic_ns'],
                duration_ns=phase['monotonic_ns']-begin['monotonic_ns'],nvml_result=phase.get('nvml_result'),status=phase.get('status')))
    unmatched += [dict(reason='begin_without_end',event=x) for x in pending.values()]
    stage_distributions={stage:distribution([x['duration_ns'] for x in intervals if x['stage']==stage]) for stage in sorted({x['stage'] for x in intervals})}
    receipts=[]
    paths=[a.run/'results.json',a.run/'metadata.json',a.monitor/'monitor-identity.json',a.monitor/'monitor-queries.jsonl',
           phases_path,a.monitor/'persistent-probe/persistent-probe-receipts.jsonl',a.monitor/'summary.json']
    for path in paths:
        if path.exists():
            raw=path.read_bytes();receipts.append(dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw)))
    summary=dict(schema='direct-monitor-independent-audit-v1',run_id=a.run.name,monitor_dir=str(a.monitor),
        source_status=result['status'],source_errors=result['errors'],source_exit_codes=result['exit_codes'],
        source_receipts=receipts,resource_observations=len(rows),successful_observations=len(samples),failed_observations=len(failures),
        total_query=distribution([s['parent_duration_ns'] for s in samples]),
        child_request=distribution([s['query_end_ns']-s['query_start_ns'] for s in samples]),
        memory_api=distribution([s['memory_query_end_ns']-s['memory_query_start_ns'] for s in samples]),
        parent_begin_to_child_request=distribution([s['query_start_ns']-s['parent_start_ns'] for s in samples]),
        child_request_end_to_parent_end=distribution([s['parent_end_ns']-s['query_end_ns'] for s in samples]),
        memory_start_to_parent_response_age=distribution([s['parent_end_ns']-s['memory_query_start_ns'] for s in samples]),
        ram_start_to_wrapper_end_age=distribution([r['end_ns']-r['observation']['monitor']['ram_query_start_ns'] for r in rows if r['success']]),
        successful_query_over_3s=sum(s['parent_duration_ns']>3_000_000_000 for s in samples),
        min_accepted_gpu_free_bytes=min((s['free_bytes'] for s in samples),default=None),
        min_accepted_ram_available_bytes=min((r['observation']['mem_available_bytes'] for r in rows if r['success']),default=None),
        failures=failures,phase_diagnosis=phase_diagnosis,phase_parse_errors=phase_parse_errors,
        stage_distributions=stage_distributions,unmatched_stages=unmatched,
        longest_stage_intervals=sorted(intervals,key=lambda x:x['duration_ns'],reverse=True)[:20],
        interpretation='Latency distributions exclude failed requests but their count and raw receipts are retained separately. No causal identification of an uninstrumented stalled phase. No old FAIL reclassification.')
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:summary[k] for k in ['source_status','resource_observations','successful_observations','failed_observations','total_query','memory_api','successful_query_over_3s']}))


if __name__=='__main__':main()
