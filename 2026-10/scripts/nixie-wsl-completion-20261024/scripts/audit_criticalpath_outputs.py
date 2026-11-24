"""Independent arithmetic/source checks of derived host critical-path reports."""
import argparse,hashlib,json
from pathlib import Path
from validate_backend_order import rows
p=argparse.ArgumentParser();p.add_argument('analysis_root',type=Path);p.add_argument('--output',type=Path,required=True)
a=p.parse_args();reports=[]
for folder in sorted(a.analysis_root.iterdir()):
    f=folder/'critical-path.json'
    if not f.exists():continue
    r=json.loads(f.read_text());errors=[]
    for receipt in r['input_files']:
        q=Path(receipt['path'])
        if hashlib.sha256(q.read_bytes()).hexdigest()!=receipt['sha256']:errors.append('Changed raw input: '+str(q))
    result_path=next((Path(i['path']) for i in r['input_files'] if Path(i['path']).name=='results.json'),None)
    if result_path and json.loads(result_path.read_text())['status']!=r['source_status']:errors.append('Source status changed')
    for c in r['cycles']:
        parts=c['stage_partition'];total=sum(z['duration_ns'] for z in parts)
        if total!=c['control_observed_ns']:errors.append('Partition duration differs cycle '+str(c['cycle']))
        if total!=sum(c['stage_partition_ns'].values()):errors.append('Aggregated partitions double-count cycle '+str(c['cycle']))
        if any(z['duration_ns']!=z['end_ns']-z['start_ns'] or z['duration_ns']<0 for z in parts):errors.append('Invalid atomic duration')
        if any(left['end_ns']!=right['start_ns'] for left,right in zip(parts,parts[1:])):errors.append('Non-contiguous stage partition')
        if parts and (parts[0]['start_ns']!=c['stop_ns'] or parts[-1]['end_ns']!=c['control_observed_end_ns']):errors.append('Partition bounds differ')
        if c['primary_eligible']!=(c['phase']=='steady_training'):errors.append('Primary includes initialization/teardown')
    for interval in r['intervals']:
        if interval['stage']=='unsubmitted_transfer_cancellation':
            if interval['start_ns']!=interval['end_ns'] or interval.get('bytes',0)!=0:errors.append('Unsubmitted cancellation got copy extent')
    trace=next((Path(i['path']) for i in r['input_files'] if Path(i['path']).name=='daemon.trace.log'),None)
    actual_bytes=None
    if trace:
        events,bad=rows(trace)
        actual_bytes=sum(e['bytes'] for e in events if e.get('event_type')=='migration_end' and e.get('success') is True and type(e.get('bytes')) is int and e['bytes']>0)
        if actual_bytes!=r['summary']['copied_bytes']:errors.append('Successful bytes differ from raw daemon ends')
    reports.append(dict(run_id=r['run_id'],audit_status='FAIL' if errors else 'PASS_ARITHMETIC_AND_SOURCE',
        source_status=r['source_status'],analysis_status=r['analysis_status'],errors=errors,
        cycle_count=len(r['cycles']),summary=r['summary'],raw_successful_migration_bytes=actual_bytes,
        report_sha256=hashlib.sha256(f.read_bytes()).hexdigest()))
out=dict(status='FAIL' if any(r['errors'] for r in reports) else 'PASS_ARITHMETIC_AND_SOURCE',runs=reports,
    scope='Checks source hashes/status, positive bytes and additive exclusive host-time partitions. Does not make host envelopes into causal device critical paths or retire failed runs.')
with a.output.open('x') as f:json.dump(out,f,indent=2);f.write('\n')
print(json.dumps(out));raise SystemExit(out['status']=='FAIL')
