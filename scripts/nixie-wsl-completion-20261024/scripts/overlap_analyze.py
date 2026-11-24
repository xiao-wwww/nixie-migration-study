"""Conservative analysis: envelope overlap is never SM concurrency proof.

Even overlapping adjacent-sample spans shorter than 5 us can contain unobserved
preemption. No scheduler minimum timeslice is assumed. Such spans are candidate
progress, not proven activity intervals. Invalid/missing data yields UNKNOWN.
"""
import argparse
import csv
import json
from pathlib import Path


def merged(intervals):
    output=[]
    for begin,end in sorted(intervals):
        if not output or begin>output[-1][1]:output.append([begin,end])
        else:output[-1][1]=max(output[-1][1],end)
    return output


def intersections(a,b):
    a=merged(a);b=merged(b);i=j=0;out=[]
    while i<len(a) and j<len(b):
        lo=max(a[i][0],b[j][0]);hi=min(a[i][1],b[j][1])
        if hi>lo:out.append([lo,hi])
        if a[i][1]<b[j][1]:i+=1
        else:j+=1
    return out


def measure(results, mode, exit_codes):
    errors=[];kernels=[];identities=set();source_hashes=set();rows=[];groups={}
    if not exit_codes or any(v!=0 for v in exit_codes.values()):errors.append('Missing or nonzero worker exit status')
    expected_workers=2 if mode=='two-process' else 1
    if len(results)!=expected_workers:errors.append('Missing expected worker result')
    for result in results:
        if result.get('status')!='PASS':errors.append('Worker result not PASS');continue
        metadata=result['metadata'];identities.add(metadata['gpu_uuid_bytes'])
        source_hashes.add(metadata['compiler']['source_sha256'])
        if metadata['compiler'].get('target')!='sm_120' or metadata['compiler'].get('jit_ptx') is not False:
            errors.append('Native sm_120 cubin identity not established')
        expected=metadata['rounds']*(1 if mode=='two-process' else 2)
        if len(result['kernels'])!=expected:errors.append('Wrong kernel count')
        for kernel in result['kernels']:
            k=dict(kernel);samples=k.pop('samples');begin=k['begin_device_ns'];end=k['end_device_ns']
            if not 0<begin<end:errors.append('Nonpositive or reversed device interval')
            if k.get('sample_capacity_exhausted'):errors.append('Sample capacity exhausted')
            if k.get('checksum_validated') is not True:errors.append('Arithmetic checksum was not validated')
            if len(samples)!=k['sample_count'] or len(samples)<2:errors.append('Missing samples')
            if any(not begin<=s[0]<=end for s in samples):errors.append('Samples outside kernel envelope')
            if any(x[0]>y[0] for x,y in zip(samples,samples[1:])):errors.append('Nonmonotonic globaltimer')
            group=k['pid'] if mode=='two-process' else k['lane']
            gaps=[y[0]-x[0] for x,y in zip(samples,samples[1:])]
            positive=sorted(g for g in gaps if g>0)
            k.update(group=group,sm_ids=sorted({s[1] for s in samples}),
                sample_gap_min_ns=min(positive) if positive else None,
                sample_gap_p50_ns=positive[len(positive)//2] if positive else None,
                sample_gap_p95_ns=positive[int(len(positive)*.95)] if positive else None,
                sample_gap_max_ns=max(positive) if positive else None)
            kernels.append(k)
            groupdata=groups.setdefault(group,dict(envelopes=[],short_gaps=[],samples=[]))
            groupdata['envelopes'].append([begin,end]);groupdata['samples'].extend(s[0] for s in samples)
            for x,y in zip(samples,samples[1:]):
                if 0<y[0]-x[0]<=5000:groupdata['short_gaps'].append([x[0],y[0]])
            rows.append({key:k[key] for key in ('task','pid','round','lane','begin_device_ns','end_device_ns','sample_count','sample_gap_min_ns','sample_gap_p50_ns','sample_gap_p95_ns','sample_gap_max_ns')})
    if len(identities)!=1:errors.append('Same physical GPU UUID not established')
    if len(source_hashes)!=1:errors.append('Probe source identity mismatch')
    if len(groups)!=2:errors.append('Two distinct lane/PID groups not established')
    enveloped=[];sampled=[];switches=None
    if len(groups)==2:
        a,b=groups.values();enveloped=intersections(a['envelopes'],b['envelopes'])
        sampled=intersections(a['short_gaps'],b['short_gaps'])
        ordered=sorted((timestamp,group) for group,data in groups.items() for timestamp in data['samples'])
        switches=sum(x[1]!=y[1] for x,y in zip(ordered,ordered[1:]))
    envelope_ns=sum(hi-lo for lo,hi in enveloped)
    if mode=='single-stream-pair' and envelope_ns:errors.append('Single-stream negative control has intersecting kernel envelopes')
    return dict(data_status='VALID_DEVICE_DIAGNOSTIC' if not errors else 'INVALID_OR_INCOMPLETE',
        errors=sorted(set(errors)),mode=mode,gpu_uuid_bytes=list(identities),kernel_count=len(kernels),
        total_samples=sum(k['sample_count'] for k in kernels),groups=len(groups),
        candidate_envelope_overlap_ns=envelope_ns if not errors else None,
        candidate_short_sample_span_overlap_ns=sum(hi-lo for lo,hi in sampled) if not errors else None,
        sample_span_threshold_ns=5000,candidate_progress_group_switches=switches if not errors else None,
        envelope_overlap_observed=bool(envelope_ns) if not errors else None,
        actual_simultaneous_sm_execution='UNKNOWN',gpu_kernel_activity_profiler_status='UNMEASURED',
        limitation='Globaltimer/SMID samples show this probe executed on the device. Kernel envelopes and short adjacent-sample spans may include preemption; no lower bound on context switching or cross-SM timer skew has been established. Neither intersection nor nonintersection proves or excludes simultaneous SM execution.',
        sm_utilization_claim_allowed=False,application_overlap_claim_allowed=False,
        performance_comparison_allowed=False,kernels=kernels),rows,enveloped


def analyze(folder):
    folder=Path(folder);metadata=json.loads((folder/'metadata.json').read_text());results=[]
    for path in sorted(folder.glob('task*/result.json')):results.append(json.loads(path.read_text()))
    report,rows,envelopes=measure(results,metadata['mode'],metadata['exit_codes'])
    report['backend']=metadata['backend'];report['launcher_error']=metadata.get('launcher_error')
    if report['launcher_error']:
        report['errors'].append('Launcher reported an error');report['data_status']='INVALID_OR_INCOMPLETE'
    (folder/'device-overlap.json').write_text(json.dumps(report,indent=2)+'\n')
    if rows:
        with (folder/'device-kernels.csv').open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    with (folder/'candidate-envelope-intersections.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['begin_device_ns','end_device_ns']);w.writerows(envelopes)
    return {key:value for key,value in report.items() if key!='kernels'}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path)
    print(json.dumps(analyze(p.parse_args().run_dir)))
