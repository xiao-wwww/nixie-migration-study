import unittest
from analyze_foreground_stalls import audit_requests,union

def fixture():
    request=dict(request_id=1,pid=11,arrival_ns=10,service_start_ns=20,done_ns=50,
        token_timestamps_ns=list(range(30,46)),ttft_ms=20/1e6,tpot_ms=1/1e6,queue_ms=10/1e6,e2e_ms=40/1e6)
    events=[dict(event_type='hybrid_active_set',monotonic_ns=5,active_pids=[11]),
        dict(event_type='hybrid_active_set',monotonic_ns=25,active_pids=[]),
        dict(event_type='hybrid_active_set',monotonic_ns=33,active_pids=[11])]
    critical=dict(observed_end_ns=60,cycles=[dict(stop_ns=24,control_observed_end_ns=34,target_pids=[11])],
        intervals=[dict(stage='copy_gpu_to_shm',start_ns=26,end_ns=35,pid=12)])
    return [request],events,critical

class Foreground(unittest.TestCase):
    def test_phase_partition_and_true_ttft(self):
        r=audit_requests(*fixture());self.assertEqual(r['status'],'DESCRIPTIVE_ONLY')
        row=r['requests'][0];self.assertEqual(sum(p['duration_ns'] for p in row['phases']),40)
        self.assertEqual(row['ttft_phase']['duration_ns'],20)
        self.assertEqual(row['ttft_phase']['absent_from_atomic_active_set_union_ns'],5)
        self.assertEqual(row['ttft_phase']['other_pid_copy_envelope_exposure_union_ns'],4)
    def test_missing_native_active_set_is_not_zero_proof(self):
        a,b,c=fixture();r=audit_requests(a,[],c);self.assertIsNone(r['requests'][0]['ttft_phase']['absent_from_atomic_active_set_union_ns'])
    def test_overlapping_intervals_not_double_counted(self):self.assertEqual(union([(1,5),(3,7),(4,6)],2,8),5)
    def test_bad_metric_rejected(self):
        a,b,c=fixture();a[0]['ttft_ms']=1;self.assertEqual(audit_requests(a,b,c)['status'],'INVALID_INPUT')
    def test_missing_token_rejected(self):
        a,b,c=fixture();a[0]['token_timestamps_ns'].pop();self.assertEqual(audit_requests(a,b,c)['status'],'INVALID_INPUT')
    def test_time_regression_rejected(self):
        a,b,c=fixture();a[0]['token_timestamps_ns'][1]=29;self.assertEqual(audit_requests(a,b,c)['status'],'INVALID_INPUT')
    def test_duplicate_request_rejected(self):
        a,b,c=fixture();a.append(dict(a[0]));self.assertEqual(audit_requests(a,b,c)['status'],'INVALID_INPUT')

if __name__=='__main__':unittest.main()
