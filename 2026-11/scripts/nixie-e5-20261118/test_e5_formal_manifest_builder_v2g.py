import copy
import json
import tempfile
import unittest
from pathlib import Path

import e5_formal_manifest_builder as old
import e5_formal_manifest_builder_v2g as new


def preload_fixture(directory):
    identity={key:'a'*64 for key in ('controller_sha256','worker_sha256','source_manifest_sha256','build_manifest_sha256')}
    identity['binary_sha256']={'nixie':'b'*64,'libnixiesidecar.so':'c'*64}
    gate=dict(schema='e5-cpu-preload-gate-v1',status='PASS',formal_cases=0,cleanup={'status':'PASS'},profile_sha256='d'*64,input_freeze_sha256='e'*64,**identity)
    def save(name,value,checker):
        path=Path(directory)/name;path.write_text(json.dumps(value),encoding='utf-8')
        return dict(path=str(path),sha256=new.sha(path),status='PASS',checker_sha256=checker)
    runtime=save('runtime.json',gate,identity['controller_sha256'])
    approval=dict(schema='e5-whole-case-independent-audit-v10',status='PASS',phase='cpu_preload',scope='CPU_PRELOAD_ONLY',executed_hard_gates_passed=True,checker_sha256='f'*64,errors=[],missing=[],inputs_sha256={'cpu-preload-gate.json':runtime['sha256'],'profile.json':'d'*64,'input-freeze.json':'e'*64})
    independent=save('approval.json',approval,'f'*64)
    return dict(sha256='d'*64,cpu_preload=runtime,cpu_preload_independent_audit=independent),identity,'f'*64


def alter_bound_json(binding,change):
    path=Path(binding['path']);value=json.loads(path.read_text(encoding='utf-8'));change(value)
    path.write_text(json.dumps(value),encoding='utf-8');binding['sha256']=new.sha(path)


def batch03_fixture():
    plan_path=new.HERE/new.BATCH03_PLAN_FILE;plan=new.js(plan_path)
    fields=('case_id','execution_case_id','batch_id','root','repeat','arrival','strategy')
    rows=[{key:row[key] for key in fields} for row in plan['cases']]
    common=dict(batch_id='batch03',pilot_plan=dict(path=new.runtime_path(plan_path),sha256=new.BATCH03_PLAN_SHA),
        prior_batches_preserved=copy.deepcopy(plan['prior_batches_preserved']),external_host_admission_policy=copy.deepcopy(plan['external_host_admission_policy']),
        host_admission_bindings=[{key:row[key] for key in ('case_id','execution_case_id','batch_id','root')} for row in rows])
    gate=dict(**common,identity=copy.deepcopy(plan['runtime_identity']),correctness_pilots=copy.deepcopy(rows),scene_pilots=copy.deepcopy(rows))
    raw=dict(**copy.deepcopy(common),pilot_bindings=copy.deepcopy(rows))
    return gate,raw


class ManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bindings=new.template_bindings()
        cls.profiles=new.load_profiles(cls.bindings['profiles'])

    def test_original18_and_balanced_order_unchanged(self):
        draft=new.build(self.bindings)
        self.assertEqual(new.TRIPLETS,old.TRIPLETS)
        self.assertEqual(new.ORDER,old.ORDER)
        legacy=old.build_draft()['cases']
        for a,b in zip(draft['cases'],legacy):
            for key in ('case_id','ordinal','triplet_id','triplet_ordinal','strategy_position','repeat','arrival','strategy','seeds'):
                self.assertEqual(a[key],b[key],key)
        self.assertEqual(len(draft['cases']),18)
        self.assertFalse(draft['formal_launch_authorized'])
        self.assertFalse(draft['formal_eligible'])

    def test_pilot_exact6_order_roots_and_original_denominator(self):
        plan=new.build(self.bindings,pilot=True)
        expected=[('steady','wait'),('steady','global'),('steady','local'),
                  ('burst','local'),('burst','global'),('burst','wait')]
        self.assertEqual([(c['arrival'],c['strategy']) for c in plan['cases']],expected)
        self.assertEqual(plan['outcome_policy']['denominator'],6)
        self.assertTrue(all(c['repeat']==1 and c['seeds']==dict(A=20,B=20,C=120) for c in plan['cases']))
        self.assertEqual(len(set(c['root'] for c in plan['cases'])),6)
        self.assertTrue(all(v=='UNEXECUTED' for v in plan['outcome_policy']['initial_outcomes'].values()))
        self.assertFalse(plan['formal_launch_authorized'])

    def test_final_refuses_all_missing_actual_gates(self):
        with self.assertRaisesRegex(ValueError,'FINAL_REFUSED'):
            new.build(self.bindings,final=True)

    def test_pilot_template_cannot_be_final_formal_authorization(self):
        with self.assertRaisesRegex(ValueError,'Pilot template'):
            new.build(self.bindings,final=True,pilot=True)

    def test_frozen_profile_sha_cannot_be_substituted(self):
        binding=copy.deepcopy(self.bindings);binding['profiles']['steady']['sha256']='f'*64
        with self.assertRaisesRegex(ValueError,'profile identity'):
            new.build(binding)

    def test_bad_mirror_path_rejects(self):
        binding=copy.deepcopy(self.bindings);binding['mirror_base']='/safe/../unsafe'
        with self.assertRaisesRegex(ValueError,'mirror base'):
            new.build(binding)

    def test_changed_order_seed_or_dropped_cell_rejects(self):
        for change in ('swap','seed','drop'):
            draft=new.build(self.bindings)
            if change=='swap':draft['cases'][0],draft['cases'][1]=draft['cases'][1],draft['cases'][0]
            elif change=='seed':draft['cases'][0]['seeds']['A']=999
            else:draft['cases'].pop()
            with self.subTest(change=change),self.assertRaises(ValueError):
                new.validate_case_matrix(draft,self.profiles,self.bindings['profiles'],self.bindings['mirror_base'])

    def test_leaf_cycles_rejected_recursively(self):
        for key in new.FORBIDDEN_LEAF_KEYS:
            with self.subTest(key=key),self.assertRaises(ValueError):
                new.no_manifest_cycle({'nested':[{'nested':{key:'a'*64}}]})
        new.no_manifest_cycle({'identity':{'build_manifest_sha256':'a'*64,'source_manifest_sha256':'b'*64}})

    def test_raw_checker_identity_cannot_drift(self):
        binding=copy.deepcopy(self.bindings);binding['raw_validation_checker_sha256']='a'*64
        binding['components']['raw_validation_checker']={'path':'unread','sha256':'b'*64}
        with self.assertRaisesRegex(ValueError,'checker component'):
            new.build(binding)

    def test_bindings_and_output_no_silent_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'one.json';new.exclusive_json(path,{'status':'DRAFT'})
            digest=new.sha(path)
            with self.assertRaises(FileExistsError):new.exclusive_json(path,{'status':'FINAL'})
            self.assertEqual(new.sha(path),digest)
            with self.assertRaises(ValueError):new.verify_binding({'path':str(path),'sha256':'0'*64})

    def test_no_future_freeze_or_result_hash_in_plan(self):
        result=new.build(self.bindings)
        self.assertTrue(all(c['input_freeze_sha256'] is None for c in result['cases']))
        self.assertTrue(all(c['input_freeze_binding']=='external_execution_receipt' for c in result['cases']))
        self.assertNotIn('claim_sha256',result)
        self.assertNotIn('result_sha256',result)

    def test_twelve_native_references_and_correct_arrival_are_explicit(self):
        result=new.build(self.bindings)
        refs={r['reference_id']:r for case in result['cases'] for r in case['reference_audits'].values()}
        self.assertEqual(len(refs),12)
        for case in result['cases']:
            self.assertEqual(case['reference_audits']['A']['reference_id'],f"A-r{case['repeat']}-{case['arrival']}")
            self.assertEqual(case['reference_audits']['B']['audit_file'],'independent-native-audit-v3.json')
            self.assertEqual(case['reference_audits']['C']['audit_file'],'independent-native-audit-v3.json')


    def test_whole_report_same_attempt_SHA_join(self):
        checker='c'*64
        rows=[dict(case_id='pilot'+str(i),root='/root/'+str(i),path='/report/'+str(i),sha256=str(i)*64,checker_sha256=checker) for i in range(6)]
        raw=[dict(case_id=r['case_id'],root=r['root'],whole_report_sha256=r['sha256']) for r in rows]
        new.validate_pilot_report_join(rows,copy.deepcopy(rows),raw,checker)
        for field in ('path','sha256','checker_sha256'):
            other=copy.deepcopy(rows);other[0][field]='different'
            with self.subTest(field=field),self.assertRaises(ValueError):
                new.validate_pilot_report_join(rows,other,raw,checker)
        changed=copy.deepcopy(raw);changed[0]['whole_report_sha256']='f'*64
        with self.assertRaises(ValueError):new.validate_pilot_report_join(rows,rows,changed,checker)
        with self.assertRaises(ValueError):new.validate_pilot_report_join(rows,rows,raw,'d'*64)




    def test_leaf_raw_receipt_top_level_and_dependency_join(self):
        checker='c'*64
        raw=dict(pilot_bindings=[{'case_id':'example'}],selection_sha256='d'*64,
                 budget_summary={'status':'PASS_ARITHMETIC_FROM_BOUND_RAW_ROWS'},
                 dependency_sha256={'e5_cohort_audit_v10.py':checker})
        gate={key:copy.deepcopy(raw[key]) for key in ('pilot_bindings','selection_sha256','budget_summary')}
        new.validate_leaf_receipt_join(gate,raw,checker)
        for field in ('pilot_bindings','selection_sha256','budget_summary'):
            changed=copy.deepcopy(gate);del changed[field]
            with self.subTest(missing=field),self.assertRaises(ValueError):
                new.validate_leaf_receipt_join(changed,raw,checker)
            changed=copy.deepcopy(gate);changed[field]='different'
            with self.subTest(changed=field),self.assertRaises(ValueError):
                new.validate_leaf_receipt_join(changed,raw,checker)
        for dependency in ({},{'e5_cohort_audit_v10.py':'e'*64},{'e5_cohort_audit_v9.py':checker}):
            changed=copy.deepcopy(raw);changed['dependency_sha256']=dependency
            with self.subTest(dependency=dependency),self.assertRaises(ValueError):
                new.validate_leaf_receipt_join(gate,changed,checker)

    def test_runtime_preload_and_independent_approval_are_distinct_bound_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp)
            self.assertNotEqual(bound['cpu_preload']['checker_sha256'],bound['cpu_preload_independent_audit']['checker_sha256'])
            self.assertEqual(new.validate_preload_binding(bound,identity,checker)['status'],'PASS')

    def test_runtime_preload_wrong_controller_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp)
            bound['cpu_preload']['checker_sha256']=checker
            with self.assertRaisesRegex(ValueError,'actual controller'):new.validate_preload_binding(bound,identity,checker)

    def test_runtime_preload_cleanup_failure_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp)
            alter_bound_json(bound['cpu_preload'],lambda value:value.update(cleanup={'status':'FAIL'}))
            with self.assertRaisesRegex(ValueError,'cleanup'):new.validate_preload_binding(bound,identity,checker)

    def test_independent_preload_approval_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp);del bound['cpu_preload_independent_audit']
            with self.assertRaises(KeyError):new.validate_preload_binding(bound,identity,checker)

    def test_independent_preload_must_bind_same_runtime_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp)
            alter_bound_json(bound['cpu_preload_independent_audit'],lambda value:value['inputs_sha256'].update({'cpu-preload-gate.json':'0'*64}))
            with self.assertRaisesRegex(ValueError,'different raw gate'):new.validate_preload_binding(bound,identity,checker)

    def test_independent_preload_final_checker_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            bound,identity,checker=preload_fixture(tmp)
            alter_bound_json(bound['cpu_preload_independent_audit'],lambda value:value.update(checker_sha256='0'*64))
            bound['cpu_preload_independent_audit']['checker_sha256']='0'*64
            with self.assertRaisesRegex(ValueError,'final whole checker'):new.validate_preload_binding(bound,identity,checker)

    def test_batch03_exact_fresh_six_plan_join(self):
        gate,raw=batch03_fixture();new.validate_batch03_join(gate,raw)
        self.assertTrue(all(row['root'].endswith('-03') and row['execution_case_id'].startswith('e5-pilot-batch03-') for row in raw['pilot_bindings']))

    def test_batch03_cannot_reuse_old_success(self):
        gate,raw=batch03_fixture();raw['pilot_bindings'][0]['root']=raw['pilot_bindings'][0]['root'][:-3]+'-01'
        with self.assertRaisesRegex(ValueError,'different physical execution'):new.validate_batch03_join(gate,raw)

    def test_batch03_different_plan_rejected(self):
        gate,raw=batch03_fixture();raw['pilot_plan']['sha256']='0'*64
        with self.assertRaisesRegex(ValueError,'exact prospective'):new.validate_batch03_join(gate,raw)

    def test_batch03_duplicate_or_missing_execution_rejected(self):
        for mode in ('missing','duplicate','wrong_execution_id'):
            gate,raw=batch03_fixture()
            if mode=='missing':raw['pilot_bindings'].pop()
            elif mode=='duplicate':raw['pilot_bindings'][-1]=copy.deepcopy(raw['pilot_bindings'][0])
            else:raw['pilot_bindings'][0]['execution_case_id']='e5-pilot-batch01-r1-steady-wait'
            with self.subTest(mode=mode),self.assertRaises(ValueError):new.validate_batch03_join(gate,raw)

    def test_batch03_preserved_history_and_host_policy_cannot_change(self):
        for field in ('prior_batches_preserved','external_host_admission_policy'):
            gate,raw=batch03_fixture();gate[field]='changed';raw[field]='changed'
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'history or host-admission policy'):new.validate_batch03_join(gate,raw)

    def test_batch03_host_bindings_cannot_omit_or_mix_executions(self):
        for mode in ('drop','wrong_root','different_receipt'):
            gate,raw=batch03_fixture()
            if mode=='drop':raw['host_admission_bindings'].pop();gate['host_admission_bindings']=copy.deepcopy(raw['host_admission_bindings'])
            elif mode=='wrong_root':
                raw['host_admission_bindings'][0]['root']=raw['host_admission_bindings'][0]['root'][:-3]+'-02'
                gate['host_admission_bindings']=copy.deepcopy(raw['host_admission_bindings'])
            else:raw['host_admission_bindings'][0]['winning_wait_sha256']='0'*64
            with self.subTest(mode=mode),self.assertRaises(ValueError):new.validate_batch03_join(gate,raw)

if __name__=='__main__':
    unittest.main()
