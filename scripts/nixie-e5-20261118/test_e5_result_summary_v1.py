import json
import tempfile
import unittest
from pathlib import Path
import e5_result_summary_v1 as summary


class DenominatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.cells=[dict(case_id=s,root=str(self.root/s),mirror_root=str(self.root/s),repeat=1,arrival='steady',strategy=s) for s in summary.STRATEGIES]
        self.plan=self.root/'plan.json';self.plan.write_text(json.dumps(dict(phase='pilot',cases=self.cells)))
    def tearDown(self):self.tmp.cleanup()
    def test_unexecuted_cells_remain_and_are_not_zero_durations(self):
        result=summary.summarize(self.plan,'audit.json')
        self.assertEqual(result['case_state_counts'],{'UNEXECUTED':3})
        self.assertTrue(all(x['metrics']=={} for x in result['cases']))
        self.assertEqual(result['paired_triplets'][0]['status'],'INCOMPLETE_TRIPLET')
        self.assertEqual(result['paired_triplets'][0]['deltas_vs_wait_ms'],{})
    def test_startup_failure_retained_without_epoch_or_workers(self):
        root=self.root/'wait';root.mkdir()
        (root/'completion.json').write_text(json.dumps(dict(status='FAIL',resource_status='FAIL')))
        result=summary.summarize(self.plan,'audit.json')
        self.assertEqual(result['case_state_counts'],{'FAIL':1,'UNEXECUTED':2})
        self.assertEqual(result['cases'][0]['metrics'],{})
    def test_pass_report_cannot_invent_missing_timing(self):
        root=self.root/'wait';root.mkdir()
        (root/'design.json').write_text(json.dumps(dict(phase='pilot',strategy='wait',repeat=1,A=dict(arrival='steady'))))
        (root/'completion.json').write_text(json.dumps(dict(status='PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT')))
        (root/'audit.json').write_text(json.dumps(dict(status='PASS')))
        result=summary.summarize(self.plan,'audit.json')
        self.assertEqual(result['cases'][0]['state'],'INCOMPLETE_MEASUREMENTS')
    def test_negative_cross_clock_interval_is_unknown_not_absolute_value(self):
        reader=summary.ReadCase(self.root)
        self.assertIsNone(reader.delta(1,2,'example'))
        self.assertEqual(len(reader.issues),1)


if __name__=='__main__':unittest.main()
