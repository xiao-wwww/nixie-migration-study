"""Pure CPU protocol-adapter checks; all fixtures are synthetic test data."""
import copy
import json
import unittest
from validate_hybrid import validate_real_app_protocol,validate_migration_completion


def fixture():
    complete=dict(event='complete',pid=101,monotonic_ns=100,success=True,steps=13)
    records=[dict(event_type='quiesce_begin',source='sidecar',pid=101,sequence=1,
                  monotonic_ns=4,in_flight=1,sync_success=False),
             dict(event_type='quiesce_end',source='sidecar',pid=101,sequence=1,
                  monotonic_ns=5,in_flight=0,sync_success=True),complete]
    events=[dict(event_type='hybrid_stop_start',epoch=1,active_pids=[],target_pids=[101],monotonic_ns=3),
            dict(event_type='hybrid_active_set',epoch=2,active_pids=[],reason='all_live_stopped',
                 budget_bytes=96,max_active=2,monotonic_ns=6,target_pids=[101],
                 acknowledged_pids=[101],os_confirmed_dead_pids=[],all_quiesced=True),
            dict(event_type='hybrid_evict_quiesced',epoch=2,active_pids=[],target_pids=[101],
                 all_quiesced=True,monotonic_ns=7)]
    for source,dest,ts in [('gpu','shm',8),('shm','gpu',10)]:
        events.extend([dict(event_type='migration_start',source=source,destination=dest,pid=101,
                            allocation_id='1<1>',monotonic_ns=ts,planned_bytes=96),
                       dict(event_type='migration_end',source=source,destination=dest,pid=101,
                            allocation_id='1<1>',monotonic_ns=ts+1,success=True,bytes=96)])
    events.extend([dict(event_type='hybrid_admission',epoch=2,active_pids=[],candidate_pids=[101],pid=101,
                        managed_resident_bytes=96,pending_bytes=0,budget_bytes=96,inventory_complete=True,monotonic_ns=12),
                   dict(event_type='hybrid_active_set',epoch=3,active_pids=[101],reason='enable',enabled_pid=101,
                        budget_bytes=96,max_active=2,monotonic_ns=13)])
    return dict(daemon_events=events,task_records_by_pid={101:records},completed_by_pid={101:complete},
                backend='nixie',budget_bytes=96,max_active=2,measurement_start_ns=2,
                measurement_end_ns=100,require_migration=True,require_migration_pids=[101])


class RealApplicationAdapterTests(unittest.TestCase):
    def check(self,args):
        before=copy.deepcopy(args)
        result=validate_real_app_protocol(**args)
        self.assertEqual(args,before)
        return result

    def test_real_schema_without_synthetic_iterations(self):
        result=self.check(fixture())
        self.assertEqual(result['status'],'PASS',result)
        self.assertNotIn('fixed_work_iterations_each',result)
        self.assertEqual(result['migration_completion']['gpu_migration_bytes_by_pid']['101']['shm->gpu'],96)

    def test_raw_log_text_adapter(self):
        args=fixture();args['task_records_by_pid'][101]='\n'.join(map(json.dumps,args['task_records_by_pid'][101]))
        self.assertEqual(self.check(args)['status'],'PASS')

    def test_malformed_original_record_rejected(self):
        args=fixture();args['task_records_by_pid'][101]='{"bad":\n'
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_fabricated_complete_not_in_original_rejected(self):
        args=fixture();args['task_records_by_pid'][101].pop()
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_unsuccessful_completion_rejected(self):
        args=fixture();args['completed_by_pid'][101]['success']=False
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_different_pid_sidecar_ack_rejected(self):
        args=fixture();args['task_records_by_pid'][101][0]['pid']=102
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_missing_restore_end_rejected_before_enable(self):
        args=fixture();args['daemon_events']=[e for e in args['daemon_events'] if not(e['event_type']=='migration_end' and e['destination']=='gpu')]
        result=self.check(args)
        self.assertEqual(result['status'],'FAIL')
        self.assertTrue(any('before all started' in x for x in result['errors']))

    def test_unmatched_end_rejected(self):
        args=fixture();args['daemon_events']=[e for e in args['daemon_events'] if not(e['event_type']=='migration_start' and e['destination']=='gpu')]
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_duplicate_start_rejected(self):
        args=fixture();args['daemon_events'].insert(4,dict(args['daemon_events'][3]))
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_wrong_pid_application_migration_not_satisfied(self):
        args=fixture();args['require_migration_pids']=[102]
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_fail_sync_prevents_valid_migration(self):
        args=fixture();args['task_records_by_pid'][101][1]['sync_success']=False
        self.assertEqual(self.check(args)['status'],'FAIL')

    def test_input_empty_not_application_evidence(self):
        args=fixture();args['task_records_by_pid']={};args['completed_by_pid']={}
        self.assertEqual(self.check(args)['status'],'FAIL')


if __name__=='__main__':unittest.main()
