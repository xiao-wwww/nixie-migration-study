import copy,unittest
from validate_backend_order import audit

def e(typ,t,cycle=1,rid=1,**kw):
    out=dict(event_type=typ,monotonic_ns=t,migration_cycle_id=cycle,reservation_id=rid,
        pid=11,device=0,allocation_id='7<2>',planned_bytes=64)
    out.update(kw);return out

def producer(start=2,end=5,cycle=1,rid=1,source='gpu'):
    return [e('shm_reserve',start-1,cycle,rid),e('migration_start',start,cycle,source=source,destination='shm'),
        e('migration_end',end,cycle,source=source,destination='shm',duration_ns=end-start,success=True,bytes=64,error=None),
        e('shm_ready_publish',end+1,cycle,rid,producer=source)]

def consumer(start=8,end=10,cycle=1,rid=1,destination='hostmem'):
    return [e('shm_ready_acquire',start-1,cycle,rid,consumer='gpu' if destination=='gpu' else 'backend'),
        e('migration_start',start,cycle,source='shm',destination=destination),
        e('migration_end',end,cycle,source='shm',destination=destination,duration_ns=end-start,success=True,bytes=64,error=None)]

class Ordering(unittest.TestCase):
    def check(self,events,status='PASS_ORDERED_EVIDENCE',code=None):
        result=audit(events);self.assertEqual(result['status'],status,result)
        if code:self.assertIn(code,[i['code'] for i in result['issues']])
        return result
    def test_valid_gpu_to_host(self):self.check(producer()+consumer())
    def test_valid_backend_fill_h2d(self):self.check(producer(source='storage')+consumer(destination='gpu'))
    def test_backend_start_before_reserve_valid(self):
        x=producer(source='hostmem');x[0]['monotonic_ns']=3;self.check(x+consumer(destination='gpu'))
    def test_cross_cycle_ready_survives(self):self.check(producer()+consumer(cycle=8))
    def test_same_id_multiple_reservations_and_epochs(self):
        self.check(producer()+consumer()+producer(20,25,cycle=2,rid=2,source='hostmem')+consumer(30,35,cycle=2,rid=2,destination='gpu'))
    def test_fallback_matches_start_by_duration(self):
        x=producer()+consumer();x[-1]['destination']='storage'
        self.assertEqual(self.check(x)['counts']['hostmem_to_storage_fallbacks'],1)
    def test_acquire_before_publication(self):
        x=producer()+consumer();x[4]['monotonic_ns']=4
        self.check(x,'FAIL','ACQUIRE_BEFORE_VALID_PUBLICATION')
    def test_consumer_without_acquire(self):self.check(producer()+consumer()[1:],'FAIL','NO_UNIQUE_READY_ACQUIRE')
    def test_cancelled_does_not_publish(self):
        x=producer()[:3];x[-1].update(event_type='migration_cancelled',success=None,bytes=None,error='AlreadyFreed: no copy')
        self.check(x,'UNMEASURED')
        self.check(x+[e('shm_ready_publish',6,producer='gpu')],'FAIL','CANCELLED_OR_FAILED_PRODUCER_PUBLISHED')
    def test_failed_does_not_publish(self):
        x=producer();x[2].update(success=False,bytes=None,error='Failure');self.check(x,'FAIL','CANCELLED_OR_FAILED_PRODUCER_PUBLISHED')
    def test_alreadyfreed_cannot_be_success(self):
        x=producer();x[2]['error']='AlreadyFreed';self.check(x,'FAIL','INVALID_COPY_SUCCESS')
    def test_wrong_generation(self):
        x=producer()+consumer();x[4]['allocation_id']='7<3>';self.check(x,'FAIL','ACQUIRE_IDENTITY_MISMATCH')
    def test_wrong_reservation(self):
        x=producer()+consumer();x[4]['reservation_id']=99;self.check(x,'FAIL','NO_UNIQUE_READY_ACQUIRE')
    def test_reuse_readiness_cannot_authorize_second_copy(self):
        self.check(producer()+consumer()+consumer(15,18),'FAIL','ACQUIRE_BEFORE_VALID_PUBLICATION')
    def test_reused_reservation_id_rejected(self):
        self.check(producer()+consumer()+producer(20,25,cycle=2),'FAIL','RESERVATION_ID_REUSED')
    def test_new_reservation_cannot_overwrite_live_ready(self):
        self.check(producer()+producer(20,25,cycle=2,rid=2),'FAIL','OVERWRITE_LIVE_RESERVATION')
    def test_duplicate_end_rejected(self):
        x=producer()+consumer();x.append(copy.deepcopy(x[2]));self.check(x,'FAIL','DUPLICATE_OPERATION_TERMINAL')
    def test_bad_bytes_never_count_success(self):
        x=producer();x[2]['bytes']='64';r=self.check(x,'FAIL','INVALID_COPY_SUCCESS');self.assertEqual(r['counts'].get('successful_transfers',0),0)
    def test_missing_initial_history_unmeasured(self):
        self.check([e('shm_ready_acquire',7,consumer='gpu')],'UNMEASURED')
    def test_bounded_initial_declaration_never_strict_pass(self):
        initial=[dict(pid=11,device=0,allocation_id='7<2>',planned_bytes=64,reservation_id=1,observed_before_ns=5,ready=True)]
        self.assertEqual(audit(consumer(destination='gpu'),initial)['status'],'UNMEASURED')
    def test_legacy_early_probe_not_claimed_actual_read(self):
        x=[z for z in producer()+consumer(4,10) if z['event_type'].startswith('migration_')]
        for z in x:z.pop('migration_cycle_id',None)
        r=self.check(x,'UNMEASURED');self.assertEqual(len(r['legacy_observations']),1)
    def test_partial_end_missing_start(self):
        self.check([e('shm_reserve',1),e('migration_end',5,source='gpu',destination='shm',duration_ns=3,success=True,bytes=64)],'UNMEASURED')
    def test_reservation_only_is_not_coverage(self):self.check([e('shm_reserve',1)],'UNMEASURED')
    def test_unpublished_success_is_not_complete(self):self.check(producer()[:3],'UNMEASURED')
    def test_unconsumed_valid_resident_is_not_consumer_coverage(self):self.check(producer(),'UNMEASURED')
    def test_valid_no_rpc_cancellation_does_not_add_coverage(self):
        from test_validate_terminal_d2h import fixture
        r=self.check(fixture(False),'UNMEASURED');self.assertEqual(r['counts']['cancelled_unsubmitted_no_copy'],1)
        self.assertEqual(r['counts'].get('successful_transfers',0),0)
    def test_valid_copy_plus_other_dead_owner(self):
        from test_validate_terminal_d2h import fixture
        x=fixture(False)
        for q in x:q['pid']=22
        r=self.check(producer()+consumer()+x)
        self.assertEqual(r['counts']['successful_transfers'],2)
    def test_unproved_no_rpc_stays_failure(self):
        from test_validate_terminal_d2h import fixture
        x=fixture(False);x[0]['os_confirmed_dead']=False
        self.check(producer()+consumer()+x,'FAIL','TERMINAL_INVALID_DEATH_OR_NO_COPY_PROOF')

if __name__=='__main__':unittest.main()
