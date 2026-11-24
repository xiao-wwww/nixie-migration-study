"""Independent, standard-library checks of recorded hybrid safety evidence.

This validates scheduling and migration records. It does not infer simultaneous
device execution from overlapping CPU permissions; device_overlap.py handles
the separate profiler cohort.
"""
import argparse
import json
from pathlib import Path

MIB=1024**2


def read_events(path):
    records=[]
    if not path.exists():
        return records
    for number,line in enumerate(path.read_text(errors='replace').splitlines(),1):
        if 'NIXIE_EVENT ' in line:
            record=json.loads(line.split('NIXIE_EVENT ',1)[1])
            record['_line']=number
            records.append(record)
        elif line.startswith('{'):
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return records


def validate_protocol(*, daemon_events, sidecar_records, completed_by_pid,
                      backend, budget_bytes, max_active,
                      measurement_start_ns, measurement_end_ns,
                      require_migration=False, require_two_active=False):
    """Pure protocol checks; caller independently validates application results.

    completed_by_pid maps only successfully completed PIDs to monotonic_ns.
    No synthetic workload metadata, tensor checksum, or iteration count is used.
    Input dictionaries and logs are not changed.
    """
    errors=[]
    events=daemon_events
    completed=completed_by_pid
    budget=budget_bytes
    maximum=max_active
    if not (type(measurement_start_ns) is int and type(measurement_end_ns) is int
            and 0 <= measurement_start_ns <= measurement_end_ns):
        raise ValueError('Invalid monotonic measurement window')
    if any(type(pid) is not int or pid <= 0 or type(stamp) is not int or stamp <= 0
           for pid,stamp in completed.items()):
        raise ValueError('Completed PID/time map must contain positive integers')
    begins={};ends={}
    for event in sidecar_records:
        kind=event.get('event_type')
        if kind not in ('quiesce_begin','quiesce_end'):continue
        key=(event.get('pid'),event.get('sequence'))
        target=begins if kind=='quiesce_begin' else ends
        if key in target:
            errors.append('Duplicate sidecar quiescence sequence event')
        target[key]=event
    used_sequences=set()
    proof_counts=dict(sidecar_sync_acknowledgements=0,os_dead_acknowledgements=0,whole_group_stops=0)

    def prove_ack(pid,since,until,os_dead=False):
        if os_dead:
            if pid not in completed or completed[pid]>until:
                errors.append('OS-dead acknowledgement lacks earlier successful workload completion')
                return False
            proof_counts['os_dead_acknowledgements']+=1
            return True
        pairs=[]
        for key,end_record in ends.items():
            begin=begins.get(key)
            if key[0]!=pid or not begin:continue
            b=begin.get('monotonic_ns');e=end_record.get('monotonic_ns')
            if not all(isinstance(x,int) for x in (key[1],b,e)):continue
            if since<=b<=e<=until and key not in used_sequences:
                pairs.append((e,key,begin,end_record))
        if not pairs:
            errors.append(f'PID {pid} lacks a fresh matching sidecar quiesce begin/end acknowledgement')
            return False
        _,key,begin,end_record=max(pairs,key=lambda p:p[0])
        if end_record.get('in_flight')!=0 or end_record.get('sync_success') is not True:
            errors.append(f'PID {pid} quiesce acknowledgement did not drain submissions and synchronize CUDA successfully')
            return False
        if not isinstance(begin.get('in_flight'),int) or begin['in_flight']<0:
            errors.append(f'PID {pid} quiesce begin has invalid submission count')
            return False
        used_sequences.add(key)
        proof_counts['sidecar_sync_acknowledgements']+=1
        return True

    active=set()
    seen_active=False
    previous_active_ns=None
    previous_epoch=-1
    last_quiesce=None
    last_nonempty_ns=-1
    migration_counts={}
    max_seen=0
    max_admitted=None
    admission_count=0
    two_active_ns=0
    positive_copies=0
    cancellations=0
    migration_safety_checks=0
    pending_stop=None
    proven_stop=None
    pending_admissions={}
    enabled_since={}
    start=measurement_start_ns
    end=measurement_end_ns
    for event in events:
        kind=event.get('event_type')
        now=event.get('monotonic_ns')
        if kind=='hybrid_stop_start':
            targets=event.get('target_pids')
            if pending_stop is not None:
                errors.append('New whole-group stop started before the previous stop was acknowledged')
            if not isinstance(targets,list) or len(targets)!=len(set(targets)) or not active.issubset(set(targets)):
                errors.append('Stop-token targets are missing, duplicated, or omit an active process')
                targets=[]
            if not isinstance(now,int) or not isinstance(event.get('epoch'),int):
                errors.append('Stop-token timestamp/epoch missing')
                continue
            if seen_active and set(event.get('active_pids',[]))!=active:
                errors.append('Stop-token active inventory disagrees with the latest atomic group')
            pending_stop=dict(targets=set(targets),epoch=event['epoch'],monotonic_ns=now)
            proven_stop=None
        elif kind in ('hybrid_failure','hybrid_stop_failed'):
            errors.append('Scheduler explicitly reported a hybrid failure')
        elif kind=='hybrid_active_set':
            if not isinstance(now,int) or not isinstance(event.get('epoch'),int):
                errors.append('Active-set event lacks integer monotonic timestamp/epoch')
                continue
            if previous_active_ns is not None:
                if now<previous_active_ns or event['epoch']<previous_epoch:
                    errors.append('Active-set event order or epoch regressed')
                if len(active)==2:
                    two_active_ns+=max(0,min(now,end)-max(previous_active_ns,start))
            raw=event.get('active_pids')
            if not isinstance(raw,list) or len(raw)!=len(set(raw)):
                errors.append('Active-set inventory is missing or duplicates PIDs')
                continue
            new_active=set(raw)
            reason=event.get('reason')
            if reason=='all_live_stopped':
                before_errors=len(errors)
                targets=event.get('target_pids',[])
                ack=event.get('acknowledged_pids',[])
                dead=event.get('os_confirmed_dead_pids',[])
                if not pending_stop:
                    errors.append('Whole-group stop acknowledgement has no matching stop token')
                elif (set(targets)!=pending_stop['targets'] or not set(targets).issubset(set(ack))
                      or len(ack)!=len(set(ack)) or not set(dead).issubset(set(ack))
                      or event['epoch']<=pending_stop['epoch'] or now<pending_stop['monotonic_ns']):
                    errors.append('Whole-group acknowledgement targets, PIDs, or epoch do not match the stop token')
                else:
                    for pid in ack:
                        prove_ack(pid,pending_stop['monotonic_ns'],now,pid in dead)
                if new_active or event.get('all_quiesced') is not True:
                    errors.append('Acknowledged whole-group stop did not leave an empty active set')
                if len(errors)==before_errors:
                    proven_stop=dict(pids=set(ack),epoch=event['epoch'],monotonic_ns=now)
                    proof_counts['whole_group_stops']+=1
                pending_stop=None
            elif reason=='enable':
                pid=event.get('enabled_pid')
                admission=pending_admissions.pop(pid,None)
                if new_active!=active|{pid}:
                    errors.append('Enable changed active members other than its admitted process')
                if not admission or admission['epoch']+1!=event['epoch'] or set(admission['candidate_pids'])!=new_active:
                    errors.append('Enable has no matching same-generation coherent candidate admission')
                enabled_since[pid]=now
                proven_stop=None
            elif reason in ('idle','yield'):
                pid=event.get('paused_pid')
                if new_active!=active-{pid} or event.get('explicit_disable_confirmed') is not True:
                    errors.append('Pause changed unrelated group members or lacks explicit Disable confirmation')
                prove_ack(pid,enabled_since.get(pid,0),now,event.get('os_confirmed_dead') is True)
            elif reason=='confirmed_exit':
                pid=event.get('exited_pid')
                if new_active!=active-{pid} or pid not in completed or completed[pid]>now:
                    errors.append('Confirmed-exit group change lacks matching earlier completed process')
            else:
                errors.append('Unrecognized active-set transition has no independently checked conservation rule')
            active=new_active
            seen_active=True
            previous_active_ns=now
            previous_epoch=event['epoch']
            max_seen=max(max_seen,len(active))
            if maximum and len(active)>maximum:
                errors.append('Active group exceeded configured cardinality')
            if event.get('max_active')!=maximum:
                errors.append('Active-set event reports a different active limit')
            if event.get('budget_bytes')!=budget:
                errors.append('Active-set event reports a different shared budget')
            if active:
                last_nonempty_ns=now
        elif kind=='hybrid_evict_quiesced':
            if event.get('active_pids')!=[] or event.get('all_quiesced') is not True:
                errors.append('Eviction began without a completely quiesced group')
            if active:
                errors.append('Quiesce record disagrees with the latest atomic active set')
            targets=event.get('target_pids',[])
            if (not proven_stop or proven_stop['epoch']!=event.get('epoch')
                or not set(targets).issubset(proven_stop['pids'])
                or now<proven_stop['monotonic_ns']):
                errors.append('Migration authorization lacks matching sidecar-backed stop acknowledgements for every source PID')
            last_quiesce=now
        elif kind=='hybrid_admission':
            admission_count+=1
            if event.get('inventory_complete') is not True:
                errors.append('Admission used an incomplete managed-residency inventory')
            total=event.get('managed_resident_bytes',0)+event.get('pending_bytes',0)
            max_admitted=max(max_admitted or 0,total)
            if event.get('budget_bytes')!=budget or total>budget:
                errors.append('Coherent admission exceeded or disagreed with shared budget')
            candidates=event.get('candidate_pids',[])
            if maximum and len(set(candidates))>maximum:
                errors.append('Admission candidate group exceeded configured active limit')
            pending_admissions[event.get('pid')]=event
        elif kind=='migration_start' and ('gpu' in (event.get('source'),event.get('destination'))):
            migration_safety_checks+=1
            if maximum and (not seen_active or active):
                errors.append('GPU migration overlaps an enabled group or lacks atomic active-set evidence')
            if maximum and (last_quiesce is None or last_quiesce<last_nonempty_ns):
                errors.append('GPU migration lacks a fresh successful whole-group quiesce')
            if maximum and (not proven_stop or event.get('pid') not in proven_stop['pids']):
                errors.append('GPU migration PID lacks sidecar-backed quiescence for the current stopped group')
        elif kind=='residency_admitted':
            if budget and event.get('bytes',0)+event.get('pending_bytes',0)>budget:
                errors.append('Coherent residency admission exceeded shared budget')
        elif kind=='migration_end':
            if event.get('success') is False:
                errors.append('Migration operation explicitly failed')
            if event.get('success') is True and (event.get('bytes') or 0)>0:
                positive_copies+=1
                direction=str(event.get('source'))+'->'+str(event.get('destination'))
                migration_counts[direction]=migration_counts.get(direction,0)+event['bytes']
        elif kind=='migration_cancelled':
            cancellations+=1
            pid=event.get('pid')
            if pid not in completed or not isinstance(now,int) or now<completed[pid]:
                errors.append('Migration cancellation before successful workload completion')
    if previous_active_ns is not None and len(active)==2:
        two_active_ns+=max(0,end-max(previous_active_ns,start))
    if pending_stop is not None:
        errors.append('Whole-group stop remained unacknowledged at the end of captured evidence')
    if backend=='nixie' and maximum:
        if not seen_active:
            errors.append('No atomic active-set records')
        if not admission_count:
            errors.append('No coherent hybrid admission checks')
        if require_two_active and (max_seen<2 or two_active_ns==0):
            errors.append('Two-PID CPU permission group was never observed during the measured work window')
    if require_migration:
        if not {'gpu->shm','shm->gpu'}.issubset(migration_counts):
            errors.append('Required genuine D2H and H2D transfers were not both observed')
        if not migration_safety_checks:
            errors.append('No actual GPU migration-start safety checks')
    report=dict(status='PASS' if not errors else 'FAIL',data_status='MEASURED',errors=sorted(set(errors)),
        max_active_permissions=max_seen,two_active_cpu_permission_ns=two_active_ns,
        coherent_admission_checks=admission_count,max_coherent_admitted_bytes=max_admitted,
        global_residency_budget_bytes=budget,gpu_migration_start_safety_checks=migration_safety_checks,
        positive_migration_operations=positive_copies,migration_bytes_by_direction=migration_counts,
        teardown_cancellations=cancellations,device_kernel_overlap='UNMEASURED_BY_THIS_CHECK',
        quiescence_evidence=proof_counts,
        coverage_limit='Recorded protocol acknowledgements are checked; complete coverage of all CUDA/driver launch APIs is not proven by these events',
        interpretation='Atomic scheduler state and quiescence checks do not prove device kernel overlap')
    return report


