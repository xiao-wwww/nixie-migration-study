import copy,unittest
from validate_storage_terminal import validate_storage_with_terminal_cancellation as validate
from test_app_storage_validator import fixture as storage_fixture
from test_validate_terminal_d2h import fixture as terminal_fixture

def fixture(submitted=False):
    tasks,events=storage_fixture();cancel=terminal_fixture(submitted)
    for e in cancel:
        e['pid']=101;e['monotonic_ns']+=100
        if 'os_death_observed_ns' in e:e['os_death_observed_ns']+=100
    return tasks,events+cancel

class StorageTerminal(unittest.TestCase):
    def run_check(self,tasks,events,code=0):return validate(tasks,events,exit_codes_by_pid={101:code})
    def test_precise_no_rpc_exception_preserves_bytes_and_strict(self):
        t,e=fixture();before=copy.deepcopy((t,e));r=self.run_check(t,e)
        self.assertEqual(r['status'],'PASS',r);self.assertEqual(r['strict_report']['status'],'FAIL')
        self.assertEqual(r['state_attributed_full_handle_transfer_bytes'],200)
        self.assertEqual(r['matched_positive_gpu_migration_pairs'],2)
        self.assertEqual((t,e),before)
    def test_submitted_cancel_is_not_removed(self):
        r=self.run_check(*fixture(True));self.assertEqual(r['status'],'PASS',r)
        self.assertEqual(r['excluded_unsubmitted_no_copy_endpoints'],[])
    def test_live_failure_not_waived(self):
        t,e=fixture();e[-4]['os_confirmed_dead']=False;self.assertEqual(self.run_check(t,e)['status'],'FAIL')
    def test_unmatched_real_success_not_waived(self):
        t,e=fixture();e.insert(0,dict(event_type='migration_end',pid=101,allocation_id='9<1>',source='gpu',destination='shm',monotonic_ns=15,success=True,bytes=100))
        self.assertEqual(self.run_check(t,e)['status'],'FAIL')
    def test_failed_real_copy_not_waived(self):
        t,e=fixture();e[1]['success']=False;self.assertEqual(self.run_check(t,e)['status'],'FAIL')
    def test_coverage_not_invented(self):
        t,e=fixture();r=self.run_check(t,e[4:]);self.assertEqual(r['status'],'INCONCLUSIVE',r)
        self.assertEqual(r['state_attributed_full_handle_transfer_bytes'],0)
    def test_wrong_allocation_generation_cancel_not_waived(self):
        t,e=fixture();e[-3]['allocation_id']='7<3>';self.assertEqual(self.run_check(t,e)['status'],'FAIL')
    def test_nonzero_exit_not_waived(self):self.assertEqual(self.run_check(*fixture(),code=1)['status'],'FAIL')
    def test_missing_original_completion_not_waived(self):
        t,e=fixture();t[101].pop();self.assertEqual(self.run_check(t,e)['status'],'FAIL')
    def test_stale_storage_generation_stays_inconclusive(self):
        t,e=fixture();t[101].append(dict(t[101][0],allocation_id='1<2>',monotonic_ns=15))
        self.assertEqual(self.run_check(t,e)['status'],'INCONCLUSIVE')

if __name__=='__main__':unittest.main()
