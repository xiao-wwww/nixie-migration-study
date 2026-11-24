import copy
import unittest
import e5_restore_schedule_audit as a
from test_e5_restore_schedule_v1 import sample


def fixture():
    row=sample();row['ownership_scope']='strict_live_and_registry'
    publication=dict(sample_number=row['number'],sample_canonical_sha256=a.canonical(row),published_ns=row['end_ns']+100)
    guard=dict(status='PASS',errors=[],sample_number=row['number'],sample_canonical_sha256=a.canonical(row),
        snapshot_observed_ns=row['end_ns']+200,sample_publication=publication,validated_ns=row['end_ns']+300,
        actual_command_start_ns=row['end_ns']+400,
        valid_through_monotonic_ns=row['windows']['request_published_monotonic_ns']+3_000_000_000,
        monitor_session='session',gpu_uuid='GPU-known')
    return dict(record=dict(dispatch_sample=guard,dispatch_ns=guard['actual_command_start_ns']),
                samples=[row],publications=[publication],payload=76*1024**2)


class RestoreAuditTests(unittest.TestCase):
    def test_exact_fresh_latest_published_row(self):
        self.assertEqual(a.verify_dispatch_sample(**fixture())['sample_number'],7)

    def test_completed_but_unpublished_future_row_not_latest(self):
        data=fixture();next_row=copy.deepcopy(data['samples'][0]);next_row['number']=8
        next_row['end_ns']+=50;data['samples'].append(next_row)
        data['publications'].append(dict(sample_number=8,sample_canonical_sha256=a.canonical(next_row),
            published_ns=data['record']['dispatch_sample']['snapshot_observed_ns']+1))
        self.assertEqual(a.verify_dispatch_sample(**data)['sample_number'],7)

    def test_older_than_actual_latest_published_row_rejected(self):
        data=fixture();next_row=copy.deepcopy(data['samples'][0]);next_row['number']=8
        data['samples'].append(next_row);data['publications'].append(dict(sample_number=8,
            sample_canonical_sha256=a.canonical(next_row),published_ns=data['record']['dispatch_sample']['snapshot_observed_ns']-1))
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_future_publication_selected_rejected(self):
        data=fixture();data['publications'][0]['published_ns']=data['record']['dispatch_sample']['snapshot_observed_ns']+1
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_row_canonical_hash_tamper(self):
        data=fixture();data['samples'][0]['phase']='other'
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_failed_resource_before_dispatch_rejected(self):
        data=fixture();data['samples'].append(dict(number=8,status='FAIL',end_ns=data['record']['dispatch_ns']-1))
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_stale_at_actual_command_even_if_validation_passed(self):
        data=fixture();data['record']['dispatch_ns']+=3_000_000_000
        data['record']['dispatch_sample']['actual_command_start_ns']=data['record']['dispatch_ns']
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_resource_only_exit_snapshot_not_admitted(self):
        data=fixture();row=data['samples'][0];row['ownership_scope']='certified_role_exit_resource_only'
        fingerprint=a.canonical(row);data['record']['dispatch_sample']['sample_canonical_sha256']=fingerprint
        data['publications'][0]['sample_canonical_sha256']=fingerprint
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_strict_free_equals_payload_plus_one_GiB_fails(self):
        data=fixture();data['payload']=a.GIB
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_nonce_mismatch_fails(self):
        data=fixture();data['samples'][0]['windows']['response']['nonce']='c'*32
        fingerprint=a.canonical(data['samples'][0]);data['record']['dispatch_sample']['sample_canonical_sha256']=fingerprint
        data['publications'][0]['sample_canonical_sha256']=fingerprint
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_wrong_GPU_in_guard_fails(self):
        data=fixture();data['record']['dispatch_sample']['gpu_uuid']='GPU-other'
        with self.assertRaises(ValueError):a.verify_dispatch_sample(**data)

    def test_strict_future_steady(self):
        self.assertEqual(a.selection_expected(100,[i*10**9 for i in range(48)],100,100),(1,10**9+100))

    def test_burst_tie_minimum_id(self):
        self.assertEqual(a.selection_expected(100,[(i//4)*4*10**9 for i in range(48)],100,100),(4,4*10**9+100))

    def test_no_future_is_not_reselection(self):
        self.assertEqual(a.selection_expected(0,[i*10**9 for i in range(48)],0,47*10**9),(None,None))

    def test_selection_before_eligibility_fails(self):
        with self.assertRaises(ValueError):a.selection_expected(0,[i*10**9 for i in range(48)],10,9)


if __name__=='__main__':unittest.main()
