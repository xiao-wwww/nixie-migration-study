import json
from pathlib import Path
import tempfile
import unittest
from aggregate_capacity import inventory,assemble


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
            design=dict(groups=[dict(name='new',role='formal',required_monitor_cohort='DIRECT_NVML_V1',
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


if __name__=='__main__':unittest.main()
