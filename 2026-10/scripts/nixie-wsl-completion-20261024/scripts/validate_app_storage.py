"""Pure evidence join: actual application storages and completed handle migration.

PASS requires every recorded parameter name in every application, and every
recorded CUDA optimizer-state name in training, to have one observed lifetime
fully covered in both GPU->SHM and SHM->GPU directions. No migration or incomplete
coverage is INCONCLUSIVE, never PASS. Input logs are not modified.
"""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import re

from validate_hybrid import validate_migration_completion

DIRECTIONS=('gpu->shm','shm->gpu')


def positive(value):return type(value) is int and value>0
def overlap(a,b,c,d):return max(a,c)<min(b,d)


def union_bytes(spans):
    total=0;end=None
    for left,right in sorted(spans):
        if end is None or left>end:total+=right-left;end=right
        elif right>end:total+=right-end;end=right
    return total


def read_log(path):
    raw=Path(path).read_bytes();records=[];errors=[]
    for line_no,line in enumerate(raw.decode('utf-8',errors='replace').splitlines(),1):
        if 'NIXIE_EVENT ' in line:payload=line.split('NIXIE_EVENT ',1)[1]
        elif line.lstrip().startswith('{'):payload=line.lstrip()
        else:continue
        try:record=json.loads(payload)
        except ValueError:
            errors.append(f'{Path(path).name}:{line_no}: malformed JSON evidence');continue
        if not isinstance(record,dict):
            errors.append(f'{Path(path).name}:{line_no}: record is not an object');continue
        records.append(record)
    return records,errors,dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())


