"""Synthetic metadata only. These fixtures are never experiment approvals."""
import copy
import importlib.util
from pathlib import Path
import unittest


def module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value)
    return value


m = module('e5_formal_metadata_audit_v2')
budget_test = module('test_e5_budget_gate_v1')
SHA = '1' * 64


def fixture():
    identity = dict(controller_sha256=SHA, worker_sha256=SHA, build_manifest_sha256=SHA,
                    source_manifest_sha256=SHA, binary_sha256={'nixie': SHA, 'libnixiesidecar.so': SHA})
    identity['script_sha256']={k:SHA for k in ('controller','worker','role_checker','native_checker','formal_admission','restore_scheduler')}
    profile = dict(managed_mib=192, quota_mib=dict(A=104, B=88, C=88), shmem_mib=384)
    binding = dict(path='synthetic.json', sha256=SHA, checker_sha256=SHA, status='PASS')
    profiles = {pattern: dict(path=pattern+'.json', sha256=SHA,
        reference_audits_by_repeat={str(r): {role: {'sha256': SHA} for role in ('A', 'B', 'C')} for r in (1,2,3)},
        cpu_preload=copy.deepcopy(binding)) for pattern in ('steady', 'burst')}
    pilots = [dict(repeat=1, arrival=p, strategy=s, case_id=f'e5-pilot-r1-{p}-{s}',
                   root=f'/cases/pilot-{p}-{s}', **binding) for _, p, s in sorted(m.PILOTS)]
    cases = []
    for r, p in m.TRIPLETS:
        for s in m.ORDER[(r,p)]:
            ordinal=len(cases)+1
            cases.append(dict(repeat=r, arrival=p, strategy=s, case_id=f'e5-formal-r{r}-{p}-{s}',
                ordinal=ordinal, triplet_id=f'r{r}-{p}', triplet_ordinal=(ordinal-1)//3+1,
                strategy_position=(ordinal-1)%3+1, root=f'/cases/e5-formal-r{r}-{p}-{s}',
                mirror_root=f'/mirrors/e5-formal-r{r}-{p}-{s}', seeds=dict(A=19+r,B=19+r,C=119+r),
                profile_sha256=SHA, reference_audits=profiles[p]['reference_audits_by_repeat'][str(r)],
                input_freeze_sha256=None, input_freeze_binding='external_execution_receipt'))
    manifest=dict(schema='e5-formal-batch-v1', status='FROZEN_FORMAL_INPUTS', phase='formal',
        formal_launch_authorized=True, planned_cases=18,
        fixed_workload=dict(A_requests=48,A_tokens_per_request=16,B_total_steps=64,C_total_steps=64,
                           A_B_seeds=[20,21,22],C_seeds=[120,121,122]),
        outcome_policy=dict(denominator=18,replacements_allowed=False,automatic_retries_allowed=False,
                            adaptive_parameters_allowed=False,unique_attempt_per_case=True),cases=cases,
        external_bindings=dict(preformal_gates=copy.deepcopy(binding),raw_validation_checker_sha256=SHA,
                               profiles={p:dict(sha256=SHA) for p in profiles}))
    gates=dict(schema='e5-preformal-gates-v1', status='PASS',
        raw_rehash_policy='once_before_gate_freeze_and_full_batch_end',identity=identity,
        raw_validation_receipt=copy.deepcopy(binding), profiles=profiles,
        correctness_pilots=copy.deepcopy(pilots),scene_pilots=copy.deepcopy(pilots))
    rows, selected=budget_test.fixture()
    summary=budget_test.m.evaluate_six_pilots(rows,selected)
    receipt=dict(schema='e5-preformal-raw-validation-v1', status='PASS',formal_budget_eligible=True,
        checker_sha256=SHA,expected_pilots=6,verified_pilots=6,errors=[],missing=[],identity=identity,
        dependency_sha256={'e5_cohort_audit_v10.py':SHA},raw_inputs_manifest=dict(path='raw-list.json',sha256=SHA,count=100),
        profile_sha256=dict(steady=SHA,burst=SHA),budget_summary=summary,
        pilot_bindings=[dict(case_id=r['case_id'],root=r['root'],repeat=r['repeat'],arrival=r['arrival'],strategy=r['strategy'],
                             whole_report_sha256=SHA) for r in pilots])
    receipt['selection_sha256']=SHA
    for key in ('pilot_bindings','selection_sha256','budget_summary'):gates[key]=copy.deepcopy(receipt[key])
    case=cases[0]
    design=dict(phase='formal', formal_cases=1,script_sha256=identity['script_sha256'],
        build_manifest_sha256=SHA,source_manifest_sha256=SHA,binary_sha256=identity['binary_sha256'],
        case_id=case['case_id'],repeat=case['repeat'],A=dict(arrival=case['arrival']),strategy=case['strategy'],
        seeds=case['seeds'],profile_sha256=SHA)
    freeze=dict(formal_manifest_sha256=SHA,formal_gates_sha256=SHA,formal_raw_adapter_sha256=SHA,formal_case_id=case['case_id'])
    return dict(manifest=manifest,gates=gates,receipt=receipt,design=design,freeze=freeze,profile=profile,
        manifest_sha256=SHA,gates_sha256=SHA,receipt_sha256=SHA,profile_sha256=SHA,
        case_basename=case['case_id'],whole_checker_sha256=SHA)


