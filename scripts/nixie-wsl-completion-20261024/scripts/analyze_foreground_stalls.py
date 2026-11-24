"""Per-request host-time exposure, not causal foreground GPU stall attribution."""
import argparse,hashlib,json,math
from pathlib import Path
from validate_backend_order import rows
from analyze_switch_critical_path import analyze_folder

def union(spans,left,right):
    bounded=sorted((max(a,left),min(b,right)) for a,b in spans if max(a,left)<min(b,right))
    merged=[]
    for a,b in bounded:
        if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(merged[-1][1],b))
        else:merged.append((a,b))
    return sum(b-a for a,b in merged)

def group_absence(events,pid,observation_end):
    spans=[];opened=None;known=False
    for e in sorted(events,key=lambda e:e.get('monotonic_ns',-1)):
        if e.get('event_type')!='hybrid_active_set' or not isinstance(e.get('active_pids'),list):continue
        t=e.get('monotonic_ns')
        if type(t) is not int:continue
        known=True
        if pid not in e['active_pids'] and opened is None:opened=t
        elif pid in e['active_pids'] and opened is not None:spans.append((opened,t));opened=None
    if opened is not None:spans.append((opened,observation_end))
    return spans,known

def audit_requests(requests,events,critical):
    errors=[];out=[];seen=set()
    for r in requests:
        request=r.get('request_id');pid=r.get('pid');times=r.get('token_timestamps_ns',[])
        if request in seen:errors.append('duplicate request_id '+str(request))
        seen.add(request)
        stamps=[r.get('arrival_ns'),r.get('service_start_ns'),*times,r.get('done_ns')]
        if (len(times)!=16 or any(type(t) is not int for t in stamps) or stamps!=sorted(stamps)
                or type(pid) is not int):
            errors.append('invalid token/time identity '+str(request));continue
        arrival,service=stamps[:2];first,last=times[0],times[-1];done=r['done_ns']
        recomputed=dict(ttft_ms=(first-arrival)/1e6,tpot_ms=(last-first)/15e6,
                        queue_ms=(service-arrival)/1e6,e2e_ms=(done-arrival)/1e6)
        for key,value in recomputed.items():
            if not isinstance(r.get(key),(int,float)) or not math.isclose(r[key],value,rel_tol=1e-9,abs_tol=1e-9):
                errors.append('reported '+key+' differs '+str(request))
        absent,known=group_absence(events,pid,critical['observed_end_ns'])
        targeted=[(c['stop_ns'],c['control_observed_end_ns']) for c in critical['cycles'] if pid in c['target_pids']]
        own=[(i['start_ns'],i['end_ns']) for i in critical['intervals'] if i['stage'].startswith('copy_') and i.get('pid')==pid]
        other=[(i['start_ns'],i['end_ns']) for i in critical['intervals'] if i['stage'].startswith('copy_') and i.get('pid')!=pid]
        def phase(label,left,right):
            return dict(phase=label,start_ns=left,end_ns=right,duration_ns=right-left,
                targeted_stop_control_exposure_union_ns=union(targeted,left,right),
                absent_from_atomic_active_set_union_ns=union(absent,left,right) if known else None,
                own_copy_envelope_exposure_union_ns=union(own,left,right),
                other_pid_copy_envelope_exposure_union_ns=union(other,left,right))
        parts=[phase('queue',arrival,service),phase('service_to_first_token',service,first),
               *[phase('decode_gap_'+str(i+1),left,right) for i,(left,right) in enumerate(zip(times,times[1:]))],
               phase('final_token_to_done',last,done)]
        if sum(p['duration_ns'] for p in parts)!=done-arrival:errors.append('request phase partition mismatch '+str(request))
        out.append(dict(request_id=request,pid=pid,metrics=recomputed,phases=parts,
            ttft_phase=phase('arrival_to_first_token',arrival,first),
            active_set_observed=known,source_line=r.get('_line')))
    return dict(status='INVALID_INPUT' if errors else 'DESCRIPTIVE_ONLY',errors=errors,requests=out,
        scope='Per-request phases are disjoint; exposure columns may overlap and must not be added. Atomic-group absence and RPC-envelope intersection are observations, not GPU blocked time, SM concurrency, or causal slowdown.')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();llm=a.run_dir/'llm.log';task,bad=rows(llm);trace=a.run_dir/'daemon.trace.log'
    daemon,bad_daemon=rows(trace) if trace.exists() else ([],[])
    critical=analyze_folder(a.run_dir)
    report=audit_requests([e for e in task if e.get('event')=='request_done'],daemon,critical)
    if bad or bad_daemon:report['errors'].append('Malformed source JSON');report['status']='INVALID_INPUT'
    report.update(run_id=a.run_dir.name,source_status=critical['source_status'],
        source_analysis_status=critical['analysis_status'],source_analysis_errors=critical['errors'],
        request_completeness=critical['summary'],
        input_files=critical['input_files'],analyzer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        training_windows=critical['training_windows'],
        phase_limit='Background post-training includes evaluation/full-state hashing/output; no separate eval/hash boundary was emitted.')
    with a.output.open('x') as f:json.dump(report,f,indent=2);f.write('\n')
    print(json.dumps({k:report[k] for k in ('run_id','status','source_status','errors','request_completeness')}))
    return int(bool(report['errors'] or critical['errors']))

if __name__=='__main__':raise SystemExit(main())
