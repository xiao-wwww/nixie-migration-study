import json
from pathlib import Path
import tempfile
import unittest
from aggregate_capacity import inventory,assemble,receipt


class CapacityAggregationTests(unittest.TestCase):
    def fixture(self,root,name,status,validation=None):
        d=root/'capacity-runs'/name;d.mkdir(parents=True)
        meta=dict(policy='native-admission',backend='native',width=8192,steps=32,batch=128,jobs=2,seed=41,
                  resources_before=dict(gpu_free_bytes=1000),gpu_floor_bytes=100)
        (d/'metadata.json').write_text(json.dumps(meta));(d/'results.json').write_text(json.dumps(dict(status=status,workers={})))
        if validation:
            (d/'chosen-validation.json').write_text(json.dumps(dict(status=validation,workload=dict(application_makespan_s=2))))
        return d

    def test_inventory_preserves_failure_refusal_and_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for status in ['PASS','FAIL','NOT_RUN_SAFETY']:self.fixture(root,status,status)
            (root/'capacity-runs'/'unfinished').mkdir()
            report=assemble(inventory(root))
            self.assertEqual(report['total_attempts'],4)
            self.assertEqual(report['all_attempt_status_counts'],dict(PASS=1,FAIL=1,NOT_RUN_SAFETY=1,INCOMPLETE=1))
            self.assertEqual(report['groups'],[])

    def test_selected_validation_never_silently_promotes_later_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);d=self.fixture(root,'candidate','PASS','INCONCLUSIVE')
            (d/'newer-validation.json').write_text(json.dumps(dict(status='PASS')))
            design=dict(groups=[dict(name='screen',role='screening',runs=[dict(run_id='candidate',validation='chosen-validation.json')])])
            report=assemble(inventory(root),design)
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
            self.assertEqual(len(report['runs'][0]['validation_reports']),2)

    def test_source_failure_is_not_retired_by_passing_validator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.fixture(root,'failed','FAIL','PASS')
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id='failed',validation='chosen-validation.json')])])
            report=assemble(inventory(root),design)
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
            self.assertEqual(report['groups'][0]['source_status_counts'],{'FAIL':1})

    def test_distinct_builds_are_not_pooled_into_one_performance_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for build in ['old','new']:
                d=self.fixture(root,build,'PASS','PASS');meta=json.loads((d/'metadata.json').read_text())
                meta['build']={'binary_sha256':build};(d/'metadata.json').write_text(json.dumps(meta))
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id=n,validation='chosen-validation.json') for n in ['old','new']])])
            report=assemble(inventory(root),design)
            self.assertEqual(len(report['groups'][0]['configuration_cells']),2)

    def test_monitor_versions_and_legacy_are_not_pooled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,helper in [('old',None),('direct-a','a'*64),('direct-b','b'*64)]:
                d=self.fixture(root,name,'PASS','PASS')
                if helper:(d/'monitor-identity.json').write_text(json.dumps(dict(cohort='DIRECT_NVML_V1',helper_sha256=helper)))
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id=n,validation='chosen-validation.json') for n in ['old','direct-a','direct-b']])])
            report=assemble(inventory(root),design)
            self.assertEqual(len(report['groups'][0]['configuration_cells']),3)

    def test_required_monitor_never_borrowed_from_another_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.fixture(root,'missing','PASS','PASS')
            d=self.fixture(root,'good','PASS','PASS');(d/'monitor-identity.json').write_text(json.dumps(dict(cohort='DIRECT_NVML_V1')))
            design=dict(groups=[dict(name='new',role='formal',required_monitor_cohort='DIRECT_NVML_V1',cohort_status='PASS',performance_summary_allowed=True,
                runs=[dict(run_id=n,validation='chosen-validation.json') for n in ['missing','good']])])
            report=assemble(inventory(root),design)
            self.assertEqual(report['groups'][0]['requested_attempts'],2)
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],1)
            self.assertEqual(report['groups'][0]['entries'][0]['source_status'],'PASS')

    def test_unreadable_monitor_does_not_fall_back_to_legacy_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);d=self.fixture(root,'bad','PASS','PASS');(d/'monitor-identity.json').write_text('{')
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id='bad',validation='chosen-validation.json')])])
            self.assertEqual(assemble(inventory(root),design)['groups'][0]['eligible_completed_runs'],0)

    def test_frozen_report_receipt_cannot_be_replaced_by_same_name_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);d=self.fixture(root,'candidate','PASS','FAIL')
            selected=receipt(d/'chosen-validation.json')
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id='candidate',validation='chosen-validation.json',selected_validation_receipt=selected)])])
            (d/'chosen-validation.json').write_text(json.dumps(dict(status='PASS',workload=dict(application_makespan_s=2))))
            report=assemble(inventory(root),design)
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
            self.assertTrue(any('report bytes differ' in error for error in report['errors']))

    def test_frozen_source_receipt_cannot_be_replaced_by_same_name_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);d=self.fixture(root,'candidate','FAIL','PASS')
            selected=receipt(d/'results.json')
            design=dict(groups=[dict(name='formal',role='formal',runs=[dict(run_id='candidate',validation='chosen-validation.json',source_receipt=selected)])])
            (d/'results.json').write_text(json.dumps(dict(status='PASS')))
            report=assemble(inventory(root),design)
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
            self.assertTrue(any('source result bytes differ' in error for error in report['errors']))

    def test_control_only_refusal_is_attempt_without_fabricating_run(self):
        controls=[dict(summary_row=0,record=dict(status='NOT_RUN_SAFETY',launched_jobs=0))]
        design=dict(groups=[dict(name='three',role='feasibility',cohort_status='NOT_RUN_SAFETY',
            performance_summary_allowed=False,planned_attempts=3,attempted_summary_rows=1,
            unexecuted_plan_count=2,control_only_rows=controls,runs=[])])
        report=assemble([],design)['groups'][0]
        self.assertEqual(report['requested_attempts'],1);self.assertEqual(report['control_only_attempts'],1)
        self.assertEqual(report['entries'],[]);self.assertEqual(report['source_status_counts'],{'NOT_RUN_SAFETY':1})
        self.assertEqual(report['control_only_rows'],controls);self.assertEqual(report['unexecuted_plan_count'],2)

    def test_new_monitor_requires_explicit_cohort_gate_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);d=self.fixture(root,'run','PASS','PASS')
            (d/'monitor-identity.json').write_text(json.dumps(dict(cohort='PERSISTENT_NVML_V2')))
            g=dict(name='new',role='formal',required_monitor_cohort='PERSISTENT_NVML_V2',runs=[dict(run_id='run',validation='chosen-validation.json')])
            self.assertEqual(assemble(inventory(root),dict(groups=[g]))['groups'][0]['eligible_completed_runs'],0)

    def test_one_changed_receipt_suppresses_all_other_good_runs_in_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);bad=self.fixture(root,'bad','PASS','FAIL');good=self.fixture(root,'good','PASS','PASS')
            spec=[dict(run_id=p.name,validation='chosen-validation.json',selected_validation_receipt=receipt(p/'chosen-validation.json')) for p in (bad,good)]
            (bad/'chosen-validation.json').write_text(json.dumps(dict(status='PASS')))
            g=dict(name='phase',role='formal',cohort_status='PASS',performance_summary_allowed=True,runs=spec)
            result=assemble(inventory(root),dict(groups=[g]))['groups'][0]
            self.assertFalse(result['performance_summary_allowed']);self.assertEqual(result['eligible_completed_runs'],0)
            self.assertEqual(result['configuration_cells'],[]);self.assertEqual(result['source_status_counts'],{'PASS':2})


if __name__=='__main__':unittest.main()
