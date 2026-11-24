"""Small CPU fixtures for accounting bounds; no case/GPU/framework execution."""
import unittest
import copy
import e5_calibration_analysis_v2 as m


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


class RetirementFixtures(unittest.TestCase):
    proof_fixture=AccountingFixtures.proof_fixture
    def retirement_fixture(self):
        config=dict(session_id='s',strategy='wait',roles={r:dict(pid=11+i,starttime_ticks=20,quota_bytes=16*m.MIB) for i,r in enumerate(m.ROLES)})
        series={r:[record(r,5,2*m.MIB)] for r in m.ROLES}
        life={(r,1,2):dict(bytes=2*m.MIB,commit_ns=2,free_ns=None,allocation_pointer=4096) for r in m.ROLES}
        replay={};raw={}
        for role,identity in config['roles'].items():
            receipt=dict(status='PROCESS_EXIT_OWNERSHIP_RETIRED',session_id='s',role=role,
                identity={k:identity[k] for k in ('pid','starttime_ticks')},exit_code=0,worker_result_sha256='a'*64,
                child_exit_observed_ns=10,child_reaped_observed_ns=11,daemon_guard_completed_ns=15,
                daemon_guard_action='c_released' if role=='C' else 'admit_c' if role=='B' else 'finish',
                raw_exit_receipt=f'exits/{role}.json',raw_registry_drain=f'exits/{role}-registry-drain.json')
            raw[receipt['raw_exit_receipt']]=dict(receipt)
            raw[receipt['raw_registry_drain']]=dict(status='PASS',role=role,polls=[dict(monotonic_ns=12,inventory=[])])
            replay[role]=dict(final_pending=0,terminal_committed_bytes=2*m.MIB,ownership_retirement=receipt,
                terminal_allocations=[dict(pointer=4096,bytes=2*m.MIB,handles=[dict(idx=1,generation=2,bytes=2*m.MIB)])])
        report=dict(schema='e5-three-role-protocol-audit-v3',checker_sha256=m.PROTOCOL_V3_SHA,status='PASS',protocol_verified=True,errors=[],missing=[],details=dict(credit_replay=replay))
        return report,config,series,life,raw

    def test_retirement_closes_effective_ownership_not_raw_credit_or_free(self):
        report,config,series,life,raw=self.retirement_fixture();original=copy.deepcopy(series)
        retired=m.apply_ownership_retirements(report,config,series,life,raw.__getitem__)
        self.assertEqual(series,original);self.assertIsNone(life[('A',1,2)]['free_ns'])
        self.assertEqual(life[('A',1,2)]['ownership_retirement_ns'],15)
        self.assertIsNone(life[('A',1,2)]['physical_release_ns'])
        curve=m.ownership_ledger(series,retired)
        self.assertEqual(curve[-1]['roles']['A']['committed_bytes'],2*m.MIB)
        self.assertEqual(curve[-1]['roles']['A']['effective_owned_committed_bytes'],0)
        self.assertFalse(any(e.get('phase')=='free' for e in curve[-1]['events']))

    def test_pending_or_nonzero_exit_cannot_be_retired(self):
        for mutation in ('pending','exit'):
            report,config,series,life,raw=self.retirement_fixture()
            if mutation=='pending':series['A'][-1]['pending_bytes']=1
            else:report['details']['credit_replay']['A']['ownership_retirement']['exit_code']=1
            with self.assertRaises(ValueError):m.apply_ownership_retirements(report,config,series,life,raw.__getitem__)

    def test_wrong_generation_or_reused_pid_is_rejected(self):
        for mutation in ('generation','identity'):
            report,config,series,life,raw=self.retirement_fixture();summary=report['details']['credit_replay']['A']
            if mutation=='generation':summary['terminal_allocations'][0]['handles'][0]['generation']=3
            else:summary['ownership_retirement']['identity']['starttime_ticks']=21
            with self.assertRaises(ValueError):m.apply_ownership_retirements(report,config,series,life,raw.__getitem__)

    def test_daemon_guard_must_follow_actual_exit_and_registry_drain(self):
        report,config,series,life,raw=self.retirement_fixture()
        raw['exits/A-registry-drain.json']['polls'][-1]['monotonic_ns']=16
        with self.assertRaises(ValueError):m.apply_ownership_retirements(report,config,series,life,raw.__getitem__)

    def test_B_held_gpu_zero_preserves_logical_credit_and_pending_distinction(self):
        series=dict(A=[record('A',1,4,7)],B=[record('B',2,6)],C=[])
        curve=m.ownership_ledger(series,{},(3,6));held=next(x for x in curve if x['monotonic_ns']==3)
        self.assertEqual(held['roles']['B']['committed_bytes'],6)
        self.assertEqual(held['roles']['B']['effective_owned_committed_bytes'],6)
        self.assertEqual(held['roles']['B']['managed_on_gpu_committed_upper_bytes'],0)
        self.assertEqual(held['roles']['A']['managed_on_gpu_reservation_upper_bytes'],11)
        self.assertEqual(curve[-1]['roles']['B']['managed_on_gpu_committed_upper_bytes'],6)

    def test_post_retirement_credit_is_not_allowed(self):
        report,config,series,life,raw=self.retirement_fixture()
        retired=m.apply_ownership_retirements(report,config,series,life,raw.__getitem__)
        series['A'].append(record('A',16,2*m.MIB))
        with self.assertRaises(ValueError):m.ownership_ledger(series,retired)

    def test_named_generation_may_end_by_verified_retirement_without_free(self):
        storage,events,config,life=self.proof_fixture();one=life[('A',1,2)]
        one.update(free_ns=None,ownership_retirement_verified=True,ownership_retirement_kind='verified_process_exit_nonexportable_ownership',ownership_retirement_ns=30,physical_release_ns=None)
        value=m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)
        self.assertEqual(value['persistent_rounded_handle_lower_bytes'],2*m.MIB)
        self.assertIsNone(value['handles'][0]['lifetime']['free_ns'])
        one['ownership_retirement_verified']=False
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)

    def test_later_retirement_does_not_resurrect_early_explicit_free(self):
        storage,events,config,life=self.proof_fixture()
        life[('A',1,2)].update(free_ns=10,ownership_retirement_verified=True,ownership_retirement_kind='verified_process_exit_nonexportable_ownership',ownership_retirement_ns=30)
        with self.assertRaises(ValueError):m.persistent_storage_bound('A',storage,events,config,life,[5,15],20)


if __name__=='__main__':unittest.main()
