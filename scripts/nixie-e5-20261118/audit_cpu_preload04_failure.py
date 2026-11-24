"""Classify the preserved CPU-preload04 resource failure, without promoting the case."""
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent/'e5-cohort-cpu-preload-04'
EXPECTED='9479e54d32a8b7c0f59c7360df8db88e2cc9f1da02b5a9e5359f4224916859a3'
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def js(name):return json.loads((ROOT/name).read_text(encoding='utf-8-sig'))
def jl(name):return [json.loads(line) for line in (ROOT/name).read_text(encoding='utf-8-sig').splitlines() if line]

def main():
    errors=[]
    def need(value,label):
        if not value:errors.append(label)
    design=js('design.json');completion=js('completion.json');startup=js('startup-order-v3.json')
    inputs=js('input-freeze.json');hosts=jl('host-memory-checks.jsonl');samples=jl('resource-samples.jsonl')
    whole=js('independent-whole-case-audit-v5.json')
    need(sha(ROOT/'input-freeze.json')==EXPECTED==design['input_freeze_sha256'],'EXTERNAL_INPUT_IDENTITY')
    need(completion['design_sha256']==sha(ROOT/'design.json'),'COMPLETION_DESIGN_IDENTITY')
    need(design['phase']==completion['phase']=='cpu_preload' and completion['status']=='FAIL'
         and completion['resource_status']=='FAIL' and completion['workload_status']=='NOT_COMPLETED','ORIGINAL_RESOURCE_FAILURE')
    need(len(hosts)==len(samples)==1,'SINGLE_INITIAL_SAMPLE_DENOMINATOR')
    host,sample=hosts[0],samples[0]
    need(sample['phase']=='fresh_start' and sample['number']==1 and sample['status']=='FAIL'
         and host['status']=='FAIL' and host['minimum_bytes']==4*1024**3
         and host['available_bytes']==host['response']['available_bytes']<host['minimum_bytes'],'ORIGINAL_FLOOR_REACHED')
    need(host['request']['nonce']==host['response']['nonce'] and host['mismatched_response_nonces']==[]
         and host['roundtrip_ns']==host['finish_monotonic_ns']-host['start_monotonic_ns']<=3*10**9
         and host['deadline_monotonic_ns']==host['start_monotonic_ns']+3*10**9,'FRESH_UNIQUE_NONCE')
    ordered=[sample['start_ns'],host['start_monotonic_ns'],host['request_published_monotonic_ns'],
             host['response_received_monotonic_ns'],host['finish_monotonic_ns'],sample['end_ns'],completion['completed_monotonic_ns']]
    need(ordered==sorted(ordered),'FAILURE_EVENT_ORDER')
    clean=completion['cleanup']
    need(clean['status']=='PASS' and clean['owned_worker_identities']==clean['owned_daemon_identities']=={}
         and completion['exit_codes']==clean['exit_codes']=={} and clean['registered_clients_empty'] is True
         and clean['shm_name_exists'] is False,'NO_OWNED_PROCESS_AND_CLEANUP')
    need(startup['events']==[] and startup['daemon_start'] is None,'NO_DAEMON_START_STAGE')
    absent=['launch-commands.jsonl','cpu-ready-identities.json','cohort-config.json','gpu-driver-identity.json',
            'A.gpu-allow.json','B.gpu-allow.json','C.gpu-allow.json']
    need(all(not (ROOT/name).exists() for name in absent),'NO_WORKER_OR_APPLICATION_GPU_LAUNCH_ARTIFACT')
    need(not whole['errors'] and whole['status']=='INCOMPLETE_EVIDENCE' and whole['formal_eligible'] is False,'PRESERVED_WHOLE_AUDIT_LIMITATION')
    for relative,digest in whole['inputs_sha256'].items():need(sha(ROOT/relative)==digest,'WHOLE_PREFIX_INPUT_CHANGED:'+relative)
    files=['design.json','completion.json','input-freeze.json','profile.json','startup-order-v3.json',
           'host-memory-checks.jsonl','resource-samples.jsonl','error.log','independent-whole-case-audit-v5.json']
    report=dict(schema='e5-cpu-preload04-independent-failure-classification-v1',
                status='FAIL_CLASSIFICATION' if errors else 'PASS_CLASSIFICATION',errors=errors,original_case_status='FAIL',
                classification='PRELAUNCH_FRESH_WINDOWS_4GIB_RESOURCE_FLOOR',formal_eligible=False,
                application_workers_launched=0,owned_daemons_started=0,completed_cpu_preload_roles=0,
                observed_windows_available_bytes=host['available_bytes'],required_bytes=host['minimum_bytes'],
                deficit_bytes=host['minimum_bytes']-host['available_bytes'],nonce_roundtrip_ns=host['roundtrip_ns'],
                vmmem_working_set_bytes=host['response']['vmmem_working_set_bytes'],cleanup_status=clean['status'],
                input_freeze_sha256=EXPECTED,inputs_sha256={name:sha(ROOT/name) for name in files},checker_sha256=sha(__file__),
                whole_audit='Original v5 report preserved INCOMPLETE_EVIDENCE because the driver-identity query was never reached. This classifier preserves the observed execution FAIL.',
                scope='No application GPU/workload/core protocol was executed. This is neither numerical failure nor evidence of successful CPU preload or smaller-model feasibility.')
    (ROOT/'independent-failure-classification-v1.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({key:report[key] for key in ('status','classification','original_case_status','errors')}))
    return 0 if not errors else 1

if __name__=='__main__':raise SystemExit(main())