class MetadataTests(unittest.TestCase):
    def test_bound_metadata_pass(self):
        self.assertEqual(m.validate(**fixture())['qualified_original_pilots'],6)

    def test_not_original_formal_phase(self):
        data=fixture();data['design']['phase']='pilot'
        with self.assertRaises(ValueError):m.validate(**data)

    def test_missing_pilot(self):
        data=fixture();data['gates']['scene_pilots'].pop()
        with self.assertRaises(ValueError):m.validate(**data)

    def test_same_root_different_report_version(self):
        data=fixture();data['gates']['scene_pilots'][0]['sha256']='2'*64
        with self.assertRaises(ValueError):m.validate(**data)

    def test_raw_receipt_other_root(self):
        data=fixture();data['receipt']['pilot_bindings'][0]['root']+='/other'
        with self.assertRaises(ValueError):m.validate(**data)

    def test_raw_checker_not_external_bound(self):
        data=fixture();data['freeze']['formal_raw_adapter_sha256']='2'*64
        with self.assertRaises(ValueError):m.validate(**data)

    def test_whole_checker_not_same_version(self):
        data=fixture();data['receipt']['dependency_sha256']['e5_cohort_audit_v10.py']='2'*64
        with self.assertRaises(ValueError):m.validate(**data)

    def test_old_checker_key_cannot_alias_new_checker(self):
        data=fixture();data['receipt']['dependency_sha256']={'e5_cohort_audit_v9.py':SHA}
        with self.assertRaises(KeyError):m.validate(**data)

    def test_manifest_cycle_rejected(self):
        data=fixture();data['gates']['formal_manifest_sha256']=SHA
        with self.assertRaises(ValueError):m.validate(**data)

    def test_formal_order_unchanged(self):
        data=fixture();data['manifest']['cases'][0],data['manifest']['cases'][1]=data['manifest']['cases'][1],data['manifest']['cases'][0]
        with self.assertRaises(ValueError):m.validate(**data)

    def test_new_budget_not_accepted(self):
        data=fixture();data['profile']['managed_mib']=200
        with self.assertRaises(ValueError):m.validate(**data)

    def test_nonpositive_pressure_deficit(self):
        data=fixture();row=data['receipt']['budget_summary']['migration_cases'][0]
        row['maximum_counterfactual_ABC_bytes']=192*m.MIB;row['positive_deficit_lower_bytes']=0
        with self.assertRaises(ValueError):m.validate(**data)

    def test_candidate_profile_static_status_is_not_a_gate(self):
        data=fixture();data['profile']['status']='PREFORMAL_FROZEN_CANDIDATE_NOT_YET_PILOT_VALIDATED'
        self.assertEqual(m.validate(**data)['status'],'PASS')


if __name__=='__main__':unittest.main()
