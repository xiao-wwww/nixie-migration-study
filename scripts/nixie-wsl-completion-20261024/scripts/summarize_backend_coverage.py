"""Read-only positive HostMem/Storage copy coverage and measured phase bounds."""
import argparse,hashlib,json
from collections import defaultdict
from pathlib import Path
from validate_backend_order import rows,identity
p=argparse.ArgumentParser();p.add_argument('folder',type=Path);p.add_argument('--output',type=Path,required=True)
a=p.parse_args();trace=a.folder/'daemon.trace.log';events,bad=rows(trace)
groups=defaultdict(lambda:dict(operations=0,bytes=0,allocations=set(),lines=[]))
for e in events:
    if e.get('event_type')=='migration_end' and e.get('success') is True and type(e.get('bytes')) is int and e['bytes']>0:
        g=groups[e['source']+'->'+e['destination']];g['operations']+=1;g['bytes']+=e['bytes'];g['allocations'].add(identity(e));g['lines'].append(e['_line'])
bidirectional={}
for backend in ('hostmem','storage'):
    outgoing=groups['shm->'+backend]['allocations'];incoming=groups[backend+'->shm']['allocations']
    common=outgoing&incoming
    bidirectional[backend]=dict(common_allocation_identities=sorted(common),count=len(common),
        scope='Same PID/device/generation observed with successful copies in both directions across the full captured run; not every tensor or one shared residency period.')
for g in groups.values():g['allocations']=sorted(g['allocations'])
phases=[]
for path in sorted(a.folder.glob('train*.log')):
    task,bad_task=rows(path);complete=next((e for e in task if e.get('event')=='complete'),None)
    if not complete:continue
    released=next((e for e in task if e.get('event')=='first_step_released'),None)
    start=complete['start_ns'];end=complete['end_ns'];done=complete['monotonic_ns']
    phases.append(dict(job=complete['job'],pid=complete['pid'],training_start_ns=start,training_end_ns=end,completion_ns=done,
        training_interval_including_first_step_and_hold_s=(end-start)/1e9,
        steady_after_hold_release_s=(end-released['monotonic_ns'])/1e9 if released else None,
        evaluation_plus_full_hash_and_output_tail_s=(done-end)/1e9,
        separate_evaluation_duration='UNMEASURED_NO_BOUNDARY_EVENT',separate_full_hash_duration='UNMEASURED_NO_BOUNDARY_EVENT'))
validation_path=a.folder/'independent-capacity-validation.json'
validation=json.loads(validation_path.read_text()) if validation_path.exists() else {}
storage=validation.get('raw_storage_migration',{})
out=dict(run_id=a.folder.name,trace_sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),malformed=bad,
    positive_transfer_directions=dict(groups),bidirectional_backend_allocations=bidirectional,phases=phases,
    terminal=validation.get('protocol',{}).get('terminal_migration_audit',{}),
    tensor_coverage=dict(status=storage.get('status'),missing_requirements=storage.get('missing_requirements'),
        all_apps_have_some_parameter_and_required_optimizer_state_fully_bidirectional=storage.get('all_apps_have_some_parameter_and_required_optimizer_state_fully_bidirectional')),
    scope='Positive observed transfer count/traffic, not unique physical capacity or full-state migration. Evaluation/full hashing retained in e2e; unavailable internal phase boundaries are not invented.')
with a.output.open('x') as f:json.dump(out,f,indent=2);f.write('\n')
print(json.dumps(dict(run_id=out['run_id'],directions={k:{'operations':v['operations'],'bytes':v['bytes']} for k,v in groups.items()},
    bidirectional_allocations={k:v['count'] for k,v in bidirectional.items()},phases=phases,terminal=out['terminal']['status'],tensor_coverage=out['tensor_coverage'])))
