"""Analyze actual CUDA kernel intervals from the separate profiler cohort.

Only Chrome `kernel` activities count. CPU launch/Enable ranges and CUDA memcpy
ranges never count as kernels. Cross-process comparison requires each export's
explicit baseTimeNanoseconds and plausible Unix wall-clock anchors. Missing
CUDA activity, unavailable CUPTI, or ambiguous clock alignment yields UNMEASURED.
Profiler clock calibration uncertainty is reported, not assumed to be zero.
"""
import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path


def write_csv(path,rows,fields):
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)


def json_records(path):
    out=[]
    for line in path.read_text(errors='replace').splitlines():
        if line.startswith('{'):
            try:out.append(json.loads(line))
            except json.JSONDecodeError:pass
    return out


def union(intervals):
    combined=[]
    for begin,end in sorted(intervals):
        if not combined or begin>combined[-1][1]:combined.append([begin,end])
        else:combined[-1][1]=max(combined[-1][1],end)
    return combined


def sweep(intervals):
    points=[]
    for (device,pid),ranges in intervals.items():
        for begin,end in union(ranges):
            points.append((begin,1,device,pid));points.append((end,-1,device,pid))
    active={};last=None;overlap=[];busy=0;peak=0
    # Ends precede starts at the same timestamp; touching intervals do not overlap.
    for now,kind,device,pid in sorted(points,key=lambda p:(p[0],p[1])):
        if last is not None and now>last:
            for dev,pids in active.items():
                if pids:
                    busy+=now-last
                if len(pids)>1:
                    overlap.append(dict(device=dev,begin_unix_ns=last,end_unix_ns=now,
                        duration_ns=now-last,pids=','.join(str(p) for p in sorted(pids))))
                peak=max(peak,len(pids))
        active.setdefault(device,set())
        if kind==1:active[device].add(pid)
        else:active[device].discard(pid)
        last=now
    return overlap,busy,peak


def analyze(folder):
    folder=Path(folder)
    meta=json.loads((folder/'metadata.json').read_text())
    errors=[];rows=[];ranges={};clocks=[]
    for task in meta['task_ids']:
        trace_path=folder/f'task{task}.trace.json'
        records=json_records(folder/f'task{task}.log')
        starts=[r for r in records if r.get('event_type')=='profiler_start']
        ends=[r for r in records if r.get('event_type')=='profiler_export']
        if not trace_path.exists() or not starts or not ends:
            errors.append(f'Task {task}: missing trace or profiler start/export wall-clock anchor')
            continue
        trace=json.loads(trace_path.read_text(),parse_float=Decimal)
        base=trace.get('baseTimeNanoseconds')
        if not isinstance(base,int):
            errors.append(f'Task {task}: no explicit integer baseTimeNanoseconds; common device timeline unproven')
            continue
        if trace.get('displayTimeUnit') not in (None,'ms','us','ns'):
            errors.append(f'Task {task}: unsupported displayTimeUnit')
            continue
        # Chrome trace ts/dur are microseconds regardless of displayTimeUnit.
        pid=starts[-1]['pid'];count=0
        lo=starts[-1]['wall_time_ns']-100_000_000
        hi=ends[-1]['wall_time_ns']+100_000_000
        for event in trace.get('traceEvents',[]):
            if event.get('ph')!='X' or event.get('cat') not in ('kernel','cuda_kernel'):
                continue
            args=event.get('args',{})
            if 'device' not in args or 'ts' not in event or 'dur' not in event:
                errors.append(f'Task {task}: kernel lacks device/timestamp/duration')
                continue
            begin=base+int(Decimal(event['ts'])*1000)
            duration=int(Decimal(event['dur'])*1000)
            end=begin+duration
            if duration<=0:continue
            if not lo<=begin<=end<=hi:
                errors.append(f'Task {task}: explicit profiler clock does not match workload wall-clock anchors')
                continue
            device=int(args['device'])
            rows.append(dict(task=task,pid=pid,device=device,context=args.get('context'),
                stream=args.get('stream'),begin_unix_ns=begin,end_unix_ns=end,duration_ns=duration,
                kernel=event.get('name'),trace_file=trace_path.name))
            ranges.setdefault((device,pid),[]).append((begin,end));count+=1
        clocks.append(dict(task=task,pid=pid,base_time_nanoseconds=base,cuda_kernel_records=count,
            wall_anchor_start_ns=starts[-1]['wall_time_ns'],wall_anchor_end_ns=ends[-1]['wall_time_ns']))
        if count==0:
            errors.append(f'Task {task}: zero actual CUDA kernel activities (CUPTI may be unavailable)')
    intervals,busy,peak=sweep(ranges)
    overlap_ns=sum(r['duration_ns'] for r in intervals)
    nominal_alignment_ok=not errors
    # Independent profiler instances can apply different CUPTI/host clock
    # calibrations. A common Unix offset and loose wall anchors establish only
    # nominal alignment, not a bound below the short kernel durations. Preserve
    # candidate intersections without asserting actual cross-process overlap.
    errors.append('No independent upper bound on cross-process CUPTI/host clock calibration error was established')
    report=dict(status='UNMEASURED',errors=sorted(set(errors)),
        source='Separate instrumented torch.profiler CPU+CUDA Chrome traces',
        time_alignment='Nominal explicit baseTimeNanoseconds plus Chrome activity timestamps, checked against Unix wall anchors; cross-process device calibration error remains unbounded',
        nominal_time_alignment_valid=nominal_alignment_ok,
        clock_calibration_uncertainty_ns=None,
        clock_calibration_limit='Profiler-exported clock calibration is used; cross-process calibration uncertainty was not independently measured',
        cuda_kernel_records=len(rows),per_process_clocks=clocks,
        candidate_device_busy_union_ns=busy if nominal_alignment_ok else None,
        candidate_cross_pid_kernel_overlap_ns=overlap_ns if nominal_alignment_ok else None,
        candidate_cross_pid_kernel_overlap_fraction=overlap_ns/busy if busy and nominal_alignment_ok else None,
        candidate_max_active_device_pids=peak if nominal_alignment_ok else None,
        cross_pid_kernel_overlap_ns=None,device_overlap_observed=None,
        interpretation='Per-process kernel activity is retained. Candidate intersections on nominal clocks cannot establish or exclude cross-process device overlap without a calibration-error bound; CPU permission overlap is a separate result',
        performance_comparison_allowed=False,
        instrumentation_limit='Do not compare profiled timings directly with uninstrumented benchmark makespans')
    (folder/'device-overlap.json').write_text(json.dumps(report,indent=2)+'\n')
    write_csv(folder/'device-kernels.csv',rows,['task','pid','device','context','stream','begin_unix_ns','end_unix_ns','duration_ns','kernel','trace_file'])
    write_csv(folder/'device-overlap-intervals.csv',intervals,['device','begin_unix_ns','end_unix_ns','duration_ns','pids'])
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path)
    a=p.parse_args();print(json.dumps(analyze(a.run_dir)))