def validate_storage_records(task_records_by_pid,daemon_events):
    """Read-only inputs: PID -> parsed records, and original-order daemon events."""
    errors=[];warnings=[];maps_by_pid={};instances_by_pid={};kinds={};completions={}
    for pid,records in task_records_by_pid.items():
        if not positive(pid):errors.append('Task PID is not a positive integer');continue
        kinds_seen={r.get('kind') for r in records if r.get('kind') in ('llm','train')}
        if len(kinds_seen)!=1:
            errors.append(f'PID {pid}: application kind missing or conflicting');continue
        kinds[pid]=next(iter(kinds_seen))
        complete=[r for r in records if r.get('event_type',r.get('event'))=='complete']
        if len(complete)!=1 or complete[0].get('success') is not True or not positive(complete[0].get('monotonic_ns')):
            errors.append(f'PID {pid}: lacks one actual successful completion');continue
        done=complete[0]['monotonic_ns'];completions[pid]=done
        if any(r.get('pid') not in (None,pid) for r in records):
            errors.append(f'PID {pid}: task records contain another PID')
        maps=[];by_identity={}
        for r in records:
            if r.get('event_type')!='allocation_map':continue
            base,size,stamp=r.get('base'),r.get('bytes'),r.get('monotonic_ns')
            identity=r.get('allocation_id')
            if (not all(positive(v) for v in (base,size,stamp)) or not isinstance(identity,str)
                    or not re.fullmatch(r'\d+<\d+>',identity) or r.get('source')!='sidecar'):
                errors.append(f'PID {pid}: invalid allocation_map');continue
            if identity in by_identity:
                previous=by_identity[identity]
                if (previous['base'],previous['bytes'])!=(base,size):
                    errors.append(f'PID {pid}: one allocation generation mapped to inconsistent ranges')
                previous['time']=min(previous['time'],stamp)
                continue
            m=dict(pid=pid,allocation_id=identity,base=base,bytes=size,time=stamp,end=done)
            maps.append(m);by_identity[identity]=m
        maps.sort(key=lambda m:m['time'])
        # Any newer overlapping generation conservatively invalidates the whole
        # old handle mapping; unaffected fragments are not assumed to survive.
        for index,m in enumerate(maps):
            for later in maps[index+1:]:
                if overlap(m['base'],m['base']+m['bytes'],later['base'],later['base']+later['bytes']):
                    m['end']=min(m['end'],later['time']);break
        maps_by_pid[pid]=maps
        active={};instances=[]
        timeline=sorted((r for r in records if positive(r.get('monotonic_ns'))),key=lambda r:r['monotonic_ns'])
        last_step=None;explicit_invalidation=False
        for r in timeline:
            event=r.get('event_type',r.get('event'));stamp=r['monotonic_ns']
            if event=='optimizer_step':last_step=stamp
            if event=='storage_invalidate':
                for item in active.values():item['end_ns']=min(item['end_ns'],stamp)
                active={};explicit_invalidation=True;continue
            if event=='checkpoint_restored' and not explicit_invalidation:
                # Old workers did not mark their del/recreate boundary. A last
                # finished optimizer step is a conservative upper validity bound.
                for item in active.values():item['end_ns']=min(item['end_ns'],last_step or item['start_ns'])
                active={};warnings.append(f'PID {pid}: checkpoint recreation lacks explicit storage invalidation; old storage observations truncated')
            if event!='storage_manifest':continue
            if stamp>done:
                errors.append(f'PID {pid}: storage manifest occurs after successful completion');continue
            if not isinstance(r.get('storages'),list):
                errors.append(f'PID {pid}: manifest has no storage list');continue
            next_active={}
            for storage in r['storages']:
                name=storage.get('name');ptr=storage.get('ptr');size=storage.get('bytes')
                if not isinstance(name,str) or not name or not positive(ptr) or not positive(size):
                    errors.append(f'PID {pid}: invalid storage manifest item');continue
                if name in next_active:
                    errors.append(f'PID {pid}: duplicate storage name within manifest');continue
                fragments=[]
                for m in maps:
                    if m['time']<=stamp<m['end'] and overlap(ptr,ptr+size,m['base'],m['base']+m['bytes']):
                        fragments.append(dict(allocation_id=m['allocation_id'],left=max(ptr,m['base']),
                            right=min(ptr+size,m['base']+m['bytes']),valid_until_ns=m['end']))
                signature=(ptr,size,tuple(sorted((f['allocation_id'],f['left'],f['right']) for f in fragments)))
                previous=active.get(name)
                if previous and previous['_signature']==signature:
                    item=previous;item['manifest_phases'].append(r.get('phase'))
                else:
                    if previous:previous['end_ns']=min(previous['end_ns'],stamp)
                    item=dict(name=name,ptr=ptr,bytes=size,start_ns=stamp,end_ns=done,
                              manifest_phases=[r.get('phase')],fragments=fragments,
                              _signature=signature,_coverage={d:[] for d in DIRECTIONS},
                              matched_migrations=[])
                    instances.append(item)
                next_active[name]=item
            for name,item in active.items():
                if name not in next_active:item['end_ns']=min(item['end_ns'],stamp)
            active=next_active;explicit_invalidation=False
        instances_by_pid[pid]=instances

    migration_check=validate_migration_completion(daemon_events)
    errors.extend(migration_check['errors'])
    pending={};paired=[]
    for r in daemon_events:
        kind=r.get('event_type')
        if kind not in ('migration_start','migration_end','migration_cancelled'):continue
        if 'gpu' not in (r.get('source'),r.get('destination')):continue
        key=(r.get('pid'),str(r.get('allocation_id')),r.get('source'),r.get('destination'))
        if kind=='migration_start':pending[key]=r;continue
        start=pending.pop(key,None)
        if kind!='migration_end' or start is None or r.get('success') is not True or not positive(r.get('bytes')):continue
        paired.append((start,r))
    attributed_operations=set();unknown_partial=[]
    for op_index,(start,end) in enumerate(paired):
        pid=end.get('pid');identity=end.get('allocation_id');direction=str(end.get('source'))+'->'+str(end.get('destination'))
        if direction not in DIRECTIONS or pid not in maps_by_pid:continue
        begin_ns=start.get('monotonic_ns');end_ns=end.get('monotonic_ns')
        if not positive(begin_ns) or not positive(end_ns):continue
        mappings=[m for m in maps_by_pid[pid] if m['allocation_id']==identity and m['time']<=begin_ns and end_ns<=m['end']]
        if len(mappings)!=1:continue
        m=mappings[0]
        if end['bytes']>m['bytes']:
            errors.append(f'PID {pid}: migration bytes exceed mapped allocation size');continue
        if end['bytes']<m['bytes']:
            unknown_partial.append(dict(pid=pid,allocation_id=identity,direction=direction,
                start_ns=begin_ns,end_ns=end_ns,transfer_bytes=end['bytes'],allocation_bytes=m['bytes'],
                reason='Transfer offset is absent; a positive partial-handle copy does not prove which tensor bytes moved'))
            continue
        for item in instances_by_pid[pid]:
            if not(item['start_ns']<=begin_ns<=end_ns<=item['end_ns']):continue
            for fragment in item['fragments']:
                if fragment['allocation_id']!=identity or end_ns>fragment['valid_until_ns']:continue
                left,right=fragment['left'],fragment['right']
                item['_coverage'][direction].append((left-item['ptr'],right-item['ptr']))
                item['matched_migrations'].append(dict(allocation_id=identity,direction=direction,
                    start_ns=begin_ns,end_ns=end_ns,full_handle_transfer_bytes=end['bytes'],
                    covered_storage_offset=left-item['ptr'],covered_storage_bytes=right-left,
                    whole_storage_in_this_transfer=(right-left==item['bytes'])))
                attributed_operations.add(op_index)
    per_pid={};missing=[]
    for pid,kind in sorted(kinds.items()):
        names=collections.defaultdict(list);output_instances=[]
        for index,item in enumerate(instances_by_pid.get(pid,[])):
            coverage={d:dict(unique_storage_bytes_covered=union_bytes(item['_coverage'][d]),
                            whole_storage_covered=union_bytes(item['_coverage'][d])==item['bytes']) for d in DIRECTIONS}
            full_both=all(c['whole_storage_covered'] for c in coverage.values())
            row={k:v for k,v in item.items() if not k.startswith('_')}
            row.update(instance=index,coverage=coverage,full_storage_bidirectional=full_both,
                       mapped_storage_bytes=union_bytes((f['left'],f['right']) for f in item['fragments']))
            output_instances.append(row);names[item['name']].append(row)
        required={category:sorted(name for name in names if name.startswith(prefix))
                  for category,prefix in [('parameters','parameter.'),('optimizer','optimizer.')]}
        category_checks={}
        for category in ('parameters','optimizer'):
            mandatory=category=='parameters' or kind=='train'
            covered=[name for name in required[category] if any(i['full_storage_bidirectional'] for i in names[name])]
            uncovered=sorted(set(required[category])-set(covered))
            passed=bool(required[category]) and not uncovered
            category_checks[category]=dict(required=mandatory,names=required[category],
                fully_bidirectional_names=covered,unproven_names=uncovered,
                any_recorded_name_fully_bidirectional=bool(covered),
                all_recorded_names_fully_bidirectional=passed)
            if mandatory and not passed:missing.append(f'PID {pid} ({kind}): {category} lack complete observed bidirectional storage coverage')
        per_pid[str(pid)]=dict(kind=kind,completion_ns=completions.get(pid),allocation_maps=len(maps_by_pid.get(pid,[])),
                              requirements=category_checks,storage_instances=output_instances)
    if not kinds:missing.append('No identified application storage evidence')
    if not paired:missing.append('No positive successful paired GPU migration')
    status='FAIL' if errors else 'INCONCLUSIVE' if missing else 'PASS'
    return dict(status=status,schema='application-storage-migration-v1',errors=sorted(set(errors)),
        missing_requirements=missing,warnings=sorted(set(warnings)),applications=per_pid,
        matched_positive_gpu_migration_pairs=len(paired),state_attributed_operations=len(attributed_operations),
        state_attributed_full_handle_transfer_bytes=sum(paired[i][1]['bytes'] for i in attributed_operations),
        all_apps_have_some_parameter_and_required_optimizer_state_fully_bidirectional=(
            bool(per_pid) and all(all(category['any_recorded_name_fully_bidirectional']
                for category in app['requirements'].values() if category['required']) for app in per_pid.values())),
        partial_handle_transfers_without_offset=unknown_partial,
        migration_pair_validation=migration_check,
        coverage_rule='Every recorded model parameter name, plus every recorded CUDA optimizer-state name for training, needs one valid observed storage lifetime whose entire byte range was covered in both directions. Fragments from different lifetimes are never combined.',
        limitations=['No claim of full KV-cache, gradients, buffers, CPU optimizer state or arbitrary application-state coverage.',
                     'Tensor suballocation lifetime relies on the instrumented worker manifest/invalidation protocol; allocator maps alone cannot detect same-handle suballocation reuse.',
                     'New overlapping allocation generations conservatively invalidate old mappings. A partial-handle transfer without byte offset establishes no specific tensor-byte coverage.',
                     'This report proves recorded address/range attribution only; numerical correctness, cuBLAS interception and quiescence protocol are validated separately.'])


