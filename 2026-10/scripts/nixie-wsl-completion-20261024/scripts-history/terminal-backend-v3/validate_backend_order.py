"""Independent CPU evidence checker for SHM production/publication/consumption.

Only explicit reservation IDs, allocation generations, successful producer ends,
ready publication and actual-consumer acquire events can establish strict PASS.
Old start/end-only logs are observationally insufficient and remain UNMEASURED.
No original trace/report is changed. Cancellation is never a successful copy.
"""
import argparse,hashlib,json,re
from collections import Counter,defaultdict
from pathlib import Path

SHM_EVENTS={'shm_reserve','shm_ready_publish','shm_ready_acquire'}
MIGRATION_EVENTS={'migration_start','migration_end','migration_cancelled'}
AUXILIARY_EVENTS={'migration_process_exit_cancelled','migration_response_failure','gpu_space_token','migration_workers_drained'}
BACKENDS={'hostmem','storage'}

def identity(e):
    if type(e.get('pid')) is not int or type(e.get('device')) is not int:return None
    allocation=e.get('allocation_id')
    if not isinstance(allocation,str) or not re.fullmatch(r'\d+<\d+>',allocation):return None
    return (e['pid'],e['device'],allocation)

def rows(path):
    result=[];malformed=[]
    for lineno,line in enumerate(Path(path).read_text(errors='replace').splitlines(),1):
        if 'NIXIE_EVENT ' in line:line=line.split('NIXIE_EVENT ',1)[1]
        elif not line.lstrip().startswith('{'):continue
        try:item=json.loads(line)
        except ValueError:malformed.append(lineno);continue
        if isinstance(item,dict):item['_line']=lineno;result.append(item)
    return result,malformed

