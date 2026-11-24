"""Freeze fresh batch03 and external stable-host admission; no workload launch."""
import copy,hashlib,json
from datetime import datetime,timezone
from pathlib import Path
HERE=Path(__file__).resolve().parent
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def binding(path):
    path=Path(path).resolve();v=path.as_posix()
    if v[1:3]==':/':v='/mnt/'+v[0].lower()+v[2:]
    return dict(path=v,sha256=sha(path))
def need(ok,message):
    if not ok:raise ValueError(message)
def main():
    parent=HERE/'e5-final6-pilot-batch02-plan-v1.json'
    need(sha(parent)=='229ed60f953196751b32ee9ac964a9142c2dd10557993b7a7b87c3205ae50a15','Parent batch02 plan changed')
    plan=copy.deepcopy(js(parent));prior=[]
    for batch,counts in [('01',(6,1,1,4)),('02',(6,3,1,2))]:
        path=HERE/f'e5-final6-batch{batch}-outcome-v1.json';value=js(path)
        actual=tuple(value[key] for key in ('planned','passed','failed','unexecuted')) if batch=='01' else (value['planned'],value['counts']['PASS'],value['counts']['FAIL'],value['counts']['UNEXECUTED_DEPENDENT_BATCH_STOP'])
        need(actual==counts,'Prior batch denominator differs')
        prior.append(dict(batch_id='batch'+batch,outcome=binding(path),planned=counts[0],passed=counts[1],failed=counts[2],unexecuted=counts[3],reuse_any_case_as_new_batch_result=False))
    for name,record in plan['runtime_identity']['script_bindings'].items():need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Runtime changed: '+name)
    for record in plan['external_bindings']['profiles'].values():need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Scientific profile changed')
    plan.update(batch_id='batch03',created_utc=datetime.now(timezone.utc).isoformat(),status='FROZEN_PILOT_EXECUTION_PLAN')
    for row in plan['cases']:
        row['batch_id']='batch03';row['execution_case_id']=row['case_id'].replace('e5-pilot-r1-','e5-pilot-batch03-r1-')
        for key in ('root','mirror_root'):
            need(row[key].endswith('-02'),'Parent case is not batch02');row[key]=row[key][:-3]+'-03'
        need(not (HERE/row['root'].rsplit('/',1)[-1]).exists(),'New case mirror already exists')
        row.pop('launch_binding',None);row['launch_binding_policy']='Separate immutable external launch receipt before execution; no future hash invented.'
    plan['outcome_policy']['batch_id']='batch03'
    plan['outcome_policy']['initial_outcomes']={row['execution_case_id']:'UNEXECUTED' for row in plan['cases']}
    plan['outcome_policy']['automatic_retries_allowed']=False
    plan['outcome_policy']['external_wait_timeout']='No WSL/controller/case directory is started; the cell remains UNEXECUTED and may await a later external wait invocation. Preserve each wait receipt.'
    plan['plan_freeze'].update(method='Exclusive prospective batch03 plan: all six fresh roots, no prior result reuse, external host-memory stability wait before the unchanged original runner.',parent_plan=binding(parent),prior_batch_outcome=prior[1]['outcome'])
    plan.pop('prior_batch_preservation',None);plan['prior_batches_preserved']=prior
    plan['identity_policy']['new_batch_id']='batch03';plan['identity_policy']['execution_case_id']='Unique batch03 execution identity, always bound with batch_id and exact -03 root.'
    wrapper=HERE/'wait_host_then_launch_v1.ps1'
    need(sha(wrapper)=='335ce0e1b3c5427d49d5016d1569d5ea0993ec50016992788ee5ab5a82287681','Reviewed external wrapper changed')
    policy=dict(schema='e5-external-stable-host-admission-v1',scope='Before invoking the unchanged original runner or starting WSL for a case.',minimum_Windows_available_bytes=6979321856,
        continuous_qualifying_seconds=30,maximum_wait_seconds_per_invocation=180,comparison='available_bytes >= minimum_Windows_available_bytes',
        observations='Windows available-memory samples every approximately 2 seconds; every sample throughout the elapsed 30-second window must meet the floor. This is a sampled stability gate, with the existing fresh-start and runtime guards retained.',
        below_floor_resets_continuous_window=True,deadline_without_stability='Do not invoke WSL/controller or create a case directory. Preserve external waiting observations. Logical cell remains UNEXECUTED.',
        resumed_wait_is_not_an_application_retry=True,all_existing_runtime_guards_unchanged=True,no_automatic_retry_of_started_case=True,
        stable_wait_never_uses_application_results=True,no_application_parameters_or_arrivals_changed=True,
        implementation_binding=binding(wrapper),implementation_review='Read-only review: CreateNew observation log, below-floor reset, no WSL launch on timeout, original runner invoked only after stability check.')
    plan['external_host_admission_policy']=policy
    plan['pilot_admission_requirements']['external_host_stability_wait_required']=True
    plan['final_raw_adapter_pending'].update(status='BATCH03_FINAL_BINDINGS_NOT_PREPARED',path=None,sha256=None,future_binding='Only after actual six-cell evidence is available, prepare batch03 offline binding versions. Existing batch02 formal binding tools do not authorize this new batch.')
    plan['verification_at_plan_freeze'].update(all_six_new_launch_cells_bound=False,all_six_mirrors_absent=True,all_six_runtime_and_profile_hashes_equal_original=True,CPU_preload_results='Previously passed exact-runtime/profile CPU preloads remain references; each later launch independently binds its exact preload gate.')
    plan['resource_context']=dict(change='Wait for Windows host available memory to remain at least 6.5 GiB for 30 consecutive seconds before every original runner invocation.',all_original_resource_floors_unchanged=True,per_case_fresh_guards_still_required=True,no_gpu_or_workload_result_selection=True)
    plan['creator']=binding(__file__)
    target=HERE/'e5-final6-pilot-batch03-plan-v1.json'
    with target.open('x',encoding='utf-8') as stream:json.dump(plan,stream,indent=2);stream.write('\n')
    print(json.dumps(binding(target)))
if __name__=='__main__':main()
