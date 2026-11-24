import copy, unittest
from validate_terminal_d2h import audit,validate_protocol_with_terminal_cancellation

def e(kind,t,**kw):
    d=dict(event_type=kind,monotonic_ns=t,migration_cycle_id=1,pid=11,device=0,allocation_id='7<2>',planned_bytes=64,source='gpu',destination='shm')
    d.update(kw);return d

def fixture(submitted=True,transport=False,h2d=False):
    reason=('D2H transport error cancelled after OS-confirmed exit: closed' if transport else
            'Failed D2H response cancelled after OS-confirmed owner exit') if submitted else 'OS-dead owner: D2H not submitted'
    out=[]
    if submitted:
        out.append(e('migration_start',2))
        if not transport:out.append(e('migration_response_failure',3,policy='typed_failure_requires_os_death',copy_success=False,reason='CUDA_ERROR_DEINITIALIZED',quiescent=False))
    out += [e('migration_process_exit_cancelled',5,os_confirmed_dead=True,os_death_observed_ns=4,rpc_submitted=submitted,copy_success=False,data_ready=False,reason=reason),
            e('migration_cancelled',6,success=False,bytes=0,error=reason,duration_ns=4 if submitted else None)]
    if not h2d:out.append(e('gpu_space_token',7,reason='ProcessExited',released_bytes=64,copy_success=False))
    out.append(e('migration_workers_drained',8,active_workers=0))
    if h2d:
        for x in out:x.update(source='shm',destination='gpu')
        for x in out:
            for field in ('reason','error'):
                if field in x:x[field]=x[field].replace('D2H','H2D')
    return out

class Terminal(unittest.TestCase):
    def check(self,x,status='PASS_OS_DEAD_NO_COPY',code=None):
        r=audit(x);self.assertEqual(r['status'],status,r)
        if code:self.assertIn(code,[q['code'] for q in r['errors']])
        self.assertEqual(r['successful_copy_bytes'],0);return r
    def test_typed_failure_after_death(self):self.check(fixture())
    def test_transport_after_death(self):self.check(fixture(transport=True))
    def test_unsubmitted_no_start(self):
        r=self.check(fixture(False));self.assertEqual(r['accepted_unsubmitted_endpoint_indices'],[1])
    def test_unsubmitted_reserved_but_unpublished(self):self.check([e('shm_reserve',1,reservation_id=1)]+fixture(False))
    def test_h2d_unsubmitted(self):self.check(fixture(False,h2d=True))
    def test_h2d_submitted(self):self.check(fixture(h2d=True))
    def test_h2d_inflight_input_fill_may_finish(self):
        self.check(fixture(False,h2d=True)+[e('migration_end',7,source='storage',destination='shm',success=True)])
    def test_live_failure(self):self.check([e('migration_response_failure',3,copy_success=False)],'FAIL','FAILURE_NOT_VALIDATED_AS_OS_DEAD')
    def test_wrongidentity_success_cannot_cancel(self):
        x=fixture();x=[q for q in x if q['event_type']!='migration_response_failure']
        x.append(e('migration_end',3,success=False,error='Success wrong identity'))
        self.check(x,'FAIL','NO_UNIQUE_TYPED_FAILURE')
    def test_wrongidentity_alreadyfreed_cannot_cancel(self):
        x=fixture();x[1]['allocation_id']='7<3>';self.check(x,'FAIL','NO_UNIQUE_TYPED_FAILURE')
    def test_false_death(self):
        x=fixture();x[2]['os_confirmed_dead']=False;self.check(x,'FAIL','INVALID_DEATH_OR_NO_COPY_PROOF')
    def test_future_death(self):
        x=fixture();x[2]['os_death_observed_ns']=9;self.check(x,'FAIL','INVALID_DEATH_OR_NO_COPY_PROOF')
    def test_failure_after_death(self):
        x=fixture();x[2]['os_death_observed_ns']=2;self.check(x,'FAIL','INVALID_TYPED_FAILURE_PROOF')
    def test_false_copy_bytes(self):
        x=fixture();x[3]['bytes']=64;self.check(x,'FAIL','CANCELLATION_REPORTED_AS_COPY')
    def test_wrong_duration(self):
        x=fixture();x[3]['duration_ns']=3;self.check(x,'FAIL','SUBMITTED_CANCEL_WITHOUT_UNIQUE_START')
    def test_missing_drain(self):self.check(fixture()[:-1],'FAIL','NO_ORDERED_WORKER_DRAIN')
    def test_enable_before_drain(self):self.check(fixture()+[e('hybrid_active_set',7,reason='enable',enabled_pid=12,active_pids=[12])],'FAIL','ENABLE_BEFORE_CANCELLED_CYCLE_DRAIN')
    def test_enable_live_after_drain_allowed(self):self.check(fixture()+[e('hybrid_active_set',9,reason='enable',enabled_pid=12,active_pids=[12])])
    def test_enable_dead_after_drain_rejected(self):self.check(fixture()+[e('hybrid_active_set',9,reason='enable',enabled_pid=11,active_pids=[11])],'FAIL','DEAD_OWNER_ENABLED')
    def test_published_cancelled_data(self):self.check(fixture()+[e('shm_ready_publish',7,reservation_id=1,producer='gpu')],'FAIL','CANCELLED_D2H_BECAME_READY')
    def test_backend_reads_cancelled_data(self):self.check(fixture()+[e('migration_start',7,source='shm',destination='hostmem')],'FAIL','CANCELLED_D2H_BACKEND_READ')
    def test_false_capacity_copy(self):
        x=fixture();x[-2]['copy_success']=True;self.check(x,'FAIL','EXIT_CAPACITY_TOKEN_FALSE_COPY')
    def test_new_rpc_dead_owner(self):self.check(fixture()+[e('migration_start',9,allocation_id='8<2>')],'FAIL','GPU_SUBMISSION_AFTER_DEATH')
    def test_unsubmitted_with_start_rejected(self):self.check([e('migration_start',2)]+fixture(False),'FAIL','UNSUBMITTED_CANCEL_HAS_START')
    def test_orphan_token(self):self.check([e('gpu_space_token',7,reason='ProcessExited')],'FAIL','ORPHAN_EXIT_SPACE_TOKEN')
    def test_empty_is_no_coverage(self):self.check([],'NOT_APPLICABLE_NO_TERMINAL_CANCELLATION')
    def test_generation_and_cycle_exact(self):
        x=fixture(False);x[1]['migration_cycle_id']=2;self.check(x,'FAIL','NO_UNIQUE_CANCEL_ENDPOINT')
    def test_postdeath_sidecar_contradiction(self):
        r=audit(fixture(),{11:[e('cublas_enter',9)]});self.assertEqual(r['status'],'FAIL')
    def test_sidecar_between_death_and_cancel(self):
        r=audit(fixture(),{11:[e('quiesce_cuda_stage',4)]});self.assertEqual(r['status'],'FAIL')
    def test_enable_between_death_and_cancel(self):
        self.check(fixture()+[e('hybrid_active_set',4,reason='enable',enabled_pid=11,active_pids=[11])],'FAIL','DEAD_OWNER_ENABLED')
    def test_other_owner_enable_between_death_and_cancel(self):
        self.check(fixture()+[e('hybrid_active_set',4,reason='enable',enabled_pid=12,active_pids=[12])],'FAIL','ENABLE_BEFORE_CANCELLED_CYCLE_DRAIN')
    def test_rpc_between_death_and_cancel(self):
        self.check(fixture()+[e('migration_start',4,allocation_id='9<1>')],'FAIL','GPU_SUBMISSION_AFTER_DEATH')
    def test_unsubmitted_ready_between_death_and_cancel(self):
        self.check(fixture(False)+[e('shm_ready_publish',4)],'FAIL','CANCELLED_D2H_BECAME_READY')
    def test_missing_quiescent_rejected(self):
        x=fixture();del x[1]['quiescent'];self.check(x,'FAIL','INVALID_TYPED_FAILURE_PROOF')
    def test_missing_reason_rejected(self):
        x=fixture();del x[1]['reason'];self.check(x,'FAIL','INVALID_TYPED_FAILURE_PROOF')
    def test_extra_credit_before_cancel_rejected(self):
        self.check(fixture()+[e('gpu_space_token',1,reason='Copied',released_bytes=64,copy_success=True)],'FAIL','NO_UNIQUE_EXIT_SPACE_TOKEN')

