"""Small deterministic CPU fixtures for prospectively declared resident sets."""
import copy
import unittest
import e5_calibration_analysis_v3b as m


def fixture():
    config=dict(session_id='s',strategy='global',roles={r:dict(pid=i+1,starttime_ticks=100+i,quota_bytes=64*m.MIB) for i,r in enumerate(m.ROLES)})
    events=[];life={};named={};allocs={}
    def event(kind,t,role=None,**extra):
        row=dict(event_type=kind,monotonic_ns=t,_file=(role or 'daemon')+'.log',_line=len(events)+1,**extra)
        if role:row.update(role=role,pid=config['roles'][role]['pid'])
        events.append(row);return row
    def credit(role,t,size):
        h=dict(idx=1,generation=1,bytes=size);allocation=dict(pointer=4096,bytes=size,handles=[h])
        snapshot=dict(cap_bytes=64*m.MIB,pending_bytes=0,logical_committed_bytes=size,allocations=[allocation]);allocs[role]=snapshot
        e=event('e5_credit',t,role,phase='commit',extra=dict(credit=snapshot,pointer=4096,handles=[h]))
        life[(role,1,1)]=dict(bytes=size,commit_ns=t,free_ns=100,allocation_pointer=4096,commit=m.pointer(e))
        if role!='B':
            event('allocation_map',t+1,role,e5=True,base=4096,bytes=size,allocation_id='1<1>')
            named[role]=dict(handles=[h])
        return h
    ah=credit('A',1,2*m.MIB);bh=credit('B',2,6*m.MIB);ch=credit('C',3,4*m.MIB)
    def ack(role,t,on,off):
        identity=config['roles'][role]
        return event('e5_sidecar',t,role,phase='ack',ack=dict(session_id='s',role=role,action='Probe',pid=identity['pid'],starttime_ticks=identity['starttime_ticks'],device=0,
            managed_inventory_complete=True,single_host_thread=True,on_gpu_handles=copy.deepcopy(on),off_gpu_handles=copy.deepcopy(off),credit=copy.deepcopy(allocs[role])))
    event('migration_end',6,'B',allocation_id='1<1>',source='gpu',destination='shm',bytes=bh['bytes'],success=True,migration_cycle_id=1)
    event('shm_ready_publish',7,'B',allocation_id='1<1>',planned_bytes=bh['bytes'],migration_cycle_id=1)
    event('gpu_space_token',8,'B',allocation_id='1<1>',released_bytes=bh['bytes'],copy_success=True,reason='Copied',migration_cycle_id=1)
    ack('B',9,[],[bh]);ack('A',20,[ah],[]);ack('C',22,[ch],[])
    event('migration_end',80,'B',allocation_id='1<1>',source='shm',destination='gpu',bytes=bh['bytes'],success=True,migration_cycle_id=2)
    sealed=dict(handles=[bh],payload_bytes=bh['bytes'],credit=copy.deepcopy(allocs['B']))
    witnesses=[dict(ack=copy.deepcopy(e['ack']),file='inventories/mock/response.json',command_file='inventories/mock/command.json',command_start_ns=e['monotonic_ns']-1,completed_monotonic_ns=e['monotonic_ns']+1,command_end_ns=e['monotonic_ns']+2) for e in events if e.get('ack')]
    return dict(events=events,config=config,lifetimes=life,sealed=sealed,window=[10,50],releases=dict(A=60,C=70),named=named,qualified=True,inventory_witnesses=witnesses)


