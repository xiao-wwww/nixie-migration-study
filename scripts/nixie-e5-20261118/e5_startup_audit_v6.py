"""Independent startup-order gate for v4c direct-I/O controller, additive to frozen full v8 audit.

Pre-daemon Windows floor remains 4GiB. Post-daemon and CPU preload use the
unchanged 1GiB runtime floor. A startup PASS neither proves workload correctness
nor promises 4GiB remains at the later application GPU permit.
"""
import argparse
import importlib.util
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
WHOLE_SHA='1290aa8f532c886b7951ec3b5932a83de696f2f5a330e618874149beecc066a4'
import hashlib
if hashlib.sha256((HERE/'e5_cohort_audit_v8.py').read_bytes()).hexdigest()!=WHOLE_SHA:
    raise RuntimeError('Frozen whole-case v8 dependency changed')
spec=importlib.util.spec_from_file_location('e5_startup_base',HERE/'e5_cohort_audit_v8.py')
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
GIB=1024**3


def verify_structure(a,receipt,cpu,samples):
    events=receipt['events'];phase=receipt['phase'];by_number={r['number']:r for r in samples}
    a.need(receipt['schema']=='e5-startup-order-v3' and receipt['policy']['version']==3
           and receipt['policy']['post_daemon_windows_floor_bytes']==GIB,'STARTUP_POLICY')
    a.need(len(by_number)==len(samples),'STARTUP_RESOURCE_SAMPLE_UNIQUE')
    for event in events:
        if 'sample' not in event:continue
        mini=event['sample'];raw=by_number[mini['number']]
        expected=dict(number=raw['number'],phase=raw['phase'],start_ns=raw['start_ns'],end_ns=raw['end_ns'],
            windows_minimum_bytes=raw['windows']['minimum_bytes'],windows_available_bytes=raw['windows']['available_bytes'])
        a.need(mini==expected and raw['status']=='PASS','STARTUP_RAW_SAMPLE_BINDING',event['stage'])
        a.chain([raw['start_ns'],raw['end_ns'],event['monotonic_ns']],'STARTUP_STAGE_SAMPLE')
        a.need(event['registry_observed']==raw.get('inventory',[]),'STARTUP_RAW_REGISTRY_BINDING',event['stage'])
    if phase=='cpu_preload':
        a.need([r['stage'] for r in events]==['cpu_probe_all_ready'] and receipt['daemon_start'] is None,'CPU_PROBE_STARTUP_DENOMINATOR')
        if len(events)==1:
            event=events[0]
            a.need(not event['manifest_exists'] and event['manifest_sha256'] is None and event['daemon_identities']=={}
                   and event['registry_observed']==[],'CPU_PROBE_DAEMON_MANIFEST_ABSENCE')
            a.chain([max(r['monotonic_ns'] for r in cpu.values()),event['monotonic_ns']],'CPU_PROBE_READY_OBSERVED')
        return
    expected=['before_daemon','daemon_unopened','all_cpu_ready_unopened','manifest_published','open_complete_zero_registry']
    if not a.need([r['stage'] for r in events]==expected,'STARTUP_STAGE_DENOMINATOR'):return
    before,after,ready,published,opened=events;start=receipt['daemon_start']
    a.need(start['status']=='PASS' and start['manifest_absent_at_begin'] is True,'ACTUAL_DAEMON_START_SUCCEEDED')
    a.need(0<=start['begin_ns']-before['sample']['end_ns']<=3*10**9,'DAEMON_START_PREFLIGHT_AGE')
    a.chain([before['sample']['end_ns'],before['monotonic_ns'],start['begin_ns'],start['end_ns'],after['sample']['start_ns'],after['monotonic_ns'],
        min(r['monotonic_ns'] for r in cpu.values()),max(r['monotonic_ns'] for r in cpu.values()),ready['monotonic_ns'],
        published['monotonic_ns'],opened['open_completed_monotonic_ns'],opened['inventory_completed_monotonic_ns'],opened['monotonic_ns']], 'ACTUAL_STARTUP_ORDER')
    a.need(before['daemon_identities']=={} and len(after['daemon_identities'])==1 and after['daemon_identities']==ready['daemon_identities']==start['daemon_identities']
           and str(start['daemon_pid']) in after['daemon_identities'],'STARTUP_DAEMON_GENERATION')
    for event,floor in ((before,4*GIB),(after,GIB),(ready,GIB)):
        a.need(event['manifest_exists'] is False and event['manifest_sha256'] is None
               and event['sample']['windows_minimum_bytes']==floor and event['sample']['windows_available_bytes']>=floor,'STARTUP_DECLARED_FLOOR_OR_MANIFEST',event['stage'])
    for event in (after,ready):
        a.need(by_number[event['sample']['number']].get('inventory')==[] and event['registry_observed']==[], 'CLOSED_DAEMON_REAL_REGISTRY_EMPTY',event['stage'])
        a.need(event['state_expected_from_frozen_source']=='Unopened' and event['state_observed_via_cohort_rpc'] is False,'UNOPENED_SCOPE_NOT_OVERSOLD')
    a.need(published['manifest_exists'] is True and opened['manifest_exists'] is True and published['manifest_sha256']==opened['manifest_sha256']
           and opened['registry_observed']==[],'CONFIG_PUBLICATION_OPEN_BINDING')


