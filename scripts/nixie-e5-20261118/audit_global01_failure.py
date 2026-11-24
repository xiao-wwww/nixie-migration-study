"""Read-only diagnostic prefix of failed global01; never full-case acceptance."""
import json
from pathlib import Path
import e5_protocol_audit_v3 as p
import e5_cohort_audit_v7 as w

ROOT=Path(__file__).resolve().parent/'e5-cohort-cal-global-steady-r1-01'
FREEZE='8b6f5cfb4c99ac04156decb2f0f1582b9e628dece397f11f25b53762d1bd1a52'

def main():
    a=p.Audit();design=a.js(ROOT,'design.json');config=a.js(ROOT,'cohort-config.json');completion=a.js(ROOT,'completion.json')
    a.js(ROOT,'input-freeze.json');a.need(a.inputs['input-freeze.json']==FREEZE==design['input_freeze_sha256'],'EXTERNAL_FREEZE')
    events=[]
    for name in ('daemon.trace.log','A.log','B.log','C.log'):events.extend(p.read_events(a,ROOT,name))
    hosts=a.jl(ROOT,'host-memory-checks.jsonl');samples=a.jl(ROOT,'resource-samples.jsonl');last=hosts[-1];failed=samples[-1]
    a.need(len(samples)==len(hosts)==241 and all(x['status']=='PASS' for x in hosts[:-1]) and all(x['status']=='PASS' for x in samples[:-1]),'OBSERVED_RESOURCE_DENOMINATOR')
    a.need(failed['phase']=='independent_numerical_C' and failed['status']==last['status']=='FAIL'
           and last['minimum_bytes']==1024**3 and last['available_bytes']==last['response']['available_bytes']<1024**3,'RUNTIME_FLOOR_FAILURE')
    a.need(last['request']['nonce']==last['response']['nonce'] and not last['mismatched_response_nonces']
           and last['roundtrip_ns']==last['finish_monotonic_ns']-last['start_monotonic_ns']<=3*p.NS,'FRESH_FAILURE_NONCE')
    class Prefix(w.Audit):
        def jl(self,name):
            rows=super().jl(name)
            return rows[:-1] if name in ('host-memory-checks.jsonl','resource-samples.jsonl') else rows
    resources=Prefix(ROOT);cpu=resources.js('cpu-ready-identities.json');w.resource_stream(resources,design,cpu)
    a.need(not resources.errors and not resources.missing,'COMPLETE_SUCCESSFUL_RESOURCE_PREFIX')
    a.inputs.update(resources.inputs)
    exit_c=a.js(ROOT,'exits/C.json');drain=a.js(ROOT,'exits/C-registry-drain.json');numeric=a.js(ROOT,'independent-C-numerical-after-failure-v2.json')
    a.need(exit_c['exit_code']==0 and drain['status']=='PASS' and numeric['status']=='PASS' and numeric['role']=='C','C_COMPLETED_EXIT_AND_POSTHOC_NUMERICS')
    a.need(all(row['pid']!=config['roles']['C']['pid'] for row in drain['polls'][-1]['inventory']),'C_FINAL_DRAIN_EMPTY')
    a.chain([exit_c['child_reaped_observed_ns'],drain['polls'][-1]['monotonic_ns'],failed['start_ns']],'C_EXIT_BEFORE_FAILURE')
    op_id=config['session_id']+'-3';rows=[e for e in events if p.kind(e)=='e5_cohort' and e.get('operation_id')==op_id]
    phase=lambda value:a.unique([e for e in rows if e['phase']==value],value.upper())
    stop=phase('stop_begin');begin=phase('copy_begin');end=phase('copy_end');done=phase('complete');resume=phase('A_resume')
    request=a.js(ROOT,'operations/003-arrival.request.json');response=a.js(ROOT,'operations/003-arrival/response.json');command=a.js(ROOT,'operations/003-arrival/command.json')
    expected=a.js(ROOT,'operations/002-seal_b.request.json')['checkpoint']['expected_handles'];payload=sum(h['bytes'] for h in expected)
    a.need(payload==176*p.MIB and len(expected)==13 and response['status']=='PASS' and response['state']=='b_held' and response['b_held'] is True,'WHOLE_B_OUTBOUND_DECLARED_SCOPE')
    a.need(command['exit_code']==0 and done['extra']['response']==response and response['operation_id']==request['operation_id']==op_id,'OUTBOUND_COMMAND_RAW_BINDING')
    a.need(p.handles(begin['extra']['whole_handles'])==p.handles(expected) and begin['extra']['expected_bytes']==end['extra']['expected_bytes']==payload
           and begin['extra']['restore'] is False and end['extra']['restore'] is False and end['extra']['success'] is True,'OUTBOUND_POSITIVE_COPY_SCOPE')
    p.verify_actual_copy_guards(a,begin['extra'],payload,False)
    a.need(set(stop['extra']['target_pids'])=={config['roles'][r]['pid'] for r in ('A','B')},'GLOBAL_OUTBOUND_STOP_TARGETS')
    stops=[e for e in rows if e['phase']=='stop_ack'];a.need([e['extra']['ack'] for e in stops]==response['stop_acks'] and len(stops)==2,'OUTBOUND_ACK_DENOMINATOR')
    for event in stops:
        ack=event['extra']['ack'];side=p.verify_ack(a,ack,config,op_id,events,action='Disable')
        p.quiescence(a,events,ack,side,stop,event,begin)
    cycle=end['extra']['migration_cycle_id'];helper=p.load_copy_helper();copies=[]
    starts=[e for e in events if p.kind(e)=='migration_start']
    a.need(len(starts)==13 and all(e['pid']==config['roles']['B']['pid'] and e['source']=='gpu' and e['destination']=='shm' for e in starts),'ONLY_OUTBOUND_B_MIGRATION_OBSERVED')
    for handle in expected:
        sub,receipt=helper.verify_copy(events,victim_pid=config['roles']['B']['pid'],device=0,
            allocation_id=f"{handle['idx']}<{handle['generation']}>",expected_bytes=handle['bytes'],cycle_id=cycle,
            source='gpu',destination='shm',start_ns=p.ts(begin),end_ns=p.ts(end),a_requests=[])
        a.errors.extend(sub.errors);a.missing.extend(sub.missing);copies.append(receipt)
    a.need(resume['active_pids']==[config['roles']['A']['pid']] and response['active_pids']==[config['roles']['A']['pid']],'A_ONLY_RESUMED_AFTER_OUTBOUND')
    side=p.verify_ack(a,resume['extra']['ack'],config,op_id,events,action='Enable',role='A')
    a.chain([p.ts(end),p.ts(side),p.ts(resume),p.ts(done),failed['start_ns']],'OUTBOUND_AND_A_RESUME_BEFORE_FAILURE')
    absence=[action for action in ('c_released','restore_b','finish') if not any(e.get('action')==action for e in events if p.kind(e)=='e5_cohort')]
    a.need(absence==['c_released','restore_b','finish'],'UNEXECUTED_LATER_OPERATIONS')
    failures=[e for e in events if p.kind(e)=='e5_cohort' and e.get('phase')=='failure']
    a.need(bool(failures) and all(p.ts(e)>failed['end_ns'] for e in failures),'DAEMON_FAILURE_AFTER_RESOURCE_ABORT')
    a.need(completion['status']=='FAIL' and completion['cleanup']['status']=='PASS' and completion['exit_codes']==dict(A=-15,B=-15,C=0)
           and completion['cleanup']['registered_clients_empty'] is True and completion['cleanup']['shm_name_exists'] is False,'ORIGINAL_FAILURE_AND_OWNED_CLEANUP')
    report=dict(schema='e5-global01-independent-failure-classification-v1',status='FAIL_CLASSIFICATION' if a.errors or a.missing else 'PASS_CLASSIFICATION',
        original_case_status='FAIL',full_protocol_pass=False,formal_eligible=False,errors=a.errors,missing=a.missing,
        failure_phase=failed['phase'],resource_samples_total=241,successful_complete_prefix_samples=240,
        resource_prefix=resources.observations,failed_available_bytes=last['available_bytes'],required_bytes=last['minimum_bytes'],
        deficit_bytes=last['minimum_bytes']-last['available_bytes'],nonce_roundtrip_ns=last['roundtrip_ns'],
        C_posthoc_numerical_status=numeric['status'],C_actual_exit_code=exit_c['exit_code'],C_release_authority_issued=False,
        B_outbound_prefix=dict(status='PASS_PREFIX_ONLY' if not a.errors and not a.missing else 'INCOMPLETE',bytes=payload,handles=len(expected),
                              direction='gpu->shm',copy_begin_ns=p.ts(begin),copy_end_ns=p.ts(end),host_RPC_ms=(p.ts(end)-p.ts(begin))/1e6,
                              full_restore_verified=False,numerical_state_after_restore='UNEXECUTED',hardware_DMA_overlap='UNKNOWN'),
        unexecuted_operations=absence,daemon_failure_events=failures,exit_codes=completion['exit_codes'],cleanup=completion['cleanup'],
        inputs_sha256=a.inputs,checker_sha256=p.sha(Path(__file__).read_bytes()),
        limits=['Posthoc C numeric PASS does not retroactively issue CReleased or authorize B restore.',
                'Whole outbound bytes/quiescence/publication evidence is only a prefix; no B roundtrip or full cohort correctness claim.',
                'Failure-phase temporal ordering does not identify which host allocation caused the memory decrease.'])
    (ROOT/'independent-failure-classification-v1.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({key:report[key] for key in ('status','original_case_status','failure_phase','errors','missing','B_outbound_prefix')}))
    return 0 if not a.errors and not a.missing else 1

if __name__=='__main__':raise SystemExit(main())