def validate(folder,require_migration=False,require_two_active=False):
    folder=Path(folder)
    meta=json.loads((folder/'metadata.json').read_text())
    result=json.loads((folder/'results.json').read_text())
    errors=[]
    tasks=meta['task_ids']
    expected_iterations=meta['hybrid_design']['iterations_each']
    completed={}
    sidecar_records=[]
    if result.get('exit_codes')!=[0]*len(tasks):
        errors.append('Not all task exit codes are zero')
    for task in tasks:
        records=read_events(folder/f'task{task}.log')
        sidecar_records.extend(e for e in records if e.get('source')=='sidecar')
        final=[e for e in records if e.get('event_type')=='integrity' and e.get('phase')=='final']
        complete=[e for e in records if e.get('event_type')=='complete']
        if not final or not complete or not final[-1].get('success') or not complete[-1].get('success'):
            errors.append(f'Task {task} lacks successful final integrity/complete')
            continue
        checked=final[-1]
        if not isinstance(checked.get('checked_elements'),int) or checked['checked_elements']*4!=meta['task_specs'][str(task)]['wss_mib']*MIB:
            errors.append(f'Task {task} final verification did not cover its full logical WSS')
        if checked.get('checksum')!=checked.get('expected_checksum'):
            errors.append(f'Task {task} final checksum mismatch')
        if complete[-1].get('iterations')!=expected_iterations:
            errors.append(f'Task {task} fixed-work mismatch')
        completed[complete[-1]['pid']]=complete[-1]['monotonic_ns']
        log_path=folder/f'task{task}.log'
        text=log_path.read_text(errors='replace') if log_path.exists() else ''
        if any(s in text for s in ('panicked at ','CUDA error from ','Traceback (most recent call last)')):
            errors.append(f'Task {task} background or main-process error')
    backend=meta['backend']
    events=read_events(folder/'daemon.trace.log')
    budget=meta.get('global_residency_budget_bytes')
    maximum=meta.get('hybrid_max_active')
    protocol=validate_protocol(daemon_events=events,sidecar_records=sidecar_records,
        completed_by_pid=completed,backend=backend,budget_bytes=budget,max_active=maximum,
        measurement_start_ns=result.get('go_monotonic_ns',0),
        measurement_end_ns=max(completed.values(),default=result.get('go_monotonic_ns',0)),
        require_migration=require_migration,require_two_active=require_two_active)
    errors.extend(protocol['errors'])
    processes_after=folder/'processes-after.log'
    if processes_after.exists():
        try:
            if json.loads(processes_after.read_text())!=[]:
                errors.append('Registered workloads remain after run')
        except json.JSONDecodeError:
            errors.append('Final process-list snapshot is not valid JSON')
    report=dict(protocol,status='PASS' if not errors else 'FAIL',errors=sorted(set(errors)),
        fixed_work_iterations_each=expected_iterations,full_integrity_tasks=len(completed))
    (folder/'hybrid-validation.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


def validate_migration_completion(daemon_events):
    """Strict start/end pairing and no Enable during GPU DMA; pure function."""
    errors=[]
    pending={}
    successful=0
    by_pid={}
    for event in daemon_events:
        kind=event.get('event_type')
        if kind=='hybrid_active_set' and event.get('reason')=='enable' and pending:
            errors.append('Enable occurred before all started GPU migrations completed successfully')
        if kind not in ('migration_start','migration_end','migration_cancelled'):
            continue
        if 'gpu' not in (event.get('source'),event.get('destination')):
            continue
        pid=event.get('pid');allocation=event.get('allocation_id');now=event.get('monotonic_ns')
        if (type(pid) is not int or pid<=0 or allocation is None
                or type(now) is not int or now<=0):
            errors.append('GPU migration event lacks PID/allocation identity or timestamp')
            continue
        key=(pid,str(allocation),event.get('source'),event.get('destination'))
        if kind=='migration_start':
            if key in pending:errors.append('Duplicate GPU migration start before completion')
            pending[key]=event
            continue
        start=pending.pop(key,None)
        if start is None:
            errors.append('GPU migration end/cancellation lacks matching start')
            continue
        if now<start['monotonic_ns']:
            errors.append('GPU migration completion timestamp precedes start')
        if kind=='migration_cancelled':
            # Cancellation safety/OS-death is checked separately by the protocol
            # validator. It is not a successful transfer or residency proof.
            continue
        if event.get('success') is not True or type(event.get('bytes')) is not int or event['bytes']<0:
            errors.append('GPU migration did not finish with successful concrete byte count')
            continue
        successful+=1
        if event['bytes']>0:
            direction=str(event['source'])+'->'+str(event['destination'])
            totals=by_pid.setdefault(pid,{})
            totals[direction]=totals.get(direction,0)+event['bytes']
    if pending:errors.append('Started GPU migrations remain without recorded completion at end of run')
    return dict(status='PASS' if not errors else 'FAIL',errors=sorted(set(errors)),
        successful_matched_gpu_migrations=successful,
        gpu_migration_bytes_by_pid={str(pid):counts for pid,counts in sorted(by_pid.items())})


def validate_real_app_protocol(*, daemon_events, task_records_by_pid, completed_by_pid,
                               backend, budget_bytes, max_active,
                               measurement_start_ns, measurement_end_ns,
                               require_migration=False, require_two_active=False,
                               require_migration_pids=()):
    """Read-only real-application adapter; no fabricated arithmetic integrity.

    task_records_by_pid: integer PID -> parsed record list or raw log text.
    completed_by_pid: integer PID -> actual successful complete event. The
    caller must independently validate numerical outputs/state and exit codes.
    daemon_events: parsed daemon records for this run, in original log order.
    """
    errors=[]
    sidecar=[]
    completed={}
    if not task_records_by_pid:
        errors.append('No original application task records')
    for pid,raw in task_records_by_pid.items():
        if type(pid) is not int or pid <= 0:
            errors.append('Task record map has nonpositive or noninteger PID')
            continue
        records=[]
        if isinstance(raw,str):
            for number,line in enumerate(raw.splitlines(),1):
                if 'NIXIE_EVENT ' in line:
                    payload=line.split('NIXIE_EVENT ',1)[1]
                elif line.lstrip().startswith('{'):
                    payload=line.lstrip()
                else:continue
                try:record=json.loads(payload)
                except ValueError:
                    errors.append(f'PID {pid} line {number}: malformed JSON evidence')
                    continue
                if not isinstance(record,dict):
                    errors.append(f'PID {pid} line {number}: record is not an object')
                else:records.append(record)
        elif isinstance(raw,(list,tuple)):
            records=raw
        else:
            errors.append(f'PID {pid}: expected parsed records or raw log text')
        for record in records:
            if not isinstance(record,dict):
                errors.append(f'PID {pid}: record is not an object')
                continue
            if record.get('source')=='sidecar':
                if record.get('pid')!=pid:
                    errors.append(f'PID {pid}: sidecar record belongs to a different PID')
                else:sidecar.append(record)
        event=completed_by_pid.get(pid)
        if not isinstance(event,dict):
            errors.append(f'PID {pid}: missing actual successful completion event')
            continue
        if (event.get('pid')!=pid or event.get('event_type',event.get('event'))!='complete'
                or event.get('success') is not True
                or type(event.get('monotonic_ns')) is not int or event['monotonic_ns']<=0):
            errors.append(f'PID {pid}: invalid successful completion event')
        elif not any(record==event for record in records):
            errors.append(f'PID {pid}: supplied completion event is absent from its original task records')
        else:completed[pid]=event['monotonic_ns']
    if set(completed_by_pid)-set(task_records_by_pid):
        errors.append('Completion map includes PID without original task records')
    report=validate_protocol(daemon_events=daemon_events,sidecar_records=sidecar,
        completed_by_pid=completed,backend=backend,budget_bytes=budget_bytes,max_active=max_active,
        measurement_start_ns=measurement_start_ns,measurement_end_ns=measurement_end_ns,
        require_migration=require_migration,require_two_active=require_two_active)
    errors.extend(report['errors'])
    migration=validate_migration_completion(daemon_events)
    errors.extend(migration['errors'])
    for pid in require_migration_pids:
        directions=migration['gpu_migration_bytes_by_pid'].get(str(pid),{})
        if not all(directions.get(direction,0)>0 for direction in ('gpu->shm','shm->gpu')):
            errors.append(f'Application PID {pid} lacks positive matched GPU-to-SHM and SHM-to-GPU transfers')
    report=dict(report,status='PASS' if not errors else 'FAIL',errors=sorted(set(errors)),
        adapter='real-application-protocol-v1',successful_completion_pids=sorted(completed),
        migration_completion=migration,required_application_migration_pids=list(require_migration_pids),
        application_integrity='CHECKED_SEPARATELY_BY_CALLER',
        scope='Protocol ordering only. Actual successful completion events are required; numerical outputs, model/optimizer equality, checkpoint restoration, exit codes and storage-level migration coverage require separate application validation.')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run_dir',type=Path)
    p.add_argument('--require-migration',action='store_true')
    p.add_argument('--require-two-active',action='store_true')
    a=p.parse_args()
    r=validate(a.run_dir,a.require_migration,a.require_two_active)
    print(json.dumps(r))
    raise SystemExit(0 if r['status']=='PASS' else 1)
