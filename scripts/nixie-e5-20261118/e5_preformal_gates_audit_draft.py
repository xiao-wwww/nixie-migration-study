"""CPU-only draft raw E5 six-pilot and managed-budget adapter.

This draft never authorizes formal execution. Run its expensive raw evaluation
only after GPU work stops. A future reviewed version may freeze the resulting
small admission receipt; per-case admission need not reread all pilot payloads.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
MIB=1024**2
IDENTITIES={(1,arrival,strategy) for arrival in ('steady','burst') for strategy in ('wait','global','local')}
DEPENDENCIES={
    'e5_cohort_audit_v5.py':'07c5e849031d85c72a19d6f34e74f3afc1c77ba7a9bb5c900722486edb156a1b',
    'e5_protocol_audit_v2.py':'ff50b342aab493708cef4ed90fe14d14204f8f7346701c0c6171db93354b6536',
    'e5_calibration_analysis.py':'617c4086447298e485769af4fd3853aa4983aa01c1d3cee5c44db2d1f63e1332',
    'e5_startup_audit_v4.py':'1d542c30356b761cc69e77b1e9de4c083a648d94134f5c685283623dbead610e',
}

def sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(MIB),b''):digest.update(block)
    return digest.hexdigest()

def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def integer(value,minimum=0):return type(value) is int and value>=minimum
def check(value,message):
    if not value:raise ValueError(message)

def module(name):
    path=HERE/name
    check(sha(path)==DEPENDENCIES[name],'Frozen independent dependency changed: '+name)
    spec=importlib.util.spec_from_file_location('e5_preformal_'+path.stem,path)
    result=importlib.util.module_from_spec(spec);sys.modules[spec.name]=result;spec.loader.exec_module(result)
    return result

def bound_path(binding,anchor):
    """Only an explicit artifact path or its explicit mirror, always hash-bound."""
    candidates=[binding['path']]
    if binding.get('mirror_path'):candidates.append(binding['mirror_path'])
    paths=[Path(item) if Path(item).is_absolute() else Path(anchor)/item for item in candidates]
    existing=[path.resolve() for path in paths if path.is_file()]
    check(bool(existing),'Bound artifact is absent; no uncontrolled basename search')
    check(all(sha(path)==binding['sha256'] for path in existing),'Bound artifact SHA mismatch')
    return existing[0]

def raw_report(root,binding,expected_schema,expected_checker):
    """A saved report is evidence only after every bound raw input still matches."""
    relative=Path(binding['file'])
    check(not relative.is_absolute() and '..' not in relative.parts,'Unsafe pilot report path')
    path=(root/relative).resolve();check(path.is_relative_to(root),'Report escapes pilot root')
    check(sha(path)==binding['sha256'],'External pilot report SHA changed')
    report=load(path)
    check(report['schema']==expected_schema and report['checker_sha256']==expected_checker,'Independent report implementation differs')
    for name,digest in report['inputs_sha256'].items():
        target=(root/name).resolve()
        check(target.is_relative_to(root) and sha(target)==digest,'Raw pilot evidence changed: '+name)
    return report,path

def evaluate_budget(rows,selection):
    """Pure arithmetic; rows must be derived from qualified complete raw pilots.

    The upper bound is a conservative sum of per-role lifecycle maxima. The
    lower bound is per-case persistent A/C generations plus the exact held B;
    it is never a sum of unrelated A/B/C peaks or a physical-OOM assertion.
    """
    check(len(rows)==6 and {(r['repeat'],r['arrival'],r['strategy']) for r in rows}==IDENTITIES,'Exact six-pilot denominator required')
    cap=selection['managed_budget_bytes'];margin=selection['capacity_margin_bytes']
    quotas=selection['role_quota_bytes'];qm=selection['role_margin_bytes'];shm=selection['shmem_bytes']
    check(integer(cap,1) and integer(margin) and integer(shm,1) and set(quotas)==set(qm)=={'A','B','C'},'Explicit selected budget, margins and quotas required')
    check(all(integer(quotas[r],1) and integer(qm[r]) for r in quotas),'Invalid role quota or margin')
    check(max(quotas['A']+quotas[r] for r in ('B','C'))<=cap,'Core pair-quota rule exceeds selected managed cap')
    pair_upper=max(max(row['pair_upper_bytes'].values()) for row in rows)
    check(pair_upper+margin<=cap,'Complete-pair conservative upper plus margin exceeds selected cap')
    for row in rows:
        check(set(row['pair_upper_bytes'])=={'AB','AC','AB_restore'}
              and all(integer(value,1) for value in row['pair_upper_bytes'].values()),'Incomplete pair upper bounds')
        check(set(row['role_reservation_upper_bytes'])=={'A','B','C'},'Incomplete role upper bounds')
        check(all(integer(row['role_reservation_upper_bytes'][r],1)
                  and row['role_reservation_upper_bytes'][r]+qm[r]<=quotas[r] for r in quotas),'Observed full role peak plus role margin exceeds its quota')
    migrations=[]
    for row in rows:
        if row['strategy']=='wait':continue
        lower=row['ABC_counterfactual_lower_bytes'];payload=row['B_reclaimed_bytes']
        check(integer(lower,1) and integer(payload,1),'Missing same-case lower bound or B reclaim')
        check(row['shared_interval_ns'][0]<row['shared_interval_ns'][1],'No shared complete-C/A storage lifetime')
        check(row['C_total_steps']==64 and row['B_total_steps']==64 and row['A_requests']==48,'Full application workload denominator absent')
        check(row['B_positive_both_directions'] is True,'Real whole-B successful GPU/SHM roundtrip required')
        deficit=lower-cap
        check(0<deficit<=payload,'No proven positive full-training deficit safely covered by B reclaim')
        check(shm>payload+256*MIB,'Selected SHM pool violates strict whole-B plus 256MiB reserve')
        migrations.append(dict(arrival=row['arrival'],strategy=row['strategy'],counterfactual_ABC_lower_bytes=lower,
                               positive_deficit_lower_bytes=deficit,B_actual_reclaimed_bytes=payload,
                               shared_interval_ns=row['shared_interval_ns']))
    check(len(migrations)==4,'Both migration strategies in both arrival modes required')
    return dict(status='PASS_ARITHMETIC_ONLY',selected=selection,maximum_complete_pair_upper_bytes=pair_upper,
                minimum_four_case_ABC_lower_bytes=min(row['counterfactual_ABC_lower_bytes'] for row in migrations),
                migration_cases=migrations,inequality='max(full-pair conservative upper)+margin <= cap < each case same-lifetime ABC lower',
                physical_GPU_OOM_claim=False,quota_is_pressure_proof=False)

def budget_row(design,analysis):
    check(analysis['status']=='PASS_ACCOUNTING_ANALYSIS' and not analysis['errors'] and not analysis['missing'],'Unqualified raw accounting analysis')
    details=analysis['details'];prereq=details['qualification_prerequisites']
    check(prereq['protocol'] and all(prereq['role_numerics'].values()) and prereq['completed_case'],'Accounting lacks complete protocol/numerical/exit prerequisites')
    row=dict(repeat=design['repeat'],arrival=design['A']['arrival'],strategy=design['strategy'],
             pair_upper_bytes=details['pair_capacity_conservative_upper_bounds']['bytes'],
             role_reservation_upper_bytes={role:value['reservation_upper_bytes'] for role,value in details['role_lifecycle_peaks'].items()},
             A_requests=48,B_total_steps=64,C_total_steps=64)
    if design['strategy']!='wait':
        lower=details['conservative_counterfactual_ABC'];directions=details['B_direction_extent_accounting']
        check(lower['qualified'] is True and lower['counterfactual'] is True and lower['actual_ABC_execution'] is False
              and lower['serial_probe_values_summed'] is False,'Counterfactual lower-bound provenance differs')
        check(details['C_full_training_requirement']['full64_work_reported'] is True,'C initialization is not full training')
        row.update(ABC_counterfactual_lower_bytes=lower['counterfactual_keep_B_resident_ABC_lower_bytes'],
                   shared_interval_ns=lower['shared_interval_ns'],B_reclaimed_bytes=lower['B_exact_sealed_bytes'],
                   B_positive_both_directions=all(directions[direction]['all_complete'] for direction in ('evict','restore')))
    return row

def audit_raw_prerequisites(spec_path):
    """Expensive, explicit offline path. Never called by an executing controller."""
    spec_path=Path(spec_path).resolve();anchor=spec_path.parent;spec=load(spec_path)
    errors=[];missing=[];cases=[];inputs={str(spec_path):sha(spec_path)};budget=None
    try:
        check(spec['schema']=='e5-preformal-raw-input-v1','Unknown raw gate input schema')
        check(spec['status']=='FROZEN_PREDECLARED_PILOT_INPUTS' and spec['formal_launch_authorized'] is False,'Science/pilot input not frozen, or premature authorization')
        check(set(spec['profiles'])=={'steady','burst'} and len(spec['pilots'])==6,'Both profiles and six original pilots required')
        check({(row['repeat'],row['arrival'],row['strategy']) for row in spec['pilots']}==IDENTITIES,'Pilot identities duplicated or missing')
        profiles={}
        for arrival,binding in spec['profiles'].items():
            path=bound_path(binding,anchor);inputs[str(path)]=binding['sha256'];profiles[arrival]=load(path)
        selection=spec['budget_selection'];common=spec['common_identity']
        for arrival,profile in profiles.items():
            check(profile['managed_mib']*MIB==selection['managed_budget_bytes'] and profile['shmem_mib']*MIB==selection['shmem_bytes']
                  and {r:v*MIB for r,v in profile['quota_mib'].items()}==selection['role_quota_bytes'],'Final profile differs from selected budget')
            check(profile['scene_policy']['required_pending_windows']=={'wait':['wait_to_C_admission'],'global':['arrival','restore_b'],'local':['arrival','restore_b']},'Prospective actual-pending windows differ or absent')
        check(profiles['steady']['training']==profiles['burst']['training']
              and profiles['steady']['c_arrival_offset_ns']==profiles['burst']['c_arrival_offset_ns'],'Pattern comparison changed common work or C offset')
        whole_module=module('e5_cohort_audit_v5.py');startup_module=module('e5_startup_audit_v4.py');analyzer=module('e5_calibration_analysis.py')
        positive=bound_path(spec['positive_control'],anchor);build=Path(spec['build_snapshot_root']).resolve()
        rows=[]
        for item in spec['pilots']:
            root=Path(item['mirror_root']).resolve();design=load(root/'design.json')
            check(design['phase']=='pilot' and (design['repeat'],design['A']['arrival'],design['strategy'])==(item['repeat'],item['arrival'],item['strategy']),'Original final-profile pilot identity differs')
            check(sha(root/'input-freeze.json')==item['input_freeze_sha256']==design['input_freeze_sha256'],'Pilot external freeze differs')
            check(sha(root/'profile.json')==spec['profiles'][item['arrival']]['sha256']==design['profile_sha256'],'Pilot did not use exact final profile')
            for key in ('build_manifest_sha256','source_manifest_sha256','binary_sha256'):
                check(design[key]==common[key],'Pilot final implementation differs: '+key)
            for key in ('controller','worker'):
                check(design['script_sha256'][key]==common[key+'_sha256'],'Pilot final executable script differs: '+key)
            whole,saved=raw_report(root,item['whole_report'],'e5-whole-case-independent-audit-v5',DEPENDENCIES['e5_cohort_audit_v5.py'])
            startup,_=raw_report(root,item['startup_report'],'e5-startup-order-independent-audit-v4',DEPENDENCIES['e5_startup_audit_v4.py'])
            protocol,protocol_path=raw_report(root,item['protocol_report'],'e5-three-role-protocol-audit-v2',DEPENDENCIES['e5_protocol_audit_v2.py'])
            check(all(report['status']=='PASS' and not report['errors'] and not report['missing'] for report in (whole,startup,protocol)),'An original pilot hard or scene gate did not pass')
            fresh=whole_module.audit_case(root,expected_freeze_sha256=item['input_freeze_sha256'],
                positive_control_path=positive,positive_control_sha256=spec['positive_control']['sha256'],
                preload_root=Path(item['preload_mirror_root']),build_snapshot_root=build)
            check(fresh['status']=='PASS' and fresh['safety_and_numerics_passed'] is True and not fresh['scene_missing']
                  and fresh['observations']['scenario']['status']=='COVERED','Fresh independent hard/scene evaluation failed')
            fresh_start=startup_module.audit_case(root,item['input_freeze_sha256'])
            check(fresh_start['status']=='PASS','Fresh independent startup evaluation failed')
            analysis=analyzer.analyze_case(root,selection['capacity_margin_bytes'],protocol_path,item['protocol_report']['sha256'])
            rows.append(budget_row(design,analysis))
            cases.append(dict(repeat=item['repeat'],arrival=item['arrival'],strategy=item['strategy'],root=str(root),
                              whole_report_sha256=sha(saved),hard_status='PASS',scene_status='PASS',
                              independent_inputs_sha256=fresh['inputs_sha256'],accounting_inputs_sha256=analysis['inputs_sha256']))
        budget=evaluate_budget(rows,selection)
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
        errors.append(repr(exc))
    missing.append('DRAFT_ADAPTER_NOT_REVIEWED_OR_FROZEN_FOR_FORMAL_AUTHORITY')
    return dict(schema='e5-preformal-raw-draft-audit-v1',status='FAIL_DRAFT_EVALUATION' if errors else 'DRAFT_RAW_CHECKS_COMPLETE',
                formal_admission_eligible=False,formal_launch_authorized=False,errors=errors,missing=missing,
                expected_pilots=6,verified_pilots=len(cases),pilots=cases,budget=budget,
                input_bindings_sha256=inputs,checker_sha256=sha(__file__),dependency_sha256=DEPENDENCIES,
                limits=['Draft only: no promotion or run authorization.',
                        'All failed and unexecuted pilot/earlier-calibration attempts must stay in the externally frozen history ledger.',
                        'No per-case rerun of six-pilot raw hashing during formal admission; a future frozen small receipt and final raw rehash are separate stages.',
                        'CPU/model tensor digests and instrumented host-copy windows do not imply uninstrumented service gains or hardware DMA overlap.'])

def audit_formal_admission(manifest_path,gates_path,case_id,profile_path,input_freeze_path):
    """Mandatory refusal until the raw adapter and receipt contract are reviewed."""
    return dict(schema='e5-formal-admission-draft-audit-v1',status='DRAFT_EXECUTION_DISABLED',
                formal_admission_eligible=False,errors=[],missing=['FORMAL_RAW_GATE_ADAPTER_NOT_FROZEN'],checker_sha256=sha(__file__))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('spec',type=Path);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():raise RuntimeError('Preserve previous output; choose a new report path')
    report=audit_raw_prerequisites(args.spec)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(report,stream,indent=2);stream.write('\n')
    print(json.dumps({key:report[key] for key in ('status','formal_admission_eligible','expected_pilots','verified_pilots','errors','missing')}))
    raise SystemExit(2 if report['errors'] else 0)
