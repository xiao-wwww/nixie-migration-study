"""Read-only classification of the preserved runtime-guard calibration04 abort."""
import hashlib
import json
from collections import Counter
from pathlib import Path
import e5_cohort_audit_v4 as c
import e5_startup_audit_v2 as startup

ROOT=c.HERE/'e5-cohort-cal-wait-steady-r1-04'
EXPECTED='5b18f9c4f53d3d818fafc95f03de295f777e6ed0b78f692873fddef6d460d45c'


class PrefixAudit(c.Audit):
    """Bind full originals; validate only the explicitly numbered success prefix."""
    def jl(self,relative):
        rows=super().jl(relative)
        if relative in ('host-memory-checks.jsonl','resource-samples.jsonl'):return rows[:-1]
        return rows


def main():
    a=c.Audit(ROOT);design=a.js('design.json');completion=a.js('completion.json');cpu=a.js('cpu-ready-identities.json')
    a.js('input-freeze.json');a.need(a.inputs['input-freeze.json']==EXPECTED==design['input_freeze_sha256'],'EXTERNAL_FREEZE')
    samples=a.jl('resource-samples.jsonl');hosts=a.jl('host-memory-checks.jsonl');queries=a.jl('monitor/monitor-queries.jsonl')
    failed=samples[-1];host=hosts[-1];response=host['response'];prior=samples[-2]
    a.need(len(samples)==len(hosts)==144 and len(queries)==143 and failed['number']==144 and failed['phase']=='gpu_ready_A'
           and failed['status']=='FAIL' and 'windows' not in failed and 'resources' not in failed,'FAILURE_POSITION')
    a.need(host['status']=='FAIL' and host['minimum_bytes']==1024**3 and host['available_bytes']==response['available_bytes']==1068232704
           and response['nonce']==host['request']['nonce'] and not host['mismatched_response_nonces'],'FRESH_FAILURE_IDENTITY_THRESHOLD')
    a.chain([prior['end_ns'],failed['start_ns'],host['start_monotonic_ns'],host['request_published_monotonic_ns'],host['response_received_monotonic_ns'],
             host['finish_monotonic_ns'],failed['end_ns']],'FAILURE_RESOURCE_TIME_CHAIN')
    a.need(host['roundtrip_ns']==host['finish_monotonic_ns']-host['start_monotonic_ns']<=3*10**9
           and host['deadline_monotonic_ns']==host['start_monotonic_ns']+3*10**9,'FAILURE_NONCE_FRESH')
    prefix=PrefixAudit(ROOT);c.resource_stream(prefix,design,cpu)
    a.errors.extend(prefix.errors);a.missing.extend(prefix.missing);a.inputs.update(prefix.inputs)
    receipt=a.js('startup-order-v3.json');startup.verify_structure(a,receipt,cpu,samples)
    a.need(receipt['events'][-1]['stage']=='open_complete_zero_registry','STARTUP_COMPLETED_THROUGH_OPEN')
    for event in receipt['events'][1:3]:
        raw=a.raw(event['registry_raw_file']);a.need(hashlib.sha256(raw).hexdigest()==event['registry_raw_sha256'] and json.loads(raw)==[],'STARTUP_RAW_ZERO_REGISTRY')
    permit=a.js('A.gpu-allow.json');a.chain([receipt['events'][-1]['monotonic_ns'],permit['monotonic_ns'],failed['start_ns']],'A_ONLY_GPU_ADMISSION')
    absent=['B.gpu-allow.json','C.gpu-allow.json','measure-go.json','C-arrival.json','A/ready.json','B/ready.json','C/ready.json']
    a.need(not any((ROOT/p).exists() for p in absent),'LATER_UNEXECUTED_PHASE_ARTIFACTS')
    parser=c.load_module('e5_protocol_audit_v2.py');rawaudit=parser.Audit();rows={role:parser.read_events(rawaudit,ROOT,role+'.log') for role in ('A','B','C')}
    daemon=parser.read_events(rawaudit,ROOT,'daemon.trace.log');a.inputs.update(rawaudit.inputs);a.errors.extend(rawaudit.errors)
    for role in ('B','C'):a.need([r.get('event') for r in rows[role]]==['cpu_preload_begin','cpu_ready'],'B_C_ONLY_CPU_PRELOAD',role)
    a.need(not any(r.get('event_type') in ('migration_start','migration_end','bounded_migration_cycle') for r in daemon+sum(rows.values(),[])),'NO_MIGRATION_ATTEMPT')
    complete=[r for r in daemon if r.get('event_type')=='e5_cohort' and r.get('phase')=='complete']
    a.need([r['action'] for r in complete]==['open'],'ONLY_OPEN_COMPLETED')
    clean=completion['cleanup'];a.need(completion['status']=='FAIL' and clean['status']=='PASS' and clean['exit_codes']==dict(A=-15,B=-15,C=-15)
        and clean['registered_clients_empty'] is True and clean['shm_name_exists'] is False,'PRESERVED_FAILURE_OWNED_CLEANUP')
    drain=clean['client_drain'];a.need(drain['status']=='PASS' and drain['last_observation']['exit_code']==0 and json.loads(drain['last_observation']['output'])==[],'RAW_FINAL_REGISTRY_DRAIN')
    report=dict(schema='e5-calibration04-resource-failure-classification-v1',status='PASS_CLASSIFICATION' if not a.errors and not a.missing else 'FAIL_ANALYSIS',
        original_case_status='FAIL',formal_eligible=False,classification='WINDOWS_RUNTIME_1GIB_GUARD_FAILURE_DURING_A_WARMUP',errors=a.errors,missing=a.missing,
        denominator=dict(resource_attempts=144,successful_complete_samples=143,failed_fresh_Windows_samples=1,failed_sample_GPU_WSL_query='NOT_ISSUED_AFTER_WINDOWS_FAILURE'),
        failure=dict(phase=failed['phase'],host_available_bytes=host['available_bytes'],floor_bytes=host['minimum_bytes'],deficit_bytes=host['minimum_bytes']-host['available_bytes'],
            fresh_roundtrip_ns=host['roundtrip_ns'],vmmem_working_set_bytes=response['vmmem_working_set_bytes'],
            last_success_host_available_bytes=prior['windows']['available_bytes'],last_success_wsl_available_bytes=prior['resources']['mem_available_bytes'],
            last_success_gpu_free_bytes=prior['resources']['gpu_free_bytes'],last_success_managed_resident_bytes=prior['resident_managed_bytes']),
        startup=dict(observed_order='PASS_THROUGH_OPEN_AND_A_PERMIT',stages=[r['stage'] for r in receipt['events']],
            daemon_pre_start_available_bytes=receipt['events'][0]['sample']['windows_available_bytes'],daemon_post_start_available_bytes=receipt['events'][1]['sample']['windows_available_bytes'],
            all_CPU_ready_available_bytes=receipt['events'][2]['sample']['windows_available_bytes'],
            published_startup_v2_result='INCOMPLETE_EVIDENCE because B permit was never issued; original report retained, no gate upgraded'),
        role_trace_counts={role:dict(Counter(r.get('event_type',r.get('event')) for r in group)) for role,group in rows.items()},
        missing_work='A warm readiness not reached; B/C never received GPU permission; no measurement epoch, C arrival, training trajectory or migration.',
        cleanup=clean,prefix_resource_audit=prefix.observations.get('resources'),inputs_sha256=a.inputs,analyzer_sha256=c.sha_file(__file__),
        interpretation='Startup ordering worked through Open; the preserved run failed a real fresh runtime host-memory guard. This is not a pre-start4GiB miss, a CUDA managed-budget pressure proof, or an observed migration/numerical failure. No missing query is synthesized.')
    output=ROOT/'independent-failure-classification-v1.json';output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:report[k] for k in ('status','classification','errors','missing','failure','startup')}))


if __name__=='__main__':main()