def audit_case(root,expected_freeze_sha256):
    a=c.Audit(root);phase=None;case_status=None
    try:
        design=a.js('design.json');freeze=a.js('input-freeze.json');completion=a.js('completion.json');case_status=completion['status'];phase=design['phase']
        a.need(a.inputs['input-freeze.json']==expected_freeze_sha256==design['input_freeze_sha256'] and completion['design_sha256']==a.inputs['design.json'],'STARTUP_EXTERNAL_FREEZE')
        a.need(freeze['script_sha256']==design['script_sha256'] and design['script_files']['controller']=='e5_cohort_case_v4c.py','STARTUP_CONTROLLER_PROFILE')
        a.need(hashlib.sha256(a.raw('scripts-snapshot/e5_cohort_case_v4c.py')).hexdigest()==freeze['script_sha256']['controller'],'STARTUP_FROZEN_CONTROLLER_BYTES')
        receipt=a.js('startup-order-v3.json');cpu=a.js('cpu-ready-identities.json');samples=a.jl('resource-samples.jsonl')
        a.need(receipt['phase']==phase and receipt['policy']==design['startup_order'] and set(cpu)=={'A','B','C'},'STARTUP_DESIGN_IDENTITY')
        verify_structure(a,receipt,cpu,samples)
        protocol=c.load_module('e5_protocol_audit_v3.py');sub=protocol.Audit()
        if phase=='cpu_preload':
            a.need(not a.path('cohort-config.json').exists() and not a.path('daemon-start-call-v3.json').exists() and not a.path('daemon.trace.log').exists(),'CPU_PROBE_ABSENCE_ARTIFACTS')
            boundary=receipt['events'][0]['monotonic_ns']
        else:
            before,after,ready,published,opened=receipt['events'];boundary=published['monotonic_ns']
            for event in (after,ready):
                raw=a.raw(event['registry_raw_file'])
                a.need(hashlib.sha256(raw).hexdigest()==event['registry_raw_sha256'] and json.loads(raw.decode())==event['registry_observed']==[],
                       'CLOSED_DAEMON_RAW_STATUS_BYTES',event['stage'])
            a.need(a.js('daemon-start-call-v3.json')==receipt['daemon_start'],'ACTUAL_START_CALL_RECEIPT')
            daemon=a.js('current-daemon.json')
            a.need(daemon['daemon_pid']==receipt['daemon_start']['daemon_pid'] and daemon['argv'][0]==design['isolated_repo']+'/target/release/nixie','STARTUP_ACTUAL_DAEMON_EXECUTABLE')
            a.chain([receipt['daemon_start']['begin_ns'],daemon['monotonic_ns'],receipt['daemon_start']['end_ns']],'DAEMON_HELPER_RETURN')
            a.js('cohort-config.json');a.need(published['manifest_sha256']==a.inputs['cohort-config.json'],'PUBLISHED_CONFIG_RAW_HASH')
            op='operations/001-open';response=a.js(op+'/response.json');command=a.js(op+'/command.json');request=a.js(op+'.request.json')
            a.need(request['action']=='open' and request['sequence']==1 and response['active_pids']==[]
                   and response['state']=='loading_ab' and response['completed_monotonic_ns']==opened['open_completed_monotonic_ns'],'FIRST_OPEN_EMPTY_ACTIVE_SET')
            a.chain([published['monotonic_ns'],command['start_ns'],response['completed_monotonic_ns'],command['end_ns'],opened['monotonic_ns']],'PUBLISH_BEFORE_OPEN')
            paths=list(a.path('inventories').glob('*-opened_zero_gpu/response.json'))
            if len(paths)!=1:raise ValueError('Unique opened-zero inventory receipt missing')
            inventory=a.js(str(paths[0].relative_to(a.root)))
            a.need(inventory['registered_pids']==[] and inventory['observations']==[] and inventory['state']=='loading_ab'
                   and inventory['completed_monotonic_ns']==opened['inventory_completed_monotonic_ns'],'OPEN_RAW_ZERO_INVENTORY')
            for role in ('A','B'):
                permit=a.js(role+'.gpu-allow.json');a.chain([opened['monotonic_ns'],permit['monotonic_ns']],'PERMIT_AFTER_STARTUP_GATE')
        for role in cpu:
            rows=protocol.read_events(sub,a.root,role+'.log');begins=[r for r in rows if r.get('event')=='cpu_preload_begin']
            a.need(len(begins)==1 and cpu[role]['cuda_initialized'] is False and cpu[role]['application_cuda_api_calls']==0,'CPU_PRELOAD_ACTUAL_MARKERS',role)
            if phase!='cpu_preload' and begins:a.chain([receipt['events'][1]['monotonic_ns'],begins[0]['monotonic_ns'],cpu[role]['monotonic_ns']],'DAEMON_BEFORE_CPU_PRELOAD')
            forbidden=[r for r in rows if r.get('monotonic_ns',boundary+1)<boundary and (r.get('event_type') in ('allocation_map','e5_credit','e5_sidecar','e5_initialization') or str(r.get('event_type','')).startswith(('hybrid_api_','cublas_')))]
            a.need(not forbidden,'WORKER_GPU_BACKEND_BEFORE_CONFIG',role)
        a.errors.extend(sub.errors);a.inputs.update(sub.inputs)
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:a.absent('STARTUP_EVIDENCE_MISSING_OR_MALFORMED',repr(exc))
    return dict(schema='e5-startup-order-independent-audit-v6',status='FAIL' if a.errors else 'INCOMPLETE_EVIDENCE' if a.missing else 'PASS',
        scope='STARTUP_ORDER_ONLY',case_status=case_status,phase=phase,full_case_eligible=False,errors=a.errors,missing=a.missing,
        inputs_sha256=a.inputs,checker_sha256=c.sha_file(__file__),whole_case_dependency_sha256=WHOLE_SHA,
        limitations=['Actual daemon pre-start >=4GiB; post-start/runtime >=1GiB. No claim of >=4GiB at application GPU permission.',
                    'Unopened before Open is the frozen source state, not an independently queried cohort-state response.',
                    'Does not certify later training, migration, total peak capacity, cleanup or formal budget.'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--input-freeze-sha256',required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();result=audit_case(args.root,args.input_freeze_sha256);args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:result[k] for k in ('status','phase','errors','missing')}));raise SystemExit(0 if result['status']=='PASS' else 1)
