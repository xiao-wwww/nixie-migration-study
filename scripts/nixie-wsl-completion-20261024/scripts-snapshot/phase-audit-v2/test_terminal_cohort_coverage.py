import unittest
from audit_terminal_completed_cohorts import guard_audit

def e(kind,t,**kw):return dict(event_type=kind,monotonic_ns=t,**kw)
def fixture():return [e('schedule_switch_start',1,pid=10),e('migration_start',2,pid=10,migration_cycle_id=7,source='storage',destination='shm'),e('migration_workers_drained',8,migration_cycle_id=7,active_workers=0),e('hybrid_admission_cancelled_os_dead',10,pid=10,os_death_observed_ns=9,os_confirmed_dead=True,enable_submitted=False,migration_authorized=False,copy_success=False,data_ready=False,reason='before_admission',active_pids=[])]

class Coverage(unittest.TestCase):
    def test_zero_is_not_triggered(self):self.assertEqual(guard_audit([])['status'],'NOT_TRIGGERED')
    def test_explicit_guard_and_drain(self):self.assertEqual(guard_audit(fixture())['status'],'OBSERVED_ORDERED_NO_ENABLE')
    def test_missing_drain_fails(self):self.assertEqual(guard_audit([r for r in fixture() if r['event_type']!='migration_workers_drained'])['status'],'FAIL')
    def test_death_to_guard_window_enable_fails(self):self.assertEqual(guard_audit(fixture()+[e('hybrid_active_set',9,active_pids=[10],enabled_pid=10)])['status'],'FAIL')
    def test_false_death_or_copy_claim_fails(self):
        for change in [{'os_confirmed_dead':False},{'enable_submitted':True},{'copy_success':True},{'pid':True}]:
            data=fixture();data[-1].update(change);self.assertEqual(guard_audit(data)['status'],'FAIL')
    def test_other_live_pid_enable_after_drain_is_not_dead_owner_enable(self):self.assertEqual(guard_audit(fixture()+[e('hybrid_active_set',11,active_pids=[20],enabled_pid=20)])['status'],'OBSERVED_ORDERED_NO_ENABLE')
    def test_missing_switch_is_unmeasured(self):self.assertEqual(guard_audit(fixture()[1:])['status'],'UNMEASURED')

if __name__=='__main__':unittest.main()
