import json,tempfile,unittest
from pathlib import Path
from build_evidence_index import inventory,selections,write_index


class EvidenceIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()
    def put(self,path,value):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(value));return p
    def test_failed_source_and_all_validator_versions_preserved(self):
        self.put('capacity-runs/a/results.json',dict(status='FAIL'))
        self.put('capacity-runs/a/independent-capacity-validation.json',dict(status='FAIL'))
        self.put('capacity-runs/a/newer-validation.json',dict(status='PASS'))
        rows=inventory(self.root);self.assertEqual(rows[0]['source_status'],'FAIL')
        self.assertEqual(rows[0]['selected_report_status'],'FAIL')
        self.assertEqual(len(json.loads(rows[0]['all_validation_reports_json'])),2)
    def test_explicit_selection_and_conflict(self):
        self.put('capacity-runs/a/results.json',dict(status='PASS'))
        self.put('capacity-runs/a/screening-capacity-validation.json',dict(status='PASS'))
        design=self.put('design.json',dict(groups=[dict(name='solo',role='screening',runs=[dict(run_id='a',validation='screening-capacity-validation.json')])]))
        self.assertEqual(inventory(self.root,selections([design]))[0]['selected_report_status'],'PASS')
        conflicting=self.put('conflict.json',dict(groups=[dict(name='x',role='screening',runs=[dict(run_id='a',validation='other.json')])]))
        with self.assertRaises(ValueError):selections([design,conflicting])
    def test_refusal_incomplete_and_profiling_not_pooled(self):
        self.put('capacity-runs/refused/results.json',dict(status='NOT_RUN_SAFETY'))
        (self.root/'capacity-runs/incomplete').mkdir()
        self.put('cupti-runs/probe/result.json',dict(status='VALID_ACTIVITY'))
        report=write_index(self.root,self.root/'index.csv')
        self.assertEqual(report['directory_count'],3)
        self.assertNotIn('overall_pass',report)
        self.assertEqual(len(report['family_status_counts']),2)
        self.assertIn('INCOMPLETE_NO_RESULT',(self.root/'index.csv').read_text())
    def test_old_build_hash_not_replaced_by_global_pointer(self):
        self.put('capacity-runs/a/results.json',dict(status='PASS'))
        self.put('build-manifest.json',dict(worker_sha256='f'*64))
        row=inventory(self.root)[0]
        self.assertEqual(row['worker_sha256'],'');self.assertEqual(row['build_identity_sha256'],'')
    def test_excluded_build_target_and_worker_result_not_run(self):
        self.put('baseline-original/target/test/result.json',dict(status='PASS'))
        self.put('capacity-runs/a/train0.result.json',dict(status='PASS'))
        rows=inventory(self.root)
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['source_status'],'INCOMPLETE_NO_RESULT')
    def test_profile_outcome_not_incomplete_and_worker_component_separate(self):
        self.put('cupti-runs/run/outcome.json',dict(exit_code=0))
        self.put('cupti-runs/run/payload/task/result.json',dict(status='PASS'))
        rows=inventory(self.root)
        self.assertEqual(rows[0]['source_status'],'NO_TOP_LEVEL_STATUS')
        self.assertEqual(rows[0]['source_exit_codes_json'],'0')
        self.assertEqual(rows[1]['record_level'],'component_result')
        self.assertEqual(rows[0]['root_run_relative_path'],rows[1]['root_run_relative_path'])

    def test_monitor_per_run_identity_retained_without_global_fallback(self):
        self.put('capacity-runs/a/results.json',dict(status='PASS'))
        self.put('capacity-runs/b/results.json',dict(status='FAIL'))
        self.put('capacity-runs/a/monitor-identity.json',dict(cohort='DIRECT_NVML_V1',provider='ctypes_nvml_isolated',helper_sha256='a'*64))
        self.put('monitor-identity.json',dict(cohort='WRONG_GLOBAL'))
        rows=inventory(self.root)
        self.assertEqual(rows[0]['monitor_cohort'],'DIRECT_NVML_V1');self.assertEqual(len(rows[0]['monitor_identity_sha256']),64)
        self.assertEqual(json.loads(rows[0]['other_identity_hashes_json'])['monitor.helper_sha256'],'a'*64)
        self.assertEqual(rows[1]['monitor_cohort'],'');self.assertEqual(rows[1]['monitor_identity_sha256'],'')

    def test_phase_failure_and_preflight_refusal_have_distinct_control_records(self):
        self.put('direct-monitor-cohorts/phase/completion.json',dict(status='FAIL',planned=12,attempted=1))
        self.put('capacity-runs/pass/results.json',dict(status='PASS'))
        self.put('three-job-capacity-series/series/stage1/preflight-refusal.json',dict(status='NOT_RUN_SAFETY',launched_jobs=0))
        self.put('three-job-capacity-series/series/summary.json',dict(status='NOT_RUN_SAFETY',planned=3,attempted=1))
        rows=inventory(self.root)
        self.assertEqual(len(rows),4)
        self.assertEqual({r['source_status'] for r in rows if r['record_level']=='cohort_completion'},{'FAIL','NOT_RUN_SAFETY'})
        self.assertEqual(len([r for r in rows if r['record_level']=='preflight_refusal']),1)


if __name__=='__main__':unittest.main()
