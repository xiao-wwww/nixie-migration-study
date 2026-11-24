"""Retain all resource/compute boundaries for the explicitly new worker cohort."""
import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
import e5_cohort_audit_v10 as c
import test_e5_cohort_audit_v2 as base
import test_e5_cohort_audit_v3 as v3
import test_e5_cohort_audit_v4 as v4
base.c=c;v3.c=c;v4.c=c


class WholeCaseV5Tests(v4.WholeCaseV4Tests):
    def test_observed_failure_precedes_missing_later_artifacts(self):
        # New cohort failure: do not relabel an old worker's incompatible case.
        design=dict(phase='calibration')
        complete=dict(status='FAIL',workload_status='NOT_COMPLETED',resource_status='FAIL',exit_codes={})
        with patch.object(c,'provenance',return_value=(design,complete,{},{})):
            report=c.audit_case(self.root,expected_freeze_sha256='0'*64)
        self.assertEqual(report['status'],'FAIL')
        self.assertIn('COHORT_EXECUTION_COMPLETION',[e['code'] for e in report['errors']])
        self.assertTrue(report['missing']);self.assertFalse(report['formal_eligible'])


class EarlyCompletionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def test_initial_resource_failure_without_gpu_identity_stays_fail(self):
        (self.root/'completion.json').write_text(json.dumps(dict(status='FAIL',phase='cpu_preload',resource_status='FAIL',workload_status='NOT_COMPLETED',error='fresh_start Windows floor')))
        report=c.audit_case(self.root,expected_freeze_sha256='0'*64)
        self.assertEqual(report['status'],'FAIL');self.assertEqual(report['phase'],'cpu_preload')
        self.assertIn('OBSERVED_EXECUTION_FAILURE',[e['code'] for e in report['errors']])
        self.assertTrue(report['missing']);self.assertFalse(report['formal_eligible'])
        self.assertFalse(report['executed_hard_gates_passed'])

if __name__=='__main__':unittest.main()
