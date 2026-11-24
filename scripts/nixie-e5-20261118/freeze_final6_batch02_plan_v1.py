"""Prospectively freeze a complete fresh six-cell batch after batch01 failure."""
import copy,hashlib,json
from datetime import datetime,timezone
from pathlib import Path
HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def js(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def binding(p):
    p=Path(p).resolve();v=p.as_posix()
    if v[1:3]==':/':v='/mnt/'+v[0].lower()+v[2:]
    return dict(path=v,sha256=sha(p))
def need(ok,msg):
    if not ok:raise ValueError(msg)
def main():
    original=HERE/'e5-final6-pilot-plan-frozen-v1.json'
    need(sha(original)=='ea11b01c18142690288a1c3560a90f4a012e99db4f2f689b01c4251f770352e4','Original plan changed')
    prior=HERE/'e5-final6-batch01-outcome-v1.json';outcome=js(prior)
    need((outcome['planned'],outcome['passed'],outcome['failed'],outcome['unexecuted'])==(6,1,1,4),'Original failed denominator not retained')
    plan=copy.deepcopy(js(original));plan.update(batch_id='batch02',created_utc=datetime.now(timezone.utc).isoformat(),status='FROZEN_PILOT_EXECUTION_PLAN')
    amendment=js(HERE/'e5-final6-audit-amendment-v1.json')
    for key in ('whole_case_checker','restore_scene_checker','formal_metadata_checker'):
        plan['external_bindings']['components'][key]=amendment['replacement_components'][key]
    plan['whole_checker_dependency_sha256']=amendment['whole_checker_dependency_sha256']
    for key,record in plan['runtime_identity']['script_bindings'].items():
        need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Runtime changed: '+key)
    for record in plan['external_bindings']['profiles'].values():need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Profile changed')
    for row in plan['cases']:
        row['batch_id']='batch02';row['execution_case_id']=row['case_id'].replace('e5-pilot-r1-','e5-pilot-batch02-r1-')
        for key in ('root','mirror_root'):
            need(row[key].endswith('-01'),'Unexpected original root');row[key]=row[key][:-3]+'-02'
        root_name=row['root'].rsplit('/',1)[-1]
        need(not (HERE/root_name).exists(),'New case mirror already exists')
        launch_path=HERE/(root_name+'-launch-v1.json');launch=js(launch_path)
        need(launch['case_name']==root_name and launch['phase']=='pilot' and launch['arrival']==row['arrival'] and launch['strategy']==row['strategy'] and launch['repeat']==1,'New launch cell mismatch')
        need(launch['bindings']['controller']['sha256']==plan['runtime_identity']['script_sha256']['controller'],'Launch runtime changed')
        need(launch['bindings']['profile']['sha256']==row['profile_sha256'],'Launch profile changed')
        row['launch_binding']=binding(launch_path)
    plan['outcome_policy']['initial_outcomes']={row['execution_case_id']:'UNEXECUTED' for row in plan['cases']}
    plan['outcome_policy']['batch_id']='batch02'
    plan['outcome_policy']['prior_batch_replacements_allowed']=False
    plan['plan_freeze'].update(method='Exclusive prospective batch02 plan with all six fresh roots; unchanged order, scientific profiles, core and six runtime scripts.',parent_plan=binding(original),prior_batch_outcome=binding(prior),audit_amendment=binding(HERE/'e5-final6-audit-amendment-v1.json'))
    plan['prior_batch_preservation']=dict(plan=binding(original),outcome=binding(prior),planned=6,passed=1,failed=1,unexecuted=4,reuse_any_prior_case_as_new_batch_result=False)
    plan['identity_policy']=dict(case_id='Stable logical cell required by frozen runtime admission.',execution_case_id='Unique batch02 execution identity; always bound together with batch_id and exact root.',new_batch_id='batch02',all_six_exact_roots_required=True,mixing_batches_forbidden=True)
    plan['final_raw_adapter_pending'].update(status='BATCH02_ADAPTER_IN_PREPARATION',path=None,sha256=None,future_binding='Bind a reviewed new adapter and this exact batch02 plan SHA in later evidence; no future SHA is invented.')
    plan['verification_at_plan_freeze'].update(CPU_preload_results='Previously passed exact controller/profile CPU gates are separately bound in new launch files; no workload run is reused.',all_six_new_launch_cells_bound=True,all_six_mirrors_absent=True,all_six_runtime_and_profile_hashes_equal_original=True)
    plan['resource_context']=dict(change='User closed currently unused applications before this prospective batch.',reported_Windows_available_bytes=7075844096,all_original_resource_floors_unchanged=True,per_case_fresh_guards_still_required=True)
    plan['creator']=binding(__file__)
    target=HERE/'e5-final6-pilot-batch02-plan-v1.json'
    with target.open('x',encoding='utf-8') as stream:json.dump(plan,stream,indent=2);stream.write('\n')
    print(json.dumps(binding(target)))
    print(json.dumps([dict(case_id=r['case_id'],execution_case_id=r['execution_case_id'],root=r['root']) for r in plan['cases']]))
if __name__=='__main__':main()
