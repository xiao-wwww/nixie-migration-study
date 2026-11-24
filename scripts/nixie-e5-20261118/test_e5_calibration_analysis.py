"""Small CPU fixtures for accounting bounds; no case/GPU/framework execution."""
import unittest
import e5_calibration_analysis as m


def record(role,t,committed,pending=0):
    return dict(role=role,monotonic_ns=t,committed_bytes=committed,pending_bytes=pending,
        reservation_upper_bytes=committed+pending,raw_event=dict(role=role,monotonic_ns=t))


class AccountingFixtures(unittest.TestCase):
    def test_unrelated_peaks_are_not_simultaneous(self):
        rows=m.merged_ledger(dict(A=[record('A',1,8),record('A',2,2)],B=[],C=[record('C',3,8)]))
        self.assertEqual(m.peak(rows,['A','C'],'committed_bytes')['bytes'],10)
        self.assertNotEqual(m.peak(rows,['A','C'],'committed_bytes')['bytes'],16)

    def test_pending_is_upper_reservation_not_allocated(self):
        rows=m.merged_ledger(dict(A=[record('A',1,4,7)],B=[],C=[]))
        self.assertEqual(m.peak(rows,['A'],'committed_bytes')['bytes'],4)
        self.assertEqual(m.peak(rows,['A'],'reservation_upper_bytes')['bytes'],11)

    def test_off_gpu_B_logical_credit_excluded_from_AC(self):
        rows=m.merged_ledger(dict(A=[record('A',1,2)],B=[record('B',2,6)],C=[record('C',3,4)]))
        self.assertEqual(m.peak(rows,['A','C'],'committed_bytes')['bytes'],6)
        self.assertEqual(m.peak(rows,['A','B','C'],'committed_bytes')['bytes'],12)

    def test_phase_boundary_carries_state_without_fabricating_sample(self):
        rows=m.merged_ledger(dict(A=[record('A',1,5),record('A',4,3)],B=[],C=[]))
        value=m.peak(rows,['A'],'committed_bytes',2,3)
        self.assertEqual(value['bytes'],5);self.assertEqual(value['observed_ledger_timestamp_ns'],1)

    def proof_fixture(self):
        config=dict(session_id='s',roles=dict(A=dict(pid=11,starttime_ticks=20,quota_bytes=16*m.MIB)))
        storage=dict(pid=11,starttime_ticks=20,monotonic_ns=4,storages=[dict(name='weight',pointer=4096,bytes=128),dict(name='alias',pointer=4160,bytes=64)])
        events=[dict(event_type='allocation_map',e5=True,pid=11,base=4096,bytes=2*m.MIB,allocation_id='1<2>',monotonic_ns=3)]
        life={('A',1,2):dict(bytes=2*m.MIB,commit_ns=2,free_ns=30)}
        return storage,events,config,life

    def test_aliases_do_not_double_count_tensor_or_rounded_handle(self):
        storage,events,config,life=self.proof_fixture()
        value=m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)
        self.assertEqual(value['named_tensor_unique_storage_bytes'],128)
        self.assertEqual(value['persistent_rounded_handle_lower_bytes'],2*m.MIB)

    def test_wrong_generation_cannot_substitute(self):
        storage,events,config,life=self.proof_fixture();events[0]['allocation_id']='1<3>'
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)

    def test_early_free_cannot_prove_shared_lifetime(self):
        storage,events,config,life=self.proof_fixture();life[('A',1,2)]['free_ns']=10
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)

    def test_future_map_cannot_support_past_storage(self):
        storage,events,config,life=self.proof_fixture();events[0]['monotonic_ns']=6
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)

    def test_no_common_full_C_interval_is_rejected(self):
        storage,events,config,life=self.proof_fixture()
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[15,15],20)

    def test_strict_upper_capacity_and_explicit_margin(self):
        value=m.feasible_interval(12*m.MIB,16*m.MIB,2*m.MIB,6*m.MIB,15*m.MIB)
        self.assertEqual((value['integer_MiB_lower'],value['integer_MiB_upper']),(14,15))
        self.assertEqual(value['configured_cap_counterfactual_deficit_lower_bytes'],m.MIB)
        self.assertTrue(value['B_sufficient_for_proven_deficit'])

    def test_equal_bounds_do_not_create_pressure_interval(self):
        value=m.feasible_interval(12*m.MIB,16*m.MIB,4*m.MIB,6*m.MIB,16*m.MIB)
        self.assertFalse(value['nonempty_byte_interval']);self.assertFalse(value['nonempty_integer_MiB_interval'])

    def test_primary_context_metadata_is_not_a_credit_transaction(self):
        config=dict(session_id='s',roles={r:dict(pid=i,starttime_ticks=2,quota_bytes=16*m.MIB) for i,r in enumerate(m.ROLES,1)})
        event=dict(event_type='e5_credit',session_id='s',role='A',pid=1,starttime_ticks=2,phase='primary_context_verified',monotonic_ns=1,extra=dict(current=5,primary=5))
        series,life,failures,metadata=m.credit_series([event],config)
        self.assertEqual(series['A'],[]);self.assertEqual(life,{});self.assertFalse(failures);self.assertEqual(len(metadata),1)


if __name__=='__main__':unittest.main()