class FullResidentFixtures(unittest.TestCase):
    def run_fixture(self,f=None):return m.full_resident_counterfactual(**(f or fixture()))
    def rejected(self,f,reason):
        r=self.run_fixture(f)
        self.assertFalse(r['qualified']);self.assertTrue(any(reason in x['reasons'] for x in r['rejected_intervals']),r)
        return r
    def test_common_lifetime_not_atomic_probe_sum(self):
        r=self.run_fixture();self.assertTrue(r['qualified']);self.assertEqual(r['counterfactual_keep_B_resident_ABC_lower_bytes'],12*m.MIB)
        self.assertFalse(r['serial_probe_values_summed']);self.assertFalse(r['actual_ABC_execution'])
    def test_same_pointer_different_roles_never_merged(self):
        p=self.run_fixture()['eligible_intervals'][0]['role_proofs'];self.assertEqual(p['A']['bytes']+p['C']['bytes'],6*m.MIB)
    def test_witness_before_birth_cannot_prove_residency(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='A')['monotonic_ns']=0
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_witness_after_release_cannot_bridge_interval(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='A')['monotonic_ns']=61
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_same_idx_wrong_generation_refused(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='A')['ack']['on_gpu_handles'][0]['generation']=2
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_wrong_process_generation_witness_refused(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='A')['ack']['starttime_ticks']+=1
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_complete_set_not_subset(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='A')['ack']['on_gpu_handles'].append(dict(idx=2,generation=1,bytes=2*m.MIB))
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_missing_map(self):
        f=fixture();f['events']=[e for e in f['events'] if not(e['event_type']=='allocation_map' and e['role']=='A')]
        self.rejected(f,'A_GENERATION_MAP_OR_CREDIT_MISMATCH')
    def test_map_observation_adds_deterministic_boundary(self):
        f=fixture();next(e for e in f['events'] if e['event_type']=='allocation_map' and e['role']=='A')['monotonic_ns']=15
        r=self.run_fixture(f);self.assertEqual(r['eligible_intervals'][0]['interval_ns'],[15,50]);self.assertEqual(r['rejected_intervals'][0]['interval_ns'],[10,15])
    def test_pending_not_resident_bytes(self):
        f=fixture();next(e for e in f['events'] if e['event_type']=='e5_credit' and e['role']=='A')['extra']['credit']['pending_bytes']=2*m.MIB
        self.rejected(f,'A_PENDING_RESERVATION')
    def test_free_after_short_interval_but_before_role_release_rejected(self):
        f=fixture();f['lifetimes'][('A',1,1)]['free_ns']=55
        self.rejected(f,'A_GENERATION_NOT_RETAINED_TO_RELEASE_BEGIN')
    def test_retirement_does_not_override_earlier_real_free(self):
        f=fixture();f['lifetimes'][('A',1,1)].update(free_ns=55,ownership_retirement_verified=True,ownership_retirement_kind='verified_process_exit_nonexportable_ownership',ownership_retirement_ns=120)
        self.rejected(f,'A_GENERATION_NOT_RETAINED_TO_RELEASE_BEGIN')
    def test_verified_process_retirement_preserves_free_none(self):
        f=fixture();f['lifetimes'][('A',1,1)].update(free_ns=None,ownership_retirement_verified=True,ownership_retirement_kind='verified_process_exit_nonexportable_ownership',ownership_retirement_ns=120)
        r=self.run_fixture(f);self.assertTrue(r['qualified']);self.assertIsNone(r['eligible_intervals'][0]['role_proofs']['A']['handles'][0]['free_ns'])
    def test_B_off_set_mismatch(self):
        f=fixture();next(e for e in f['events'] if e.get('ack',{}).get('role')=='B')['ack']['off_gpu_handles']=[]
        self.rejected(f,'B_EXACT_OFF_GPU_WITNESS_MISSING')
    def test_B_credit_mutation_refuses_whole_window(self):
        f=fixture();e=copy.deepcopy(next(e for e in f['events'] if e['event_type']=='e5_credit' and e['role']=='B'));e['monotonic_ns']=30;f['events'].append(e)
        self.rejected(f,'B_CREDIT_MUTATED_IN_BASE_WINDOW')
    def test_B_publish_missing_not_inferred_from_copy(self):
        f=fixture();f['events']=[e for e in f['events'] if e['event_type']!='shm_ready_publish'];self.rejected(f,'B_PUBLICATION_OR_SPACE_TOKEN_MISSING')
    def test_B_restore_intersects_window(self):
        f=fixture();next(e for e in f['events'] if e['event_type']=='migration_end' and e['source']=='shm')['monotonic_ns']=40
        self.rejected(f,'B_RESTORE_OVERLAPS_BASE_WINDOW')
    def test_A_migration_refuses_lower(self):
        f=fixture();f['events'].append(dict(event_type='migration_start',pid=1,monotonic_ns=25))
        self.rejected(f,'A_OR_C_MIGRATION_PRESENT')
    def test_named_lower_must_be_contained(self):
        f=fixture();f['named']['A']['handles']=[dict(idx=2,generation=1,bytes=2*m.MIB)];self.rejected(f,'A_NAMED_STATE_NOT_CONTAINED')
    def test_all_eligible_intervals_and_max_ties_retained(self):
        f=fixture();e=copy.deepcopy(next(e for e in f['events'] if e['event_type']=='e5_credit' and e['role']=='A'));e['monotonic_ns']=30;f['events'].append(e)
        r=self.run_fixture(f);self.assertEqual([x['interval_ns'] for x in r['eligible_intervals']],[[10,30],[30,50]]);self.assertEqual(r['maximum_tie_interval_ids'],[1,2])
    def test_zero_window_missing(self):
        f=fixture();f['window']=[10,10];r=self.run_fixture(f);self.assertEqual(r['status'],'MISSING_NO_QUALIFIED_COMMON_INTERVAL')
    def test_unqualified_prefix_cannot_be_qualified_by_interval(self):
        f=fixture();f['qualified']=False;r=self.run_fixture(f);self.assertFalse(r['qualified']);self.assertTrue(r['eligible_intervals'])
    def test_unconsumed_raw_ACK_cannot_prove_residency(self):
        f=fixture();f['inventory_witnesses']=[w for w in f['inventory_witnesses'] if w['ack']['role']!='A']
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_inventory_response_different_ACK_cannot_join(self):
        f=fixture();next(w for w in f['inventory_witnesses'] if w['ack']['role']=='A')['ack']['credit']['pending_bytes']=1
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_raw_ACK_outside_consuming_command_cannot_join(self):
        f=fixture();next(w for w in f['inventory_witnesses'] if w['ack']['role']=='A')['command_start_ns']=21
        self.rejected(f,'A_COMPLETE_ON_GPU_LIFETIME_WITNESS_MISSING')
    def test_wait_has_no_counterfactual(self):
        f=fixture();f['config']['strategy']='wait';self.assertEqual(self.run_fixture(f)['status'],'NOT_APPLICABLE_WAIT')


if __name__=='__main__':unittest.main()