class ProtocolAdapter(unittest.TestCase):
    def args(self):
        from test_real_app_protocol_adapter import fixture as protocol_fixture
        args=protocol_fixture();x=fixture(False)
        for q in x:
            q['pid']=101;q['monotonic_ns']+=100
            if 'os_death_observed_ns' in q:q['os_death_observed_ns']+=100
        args['daemon_events']+=x;return args
    def test_exact_no_rpc_exception_preserves_strict(self):
        args=self.args();before=copy.deepcopy(args)
        r=validate_protocol_with_terminal_cancellation(exit_codes_by_pid={101:0},**args)
        self.assertEqual(r['status'],'PASS',r);self.assertEqual(r['strict_report']['status'],'FAIL')
        self.assertEqual(r['migration_completion']['gpu_migration_bytes_by_pid']['101'],{'gpu->shm':96,'shm->gpu':96})
        self.assertEqual(args,before)
    def test_missing_death_does_not_waive_strict(self):
        args=self.args();args['daemon_events'][-4]['os_confirmed_dead']=False
        self.assertEqual(validate_protocol_with_terminal_cancellation(**args)['status'],'FAIL')
    def test_nonzero_exit_not_accepted(self):
        self.assertEqual(validate_protocol_with_terminal_cancellation(exit_codes_by_pid={101:1},**self.args())['status'],'FAIL')
    def test_completion_marker_not_original_rejected(self):
        args=self.args();args['task_records_by_pid'][101].pop()
        self.assertEqual(validate_protocol_with_terminal_cancellation(**args)['status'],'FAIL')
    def test_live_failure_cannot_be_waived(self):
        args=self.args();args['daemon_events']+=[e('migration_response_failure',109,pid=101)]
        self.assertEqual(validate_protocol_with_terminal_cancellation(**args)['status'],'FAIL')
    def test_raw_original_logs_supported(self):
        import json
        args=self.args();args['task_records_by_pid'][101]='\n'.join(map(json.dumps,args['task_records_by_pid'][101]))
        self.assertEqual(validate_protocol_with_terminal_cancellation(**args)['status'],'PASS')

if __name__=='__main__':unittest.main()
