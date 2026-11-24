"""Apply the predeclared margins to two independent actual calibration reports.

Creates prospective profiles; does not authorize formal work or label pilot
pressure/scenes passed. Original application arrivals and all guard floors stay.
"""
import hashlib
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
WSL='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
MIB=1024**2
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def roundup(n,q):return ((n+q-1)//q)*q
def save(p,v):
    with Path(p).open('x',encoding='utf-8',newline='\n') as stream:json.dump(v,stream,indent=2);stream.write('\n')

contract=HERE/'e5-calibration-analysis-v3-method-contract.json'
assert sha(contract)=='e10ed59041c08b952563fe1101542550ed4db8a8d8f46a01550698feead1642a'
expected={
    'e5-cohort-cal-w1024-global-steady-r1-01':'88563c8e657d2f93d86ec3265ed4c22e4c3c56e9faabccc6b54c92c341fd1191',
    'e5-cohort-cal-w1024-local-steady-r1-01':'633e8ae71cbb698115e534c04e76651bab924624febade8b967937ef89717bf5'}
reports=[];bindings=[]
for case,wanted in expected.items():
    path=HERE/case/'independent-resident-pressure-audit-v2.json'
    assert sha(path)==wanted
    value=load(path)
    assert value['status']=='PASS_RAW_RESIDENT_BOUND' and not value['errors'] and not value['missing']
    assert not value['cap_selected'] and not value['formal_eligible']
    reports.append(value['details']);bindings.append(dict(root=WSL+'/'+case,report=path.name,sha256=wanted))
role_upper={role:max(r['role_reservation_upper_bytes'][role] for r in reports) for role in 'ABC'}
pair_upper=max(value for r in reports for value in r['pair_conservative_upper_bytes'].values())
quotas={role:roundup(value+12*MIB,2*MIB) for role,value in role_upper.items()}
cap=roundup(max(pair_upper+24*MIB,quotas['A']+max(quotas['B'],quotas['C'])),8*MIB)
lower=min(r['maximum_counterfactual_ABC_bytes'] for r in reports)
assert pair_upper+24*MIB<=cap<lower
for report in reports:
    chosen=[x for x in report['candidate_intervals'] if x['eligible'] and x['counterfactual_ABC_bytes']==report['maximum_counterfactual_ABC_bytes']]
    assert chosen and all(0<report['maximum_counterfactual_ABC_bytes']-cap<=x['B_exact_sealed_bytes'] for x in chosen)
    assert all(x['B_exact_sealed_bytes']+256*MIB<384*MIB for x in chosen)
outputs=[HERE/'budget-selection-w1024-v1.json']+[HERE/('e5-candidate-profile-'+a+'-v1.json') for a in ('steady','burst')]
assert not any(path.exists() for path in outputs)
selection=dict(schema='e5-prospective-budget-selection-v1',status='CANDIDATE_SELECTED_PENDING_SIX_PILOTS',
    method_contract_sha256=sha(contract),independent_calibration_reports=bindings,
    role_reservation_upper_bytes=role_upper,pair_conservative_upper_bytes=pair_upper,
    full_managed_resident_counterfactual_lower_bytes=lower,pair_margin_bytes=24*MIB,
    role_margin_bytes=12*MIB,quota_rounding_bytes=2*MIB,cap_rounding_bytes=8*MIB,
    selected_managed_cap_bytes=cap,selected_role_quota_bytes=quotas,selected_SHM_bytes=384*MIB,
    strict_SHM_reserve_bytes=256*MIB,formal_eligible=False,final_pilots_complete=False,
    scope='Complete audited managed VMM residency under the frozen Torch/cache policy with B held at its sealed checkpoint; includes runtime/cache allocations. Not minimum named tensor state, physical GPU capacity exhaustion, optimized empty_cache demand, or naturally concurrent B computation.',
    mandatory_next_gate='All six fixed strategy x arrival repeat1 pilots under these profiles and one final controller; all hard gates plus required pending windows; independent raw budget replay across all six.',
    legacy_device_limit_note='Actual g:0.5 is 50% of device memory on the ordinary path. The E5 managed cap is independently enforced by the residency budget, manifest, role credits and admission phases.')
save(outputs[0],selection)
base=load(HERE/'calibration-profile-v3-w1024-shm384.json')
for arrival in ('steady','burst'):
    profile=json.loads(json.dumps(base))
    profile.update(status='PREFORMAL_FROZEN_CANDIDATE_NOT_YET_PILOT_VALIDATED',arrival_pattern=arrival,
        managed_mib=cap//MIB,quota_mib={r:v//MIB for r,v in quotas.items()},budget_selection=selection,
        scene_policy=dict(required_pending_windows={'wait':['wait_to_C_admission'],'global':['arrival','restore_b'],'local':['arrival','restore_b']},max_C_emission_lateness_ns=10_000_000),
        restore_policy=dict(schema='e5-next-fixed-A-arrival-v1',selection='earliest_scheduled_strictly_after_selection_ns',
            tie_break='minimum_request_id',selection_after=['C_exit0_registry_drained','C_independent_numerical_PASS','c_released_terminal'],
            dispatch='once_on_selected_original_marker',no_future='immediate_restore_force_scene_NOT_COVERED',
            resource_max_age_ns=3_000_000_000,strict_restore_gpu_extra_bytes=1024**3,no_followup_selection=True),
        decision='Prospective common next-original-A-arrival restore rule after C exit, independent numerical PASS and c_released. No A/C arrival is changed; no request is added or A artificially held; all extra B hold is reported. Selected event is attempted once; missed pending window remains NOT_COVERED. No-future fallback completes work immediately and forces NOT_COVERED.',
        pressure_claim='192MiB is a pre-pilot candidate selected from calibrated same-scope managed residency with predeclared margins; formal eligibility requires six final-profile pilots and independent pressure/scene gates.')
    references={}
    for repeat in (1,2,3):
        references[str(repeat)]={}
        for role in 'ABC':
            case=(f'e5-native-a-w4096-r{repeat}-{arrival}-01' if role=='A' else f'e5-native-{role.lower()}-w1024-r{repeat}-01')
            approval='independent-native-audit-v1.json' if role=='A' else 'independent-native-audit-v3.json'
            path=HERE/case/approval;report=load(path)
            assert report['status']=='PASS' and report['reference_eligible'] and not report['errors'] and not report['missing']
            references[str(repeat)][role]=dict(root=WSL+'/'+case,audit_file=approval,audit_sha256=sha(path))
    profile['native_references']=references
    save(HERE/('e5-candidate-profile-'+arrival+'-v1.json'),profile)
print(json.dumps(dict(status=selection['status'],managed_mib=cap//MIB,quota_mib={r:v//MIB for r,v in quotas.items()},
    outputs=[dict(file=p.name,sha256=sha(p)) for p in outputs])))
