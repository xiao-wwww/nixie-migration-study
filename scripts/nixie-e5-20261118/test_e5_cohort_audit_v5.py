"""Retain all resource/compute boundaries for the explicitly new worker cohort."""
import unittest
from unittest.mock import patch
import e5_cohort_audit_v5 as c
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


if __name__=='__main__':unittest.main()
