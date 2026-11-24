"""Preserve v2 fixtures; add actual early-abort status precedence coverage."""
import unittest
import e5_cohort_audit_v3 as c
import test_e5_cohort_audit_v2 as previous

previous.c=c


class WholeCaseV3Tests(previous.WholeCaseTests):
    def test_observed_failure_precedes_missing_later_artifacts(self):
        root=c.HERE/'e5-cohort-cal-wait-steady-r1-01'
        report=c.audit_case(root,expected_freeze_sha256=c.sha_file(root/'input-freeze.json'))
        self.assertEqual(report['status'],'FAIL')
        self.assertIn('COHORT_EXECUTION_COMPLETION',[e['code'] for e in report['errors']])
        self.assertTrue(report['missing'])
        self.assertFalse(report['safety_and_numerics_passed'])
        self.assertFalse(report['formal_eligible'])


if __name__=='__main__':unittest.main()
