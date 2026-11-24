import copy
import hashlib
import json
import unittest

import e5_restore_schedule_v1 as h


def sample():
    start = 10_000_000_000
    nonce = 'a'*32
    return dict(number=7, phase='waiting_selected_restore_arrival', status='PASS',
        start_ns=start, end_ns=start+100,
        windows=dict(status='PASS', provider='Windows_GlobalMemoryStatusEx_unique_nonce_guard_v3',
            minimum_bytes=h.WINDOWS_RUNTIME_FLOOR, available_bytes=h.WINDOWS_RUNTIME_FLOOR,
            request=dict(nonce=nonce), response=dict(nonce=nonce, available_bytes=h.WINDOWS_RUNTIME_FLOOR),
            mismatched_response_nonces=[], start_monotonic_ns=start+1,
            request_published_monotonic_ns=start+2, response_received_monotonic_ns=start+10,
            finish_monotonic_ns=start+11),
        resources=dict(mem_available_bytes=h.WSL_RUNTIME_FLOOR, gpu_free_bytes=2*h.GPU_RUNTIME_FLOOR,
            monitor=dict(schema='persistent-nvml-memory-v2', kind='memory', status='OK', errors=[],
                session='session', gpu_uuid='GPU-known', gpu_index=0, seq=9, nonce='b'*32,
                calls=[dict(stage='nvmlDeviceGetMemoryInfo',nvml_result=0)],
                parent_start_ns=start+12, ram_query_start_ns=start+13, ram_query_end_ns=start+14,
                query_start_ns=start+15, memory_query_start_ns=start+16, memory_query_end_ns=start+17,
                query_end_ns=start+18, parent_end_ns=start+19, free_bytes=2*h.GPU_RUNTIME_FLOOR,
                gpu_floor_bytes=h.GPU_RUNTIME_FLOOR, ram_floor_bytes=h.WSL_RUNTIME_FLOOR)))


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.epoch=100_000_000_000
        self.steady=[i*10**9 for i in range(48)]
        self.burst=[(i//4)*4*10**9 for i in range(48)]

    def test_strictly_future_at_equal_slot(self):
        r=h.select_restore_arrival(self.epoch,self.steady,self.epoch,self.epoch)
        self.assertEqual((r['request_id'],r['scheduled_ns']),(1,self.epoch+10**9))

    def test_before_epoch_selects_first_original(self):
        r=h.select_restore_arrival(self.epoch,self.steady,self.epoch-2,self.epoch-1)
        self.assertEqual(r['request_id'],0)

    def test_burst_ties_select_smallest_id(self):
        r=h.select_restore_arrival(self.epoch,self.burst,self.epoch,self.epoch+1)
        self.assertEqual((r['request_id'],r['scheduled_ns']),(4,self.epoch+4*10**9))

    def test_burst_equal_time_skips_whole_batch(self):
        r=h.select_restore_arrival(self.epoch,self.burst,self.epoch,self.epoch+4*10**9)
        self.assertEqual(r['request_id'],8)

    def test_selection_after_eligibility_uses_actual_selection_time(self):
        r=h.select_restore_arrival(self.epoch,self.steady,self.epoch,self.epoch+2*10**9)
        self.assertEqual(r['request_id'],3)

    def test_no_future_is_immediate_work_completion_forced_NC(self):
        r=h.select_restore_arrival(self.epoch,self.steady,self.epoch,self.epoch+47*10**9)
        self.assertEqual(r['action'],'immediate_for_work_completion_NC')
        self.assertTrue(r['forced_scene_not_covered'])
        self.assertIsNone(r['request_id'])

    def test_invalid_schedule_or_time_rejects(self):
        for offsets in [self.steady[:-1], self.steady+[48*10**9], [0]*48,
                        [True]+self.steady[1:], [1]+self.steady[1:]]:
            with self.subTest(offsets=offsets[:3]), self.assertRaises(ValueError):
                h.select_restore_arrival(self.epoch,offsets,self.epoch,self.epoch)
        with self.assertRaises(ValueError):
            h.select_restore_arrival(self.epoch,self.steady,self.epoch+1,self.epoch)

    def test_three_argument_wrapper_same_policy(self):
        self.assertEqual(h.select_restore_slot(self.epoch,self.epoch,self.steady),
                         h.select_restore_arrival(self.epoch,self.steady,self.epoch,self.epoch))


class DispatchTests(unittest.TestCase):
    def check(self,row=None,now=None,payload=76*h.MIB,session='session',gpu='GPU-known'):
        row=sample() if row is None else row
        return h.validate_restore_dispatch_sample(row,10_000_001_000 if now is None else now,payload,session,gpu)

    def test_valid_original_floors_and_no_input_mutation(self):
        row=sample();before=copy.deepcopy(row);r=self.check(row)
        self.assertEqual(r['status'],'PASS',r)
        self.assertEqual(row,before)
        self.assertEqual(r['queries_performed'],0)
        self.assertEqual(r['valid_through_monotonic_ns'],row['windows']['request_published_monotonic_ns']+h.MAX_RECEIPT_AGE_NS)
        self.assertEqual(r['sample_canonical_sha256'],hashlib.sha256(json.dumps(row,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest())

    def test_windows_and_wsl_exact_floors_pass(self):
        self.assertEqual(self.check()['status'],'PASS')

    def test_floor_one_byte_below_rejects(self):
        for role in ['windows','wsl','gpu']:
            row=sample()
            if role=='windows':
                row['windows']['available_bytes']-=1;row['windows']['response']['available_bytes']-=1
            elif role=='wsl':row['resources']['mem_available_bytes']-=1
            else:
                row['resources']['gpu_free_bytes']=h.GPU_RUNTIME_FLOOR-1
                row['resources']['monitor']['free_bytes']=h.GPU_RUNTIME_FLOOR-1
            with self.subTest(role=role):self.assertEqual(self.check(row)['status'],'FAIL')

    def test_restore_strict_headroom_equal_fails_plus_one_passes(self):
        row=sample();required=76*h.MIB+h.GPU_RUNTIME_FLOOR
        row['resources']['gpu_free_bytes']=row['resources']['monitor']['free_bytes']=required
        self.assertIn('RESTORE_STRICT_GPU_HEADROOM',self.check(row)['errors'])
        row['resources']['gpu_free_bytes']+=1;row['resources']['monitor']['free_bytes']+=1
        self.assertEqual(self.check(row)['status'],'PASS')

    def test_three_seconds_inclusive_but_one_nanosecond_more_fails(self):
        boundary=sample()['windows']['request_published_monotonic_ns']+h.MAX_RECEIPT_AGE_NS
        self.assertEqual(self.check(now=boundary)['status'],'PASS')
        self.assertIn('WINDOWS_OBSERVATION_STALE_OR_FUTURE',self.check(now=boundary+1)['errors'])

    def test_old_measurement_cannot_hide_behind_recent_completion(self):
        row=sample();row['end_ns']=14_000_000_000
        self.assertEqual(self.check(row,now=row['end_ns'])['status'],'FAIL')

    def test_dispatch_before_sample_complete_rejects(self):
        self.assertIn('SAMPLE_TIME_ORDER',self.check(now=10_000_000_099)['errors'])

    def test_nonce_mismatch_or_dirty_history_rejects(self):
        row=sample();row['windows']['response']['nonce']='c'*32
        self.assertIn('WINDOWS_NONCE_MISMATCH',self.check(row)['errors'])
        row=sample();row['windows']['mismatched_response_nonces']=['old']
        self.assertIn('WINDOWS_NONCE_HISTORY_NOT_CLEAN',self.check(row)['errors'])

    def test_monitor_session_uuid_and_failure_reject(self):
        self.assertIn('NVML_SESSION_MISMATCH',self.check(session='wrong')['errors'])
        self.assertIn('NVML_GPU_IDENTITY_MISMATCH',self.check(gpu='wrong')['errors'])
        for key,value in [('status','ERROR'),('errors',['bad']),('calls',[dict(stage='nvmlDeviceGetMemoryInfo',nvml_result=1)])]:
            row=sample();row['resources']['monitor'][key]=value
            with self.subTest(key=key):self.assertEqual(self.check(row)['status'],'FAIL')

    def test_gpu_raw_and_sample_disagreement_rejects(self):
        row=sample();row['resources']['monitor']['free_bytes']-=1
        self.assertIn('GPU_AVAILABLE_RECEIPT_MISMATCH',self.check(row)['errors'])

    def test_failure_incomplete_missing_or_nonfinite_row_rejects(self):
        row=sample();row['status']='FAIL';self.assertEqual(self.check(row)['status'],'FAIL')
        row=sample();del row['end_ns'];self.assertEqual(self.check(row)['status'],'FAIL')
        row=sample();row['bad']=float('nan');self.assertEqual(self.check(row)['status'],'FAIL')
        self.assertEqual(self.check([])['status'],'FAIL')

    def test_weakened_declared_floors_reject(self):
        row=sample();row['windows']['minimum_bytes']=1
        self.assertIn('WINDOWS_REQUESTED_FLOOR_WEAKENED',self.check(row)['errors'])
        row=sample();row['resources']['monitor']['ram_floor_bytes']=1
        self.assertIn('MONITOR_ORIGINAL_FLOORS_CHANGED',self.check(row)['errors'])

    def test_invalid_payload_bool_or_missing_expected_identity_rejects(self):
        for payload in [0,-1,True]:
            self.assertIn('INVALID_B_PAYLOAD',self.check(payload=payload)['errors'])
        self.assertEqual(self.check(session='')['status'],'FAIL')

    def test_compatibility_wrapper(self):
        row=sample()
        self.assertEqual(self.check(row),h.validate_dispatch_snapshot(row,10_000_001_000,76*h.MIB,'session','GPU-known'))


if __name__=='__main__':
    unittest.main()