def audit(events,initial=None):
    selected=[dict(e,_audit_index=i) for i,e in enumerate(events) if e.get('event_type') in SHM_EVENTS|MIGRATION_EVENTS]
    issues=[];unknown=[];observations=[];counts=Counter();reservations={};active={};ops={};acquires=defaultdict(list)
    initial=initial or []
    no_rpc_endpoints=set();terminal_report=None
    if any(e.get('event_type') in AUXILIARY_EVENTS for e in events):
        from validate_terminal_d2h import audit as audit_terminal
        terminal_report=audit_terminal(events)
        if terminal_report['status']=='FAIL':
            issues.extend(dict(i,code='TERMINAL_'+i['code']) for i in terminal_report['errors'])
        else:
            no_rpc_endpoints=set(terminal_report['accepted_unsubmitted_endpoint_indices'])
    # Unsubmitted endpoints have no operation start by design. Skip only those
    # independently proved OS-dead/no-copy; never manufacture copy coverage.
    for event in selected:
        if event['_audit_index'] in no_rpc_endpoints:event['_validated_no_rpc_cancel']=True
    def note(target,code,event,detail):
        target.append(dict(code=code,line=event.get('_line'),monotonic_ns=event.get('monotonic_ns'),
            identity=identity(event),reservation_id=event.get('reservation_id'),migration_cycle_id=event.get('migration_cycle_id'),detail=detail))
    strict=any(e.get('event_type') in SHM_EVENTS for e in selected)
    for e in selected:
        if type(e.get('monotonic_ns')) is not int:note(unknown,'MISSING_MONOTONIC',e,'Cannot order event')
    selected.sort(key=lambda e:(e.get('monotonic_ns') if type(e.get('monotonic_ns')) is int else -1,e.get('_line',0)))
    # Explicit bounded initial-state assumptions are never a full-trace PASS.
    for item in initial:
        key=identity(item);rid=item.get('reservation_id');size=item.get('planned_bytes');at=item.get('observed_before_ns')
        if key is None or type(rid) is not int or type(size) is not int or size<=0 or type(at) is not int or item.get('ready') is not True:
            note(issues,'INVALID_INITIAL_DECLARATION',item,'Requires complete identity/reservation/positive size/observation bound/ready=true');continue
        if rid in reservations or key in active:note(issues,'DUPLICATE_INITIAL_DECLARATION',item,'A reservation may be assumed once');continue
        reservations[rid]=dict(key=key,size=size,cycle=None,reserved=at,published=at,state='ready',initial=True,producer=None,acquired=None)
        active[key]=rid;counts['initial_assumptions']+=1
    if initial:unknown.append(dict(code='BOUNDED_INITIAL_STATE_ASSUMPTION',detail='Initial SHM content/readiness is declared, not proved by this trace; strict PASS is unavailable.'))
    for e in selected:
        typ=e['event_type'];key=identity(e);t=e.get('monotonic_ns');cycle=e.get('migration_cycle_id');size=e.get('planned_bytes')
        counts[typ]+=1
        if e.get('_validated_no_rpc_cancel'):
            counts['cancelled_unsubmitted_no_copy']+=1
            continue
        if key is None:note(unknown,'INCOMPLETE_ALLOCATION_IDENTITY',e,'Need PID/device/idx<generation>');continue
        if type(t) is not int:continue
        if strict and (type(cycle) is not int or cycle<=0):note(unknown,'MISSING_MIGRATION_CYCLE',e,'Cannot separate migration cycles')
        if typ=='shm_reserve':
            rid=e.get('reservation_id')
            if type(rid) is not int or rid<=0 or type(size) is not int or size<=0:note(issues,'INVALID_RESERVATION',e,'Positive reservation ID and byte size required');continue
            if rid in reservations:note(issues,'RESERVATION_ID_REUSED',e,'Reservation ID must identify one lifetime');continue
            old=reservations.get(active.get(key))
            if old and old['state'] in ('ready','consuming','filling'):
                note(issues,'OVERWRITE_LIVE_RESERVATION',e,f'Previous reservation state {old["state"]}')
            reservations[rid]=dict(key=key,size=size,cycle=cycle,reserved=t,published=None,state='filling',initial=False,producer=None,acquired=None)
            active[key]=rid;continue
        if typ=='shm_ready_publish':
            rid=e.get('reservation_id');r=reservations.get(rid)
            if not r:note(unknown,'PUBLISH_WITHOUT_RESERVE',e,'Trace may be truncated; no ready proof');continue
            if r['key']!=key or r['size']!=size:note(issues,'PUBLISH_IDENTITY_MISMATCH',e,'Reservation identity/size differs');continue
            if r['cycle']!=cycle:note(issues,'PUBLISH_WRONG_CYCLE',e,'Producer completion must belong to reservation cycle')
            if r['state']!='filling':note(issues,'PUBLISH_INVALID_STATE',e,f'Cannot publish state {r["state"]}')
            producer=e.get('producer')
            matching=[op for op in ops.values() if op['key']==key and op['cycle']==cycle and op['source']==producer and op['destination']=='shm'
                and op.get('end') is not None and op['end']<=t and op.get('reservation_id')==rid and not op.get('published')]
            if producer not in {'gpu','hostmem','storage'}:note(issues,'INVALID_PRODUCER',e,'Unknown producer class')
            if len(matching)!=1:note(issues,'NO_UNIQUE_SUCCESSFUL_PRODUCER',e,f'{len(matching)} matching completed producers')
            else:
                op=matching[0]
                if not op.get('success'):note(issues,'CANCELLED_OR_FAILED_PRODUCER_PUBLISHED',e,'Cancelled/failed/AlreadyFreed is not data')
                if op.get('bytes')!=r['size']:note(issues,'PRODUCER_BYTE_MISMATCH',e,'Completed bytes differ from reservation')
                op['published']=True;r['producer']=op['token']
                if op.get('success'):counts[producer+'_to_shm_completed_and_published']+=1
            r['published']=t;r['state']='ready';continue
        if typ=='shm_ready_acquire':
            rid=e.get('reservation_id');r=reservations.get(rid);consumer=e.get('consumer')
            if consumer not in {'gpu','backend'}:note(issues,'INVALID_CONSUMER',e,'Acquire must name real GPU/backend reader')
            if not r:note(unknown,'ACQUIRE_WITHOUT_RESERVATION_HISTORY',e,'No implicit initial SHM permission is inferred');continue
            if r['key']!=key or r['size']!=size:note(issues,'ACQUIRE_IDENTITY_MISMATCH',e,'Reservation identity/size differs');continue
            if r['published'] is None or r['published']>t or r['state']!='ready':note(issues,'ACQUIRE_BEFORE_VALID_PUBLICATION',e,f'Reservation state={r["state"]}')
            if active.get(key)!=rid:note(issues,'ACQUIRE_STALE_RESERVATION',e,'A different lifetime is current')
            acquires[(cycle,key,consumer)].append(dict(time=t,rid=rid,line=e.get('_line'),used=False));continue
        source=e.get('source');destination=e.get('destination')
        if typ=='migration_start':
            token=(cycle,key,t)
            if token in ops:note(issues,'DUPLICATE_OPERATION_START',e,'Same cycle/identity/start timestamp');continue
            op=dict(token=str(token),cycle=cycle,key=key,start=t,end=None,source=source,destination=destination,size=size,success=False,
                line=e.get('_line'),reservation_id=None)
            ops[token]=op
            if source=='shm' and destination in {'gpu','hostmem','storage'} and strict:
                consumer='gpu' if destination=='gpu' else 'backend'
                q=[a for a in acquires[(cycle,key,consumer)] if not a['used'] and a['time']<=t]
                if len(q)!=1:note(issues,'NO_UNIQUE_READY_ACQUIRE',e,f'{len(q)} unused acquires precede actual consumer start')
                else:
                    a=q[0];a['used']=True;op['reservation_id']=a['rid'];r=reservations[a['rid']]
                    if r['state']!='ready':note(issues,'CONSUMER_REUSES_INVALID_RESERVATION',e,f'State={r["state"]}')
                    if size!=r['size']:note(issues,'CONSUMER_BYTE_MISMATCH',e,'Reader planned bytes differ')
                    r['state']='consuming';r['acquired']=t
            elif destination=='shm':
                rid=active.get(key);r=reservations.get(rid)
                if strict and r and r['state']=='filling' and r['cycle']==cycle:op['reservation_id']=rid
            continue
        duration=e.get('duration_ns');start=t-duration if type(duration) is int and duration>=0 else None
        token=(cycle,key,start);op=ops.get(token)
        if op is None:
            note(unknown,'END_WITHOUT_UNIQUE_START',e,'Exact start must equal end.monotonic_ns-duration_ns');continue
        if op['end'] is not None:note(issues,'DUPLICATE_OPERATION_TERMINAL',e,'Operation already ended/cancelled');continue
        if source!=op['source']:note(issues,'OPERATION_SOURCE_CHANGED',e,'Terminal source differs from start')
        fallback=op['source']=='shm' and op['destination']=='hostmem' and destination=='storage'
        if destination!=op['destination'] and not fallback:note(issues,'ILLEGAL_DESTINATION_CHANGE',e,'Only HostMem exhaustion fallback to Storage is allowed')
        if fallback:counts['hostmem_to_storage_fallbacks']+=1
        reported_success=typ=='migration_end' and e.get('success') is True
        success=reported_success and not e.get('error') and type(e.get('bytes')) is int and e['bytes']>0 and e['bytes']==size and size==op['size']
        if typ=='migration_cancelled' and (e.get('success') is True or (e.get('bytes') or 0)>0):note(issues,'CANCELLATION_REPORTED_AS_COPY',e,'Cancellation cannot transfer positive successful bytes')
        if reported_success and not success:
            note(issues,'INVALID_COPY_SUCCESS',e,'Success needs exact positive bytes and no AlreadyFreed')
        op.update(end=t,success=success,bytes=e.get('bytes'),terminal=typ,actual_destination=destination)
        if op['destination']=='shm':
            rid=op.get('reservation_id') or active.get(key);r=reservations.get(rid)
            if r and r['cycle']==cycle and r['state']=='filling':op['reservation_id']=rid
            elif strict:note(unknown,'PRODUCER_WITHOUT_RESERVATION',e,'Cannot relate producer to a physical SHM lifetime')
            if r and not success:r['state']='invalid'
        elif source=='shm' and op.get('reservation_id') in reservations:
            reservations[op['reservation_id']]['state']='consumed' if success or typ=='migration_cancelled' else 'invalid'
        if success:
            counts['successful_transfers']+=1;counts['successful_bytes']+=e['bytes']
            if strict and source=='shm' and op.get('reservation_id') in reservations:
                counts['completed_consumers_with_reservation']+=1
                counts['shm_to_'+('gpu' if destination=='gpu' else 'backend')+'_completed_consumers']+=1
        elif typ=='migration_cancelled':counts['cancelled_no_copy']+=1
        else:counts['failed_transfers']+=1
    # Legacy starts may precede source lookup, and old producer ends can follow
    # readiness send. Preserve suspect intervals, do not invent actual-read proof.
    if not strict:
        unknown.append(dict(code='LEGACY_NO_RESERVATION_PUBLICATION_ACQUIRE',detail='Old trace lacks actual SHM read/acquire and readiness lifetime evidence.'))
        producers=[o for o in ops.values() if o['destination']=='shm']
        for o in ops.values():
            if o['source']=='shm':
                for p in producers:
                    if p['key']==o['key'] and p['start']<=o['start'] and (p['end'] is None or o['start']<p['end']):
                        observations.append(dict(code='LEGACY_PATH_ENTERED_BEFORE_PRODUCER_END',identity=o['key'],consumer_line=o['line'],producer_line=p['line'],consumer_start_ns=o['start'],producer_start_ns=p['start'],producer_end_ns=p['end'],
                            meaning='Potential early path/probe entry only; old event placement does not establish actual byte-read time.'))
    else:
        for o in ops.values():
            if o['end'] is None:unknown.append(dict(code='UNFINISHED_OPERATION',identity=o['key'],start_ns=o['start'],line=o['line']))
            if o['destination']=='shm' and o.get('success') and not o.get('published'):
                unknown.append(dict(code='SUCCESSFUL_PRODUCER_WITHOUT_PUBLICATION',identity=o['key'],start_ns=o['start'],line=o['line']))
        for q in acquires.values():
            for a in q:
                if not a['used']:unknown.append(dict(code='ACQUIRE_WITHOUT_CONSUMER_START',reservation_id=a['rid'],line=a['line']))
        if not counts['completed_consumers_with_reservation']:
            unknown.append(dict(code='NO_COMPLETED_CONSUMER_COVERAGE',detail='Reservations/cancellations alone do not validate a completed data path.'))
    status='FAIL' if issues else ('UNMEASURED' if unknown or not selected else 'PASS_ORDERED_EVIDENCE')
    return dict(status=status,schema='reservation-readiness-v1' if strict else 'legacy-start-end',counts=dict(counts),
        issues=issues,unmeasured_reasons=unknown,legacy_observations=observations,
        scope='Evidence order only: completed producer -> published reservation -> actual consumer acquire/start. Does not prove byte correctness, arbitrary CUDA safety, numerical completion or failure recovery.',
        initial_assumptions=len(initial),reservation_lifetimes=len(reservations),migration_operations=len(ops),terminal_migration_audit=terminal_report)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('trace',type=Path);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--initial-shm',type=Path,help='Explicit bounded initial assumptions; result cannot be strict PASS')
    a=p.parse_args();events,bad=rows(a.trace);initial=json.loads(a.initial_shm.read_text()) if a.initial_shm else None
    result=audit(events,initial)
    if bad:result['status']='UNMEASURED' if result['status']!='FAIL' else 'FAIL';result['malformed_json_lines']=bad
    result.update(trace=str(a.trace),trace_sha256=hashlib.sha256(a.trace.read_bytes()).hexdigest(),validator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ['issues','unmeasured_reasons','legacy_observations']}))
    return 1 if result['status']=='FAIL' else (0 if result['status']=='PASS_ORDERED_EVIDENCE' else 2)

if __name__=='__main__':raise SystemExit(main())