def validate_folder(folder,task_logs=None):
    folder=Path(folder);names=task_logs or ('llm.log','train.log')
    paths=[folder/x for x in names if (folder/x).exists()]
    task_records={};errors=[f'Missing requested application log: {name}' for name in names if not (folder/name).exists()];receipts=[]
    for path in paths:
        records,err,receipt=read_log(path);errors.extend(err);receipts.append(receipt)
        pids={r.get('pid') for r in records if r.get('event_type',r.get('event'))=='storage_manifest' and positive(r.get('pid'))}
        if len(pids)!=1:
            errors.append(f'{path.name}: expected one application manifest PID');continue
        pid=next(iter(pids))
        if pid in task_records:errors.append(f'Duplicate application PID across task files: {pid}')
        task_records[pid]=records
    daemon=folder/'daemon.trace.log'
    if daemon.exists():
        events,err,receipt=read_log(daemon);errors.extend(err);receipts.append(receipt)
    else:events=[]
    result=validate_storage_records(task_records,events)
    if errors:result.update(status='FAIL',errors=sorted(set(result['errors']+errors)))
    result['input_files']=receipts
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run_dir',type=Path)
    p.add_argument('--task-log',action='append');p.add_argument('--output',type=Path)
    a=p.parse_args();result=validate_folder(a.run_dir,a.task_log);payload=json.dumps(result,indent=2)+'\n'
    if a.output:
        with a.output.open('x') as out:out.write(payload)
    print(payload,end='');return {'PASS':0,'FAIL':1,'INCONCLUSIVE':2}[result['status']]


if __name__=='__main__':raise SystemExit(main())
