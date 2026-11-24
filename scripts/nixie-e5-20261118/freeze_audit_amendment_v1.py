"""Record an additive offline-auditor correction; never launch or rerun a cell."""
import ast
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

HERE=Path(__file__).resolve().parent
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def binding(path):
    path=Path(path).resolve();value=path.as_posix()
    if value[1:3]==':/':value='/mnt/'+value[0].lower()+value[2:]
    return dict(path=value,sha256=sha(path))
def need(value,message):
    if not value:raise ValueError(message)
def new_json(path,value):
    with path.open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    print(json.dumps(binding(path)))
def main():
    plan_path=HERE/'e5-final6-pilot-plan-frozen-v1.json';plan=js(plan_path)
    need(sha(plan_path)=='ea11b01c18142690288a1c3560a90f4a012e99db4f2f689b01c4251f770352e4','Original pilot plan changed')
    case=HERE/'e5-cohort-pilot-r1-steady-wait-01'
    old_path=case/'independent-cohort-audit-v9.json';new_path=case/'independent-cohort-audit-v10.json'
    old=js(old_path);new=js(new_path)
    need(old['status']=='FAIL' and old['errors']==[dict(code='restore_schedule_FAILED',detail='CPU probe/wait cannot claim a B restore operation')]
         and not old['missing'] and not old['scene_missing'],'Historical rejection is not the one reviewed defect')
    need(new['status']=='PASS' and new['phase']=='pilot' and new['executed_hard_gates_passed'] is True
         and not new['errors'] and not new['missing'] and not new['scene_missing'],'Same original first cell must independently PASS before resuming')
    need(new['checker_sha256']==sha(HERE/'e5_cohort_audit_v10.py'),'New report checker is not the actual fixed checker')
    shared=set(old['inputs_sha256'])&set(new['inputs_sha256'])
    need(all(old['inputs_sha256'][key]==new['inputs_sha256'][key] for key in shared),'Previously audited raw inputs changed')
    need(js(case/'design.json')['script_sha256']==plan['runtime_identity']['script_sha256'],'Executed runtime differs from original plan')
    for name,record in plan['runtime_identity']['script_bindings'].items():
        need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Frozen runtime changed: '+name)
    for record in plan['external_bindings']['profiles'].values():
        need(sha(HERE/record['path'].rsplit('/',1)[-1])==record['sha256'],'Frozen scientific profile changed')
    dependencies=None
    for node in ast.parse((HERE/'e5_cohort_audit_v10.py').read_text(encoding='utf-8')).body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='DEPENDENCIES' for t in node.targets):dependencies=ast.literal_eval(node.value)
    need(dependencies and all(sha(HERE/name)==digest for name,digest in dependencies.items()),'New whole checker dependency identity changed')
    for original,revised in [('e5_formal_metadata_audit_v1.py','e5_formal_metadata_audit_v2.py'),('e5_formal_manifest_builder_v2c.py','e5_formal_manifest_builder_v2d.py')]:
        need((HERE/original).read_bytes().replace(b'e5_cohort_audit_v9.py',b'e5_cohort_audit_v10.py')==(HERE/revised).read_bytes(),'Unexpected metadata/builder logic change')
    replacements={name:binding(HERE/file) for name,file in dict(whole_case_checker='e5_cohort_audit_v10.py',restore_scene_checker='e5_restore_schedule_audit_v2.py',formal_metadata_checker='e5_formal_metadata_audit_v2.py',formal_manifest_builder='e5_formal_manifest_builder_v2d.py').items()}
    amendment=dict(schema='e5-final6-audit-amendment-v1',status='FROZEN_OFFLINE_AUDIT_CORRECTION',created_utc=datetime.now(timezone.utc).isoformat(),
        original_plan=binding(plan_path),reason='The wait controller correctly wrote NOT_APPLICABLE_WAIT with zero selections and dispatches. The old offline checker rejected file existence as if it proved a restore command. The new checker validates the strict non-applicable record and the absence of actual restore operations.',
        original_stop_honored=True,historical_rejection_preserved=True,no_case_rerun_or_replacement=True,
        replacement_components=replacements,whole_checker_dependency_sha256=dependencies,runtime_identity=plan['runtime_identity'],
        profiles=plan['external_bindings']['profiles'],original_case_matrix=plan['cases'],original_outcome_policy=plan['outcome_policy'],
        first_case_reaudit=dict(case_id='e5-pilot-r1-steady-wait',original_case_root=plan['cases'][0]['root'],old_report=binding(old_path),old_status='FAIL',new_report=binding(new_path),new_status='PASS',shared_raw_input_hashes_verified=len(shared)),
        resume_original_remaining_cells=True,remaining_case_ids=[row['case_id'] for row in plan['cases'][1:]],
        resume_condition='Same original first case independently PASS under corrected offline checker; no execution, numerical, protocol, resource, ownership, cleanup or required-scene failure is waived.',
        changed_scientific_parameters=False,changed_runtime=False,changed_case_denominator=False,formal_launch_authorized=False,
        formal_gate_requirement='All six original cells and all original pressure/scene/resource/numerical gates must PASS; final raw replay binds this amendment and actual corrected checker identities.',
        validation=dict(metadata_and_builder_cpu_tests=27,metadata_and_builder_only_diff='Exact whole-checker dependency key v9 to v10; old key cannot alias the corrected checker',runtime_six_hashes_equal_original=True,profiles_equal_original=True,all_new_whole_dependencies_verified=True),
        creator=binding(__file__))
    new_json(HERE/'e5-final6-audit-amendment-v1.json',amendment)
if __name__=='__main__':main()
