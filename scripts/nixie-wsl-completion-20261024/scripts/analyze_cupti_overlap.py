"""Audit measured kernel activity and internal progress; preserve timing limits."""
import argparse,csv,hashlib,json,statistics
from pathlib import Path
from overlap_analyze import intersections,measure

def analyze(folder):
    folder=Path(folder);meta=json.loads((folder/'metadata.json').read_text());errors=[];workers=[];collectors=[];rows=[];per=[];groups={}
    expected=2 if meta['mode']=='two-process' else 1
    if meta.get('launcher_error'):errors.append(meta['launcher_error'])
    for task in range(1,expected+1):
        path=folder/f'task{task}'
        if not (path/'result.json').exists() or not (path/'workload/result.json').exists():
            errors.append(f'Task{task}: missing collector/workload result');continue
        c=json.loads((path/'result.json').read_text());w=json.loads((path/'workload/result.json').read_text());collectors.append(c);workers.append(w)
        if c['status']!='MEASURED_CUDA_KERNEL_ACTIVITY':errors.append(f'Task{task}: {c["status"]}')
        if not c.get('numerical_workload_pass'):errors.append(f'Task{task}: numerical validation absent')
        if any(x['status'] for x in c['calls']):errors.append(f'Task{task}: CUPTI API failed')
        if c.get('callback_errors') or any(x['status'] or x['count'] for x in c['dropped_records']):errors.append(f'Task{task}: missing/error activity')
        for name,digest in c.get('script_sha256',{}).items():
            if hashlib.sha256((path/'scripts-snapshot'/name).read_bytes()).hexdigest()!=digest:errors.append('Collector source snapshot SHA mismatch')
        ks=sorted(c['kernels'],key=lambda k:k['correlationId']);ds=sorted(w['kernels'],key=lambda k:(k['round'],k['lane']))
        if len(ks)!=len(ds):errors.append(f'Task{task}: CUPTI/internal kernel count differs');continue
        if len({k['correlationId'] for k in ks})!=len(ks):errors.append('Ambiguous kernel correlation order')
        lane_stream={};offsetbounds=[];duration_deltas=[]
        for k,d in zip(ks,ds):
            # Frozen probe launches round/lane order; one launch per CUPTI correlation ID.
            group=c['pid'] if meta['mode']=='two-process' else d['lane']
            lane_stream.setdefault(d['lane'],set()).add(k['streamId'])
            groups.setdefault(group,[]).append([k['start'],k['end']])
            low=k['start']-d['begin_device_ns'];high=k['end']-d['end_device_ns'];offsetbounds.append([low,high])
            duration_delta=(k['end']-k['start'])-(d['end_device_ns']-d['begin_device_ns']);duration_deltas.append(duration_delta)
            rows.append(dict(task=task,pid=c['pid'],round=d['round'],lane=d['lane'],group=group,
                contextId=k['contextId'],streamId=k['streamId'],correlationId=k['correlationId'],
                cupti_start_ns=k['start'],cupti_end_ns=k['end'],device_begin_ns=d['begin_device_ns'],device_end_ns=d['end_device_ns'],
                duration_difference_ns=duration_delta,conditional_offset_lower_ns=low,conditional_offset_upper_ns=high))
        if any(len(v)!=1 for v in lane_stream.values()):errors.append('Lane-to-CUPTI stream mapping changed')
        if meta['mode']=='single-stream-pair' and len(set.union(*lane_stream.values()))!=1:errors.append('Negative control used multiple streams')
        if meta['mode']=='dual-stream' and len(set.union(*lane_stream.values()))!=2:errors.append('Positive control did not use two streams')
        brackets=[x for x in c['clock_brackets'] if x['status']==0]
        if len(brackets)!=64:errors.append('Incomplete clock brackets')
        phase={}
        for name in ['before','after']:
            values=[x for x in brackets if x['phase']==name]
            if values:
                tight=min(values,key=lambda x:x['host_after_ns']-x['host_before_ns'])
                phase[name]=dict(offset_lower_ns=tight['offset_lower_ns'],offset_upper_ns=tight['offset_upper_ns'],
                    bracket_width_ns=tight['host_after_ns']-tight['host_before_ns'],cupti_ns=tight['cupti_ns'])
        lo=max(x[0] for x in offsetbounds);hi=min(x[1] for x in offsetbounds)
        per.append(dict(task=task,pid=c['pid'],cupti_api=c['actual_api_version'],library_sha256=c['cupti_sha256'],
            kernel_count=len(ks),lane_streams={str(k):sorted(v) for k,v in lane_stream.items()},clock_brackets=phase,
            host_offset_observed_envelope_ns=[min(x['offset_lower_ns'] for x in brackets),max(x['offset_upper_ns'] for x in brackets)] if brackets else None,
            conditional_constant_device_to_cupti_offset_intersection_ns=[lo,hi] if lo<=hi else None,
            duration_difference_min_ns=min(duration_deltas),duration_difference_max_ns=max(duration_deltas),
            independently_verified_gpu_interpolation_error_bound_ns=None))
    device,_,_=measure(workers,meta['mode'],meta['exit_codes']);errors.extend(device['errors'])
    overlap=[]
    if len(groups)==2:
        ga,gb=groups.values();overlap=intersections(ga,gb)
    else:errors.append('Missing two CUPTI stream/PID groups')
    if meta['mode']=='single-stream-pair' and overlap:errors.append('Same-stream CUPTI intervals intersect')
    report=dict(data_status='VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES' if not errors else 'INVALID_OR_INCOMPLETE',
        backend=meta['backend'],mode=meta['mode'],errors=sorted(set(errors)),kernel_count=len(rows),
        cupti_activity_envelope_overlap_ns=sum(hi-lo for lo,hi in overlap) if not errors else None,
        cupti_activity_envelope_overlap_observed=bool(overlap) if not errors else None,
        internal_globaltimer_envelope_overlap_ns=device['candidate_envelope_overlap_ns'],
        internal_short_progress_span_overlap_ns=device['candidate_short_sample_span_overlap_ns'],
        source_pairing='Unique CUPTI correlation IDs ordered by launch, paired with frozen round/lane launch order; lane/stream consistency verified.',
        actual_simultaneous_sm_execution='UNKNOWN',cross_process_gpu_clock_error_bound_ns=None,
        cross_process_error_bounded_overlap_claim='UNKNOWN' if meta['mode']=='two-process' else 'NOT_APPLICABLE',
        timing_limits='CUPTI activity timestamps are actual profiler records on a normalized clock. Per-process host brackets bound the timestamp query offset at query instants, not GPU interpolation error. Conditional device/CUPTI offset intersections assume one constant clock offset and enclosing activity timestamps; they are consistency checks, not an independently calibrated bound. Kernel envelopes may include preemption. No SM co-residency, issue overlap, or real-application throughput claim is made.',
        performance_comparison_allowed=False,per_process=per,kernels=rows)
    (folder/'cupti-overlap.json').write_text(json.dumps(report,indent=2)+'\n')
    if rows:
        with (folder/'cupti-device-kernel-pairs.csv').open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    with (folder/'cupti-envelope-intersections.csv').open('w',newline='') as f:
        writer=csv.writer(f);writer.writerow(['start_ns','end_ns']);writer.writerows(overlap)
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path)
    r=analyze(p.parse_args().run_dir);print(json.dumps({k:v for k,v in r.items() if k not in ['kernels','per_process']}))
