import json
from pathlib import Path
import tempfile
import unittest

from analyze_switch_critical_path import analyze_records, pair_trace, partition, read_rows, union_ns


def trace(kind, ns, **fields):
    return dict(event_type=kind, monotonic_ns=ns, **fields)


def task(kind, ns, **fields):
    return dict(event=kind, monotonic_ns=ns, pid=1, job='train0', kind='train', **fields)


def fixture():
    return [
        task('initialize',1),task('optimizer_step',10,step=1,samples=8,loss=1.0),
        trace('schedule_switch_start',19,pid=1,source='scheduler'),
        trace('hybrid_stop_start',20,epoch=1,target_pids=[1]),
        trace('quiesce_begin',21,pid=1,sequence=1,source='sidecar',in_flight=1),
        trace('quiesce_leases_drained',23,pid=1,sequence=1,source='sidecar',active_leases=0,epoch=None),
        trace('quiesce_cuda_stage',24,pid=1,sequence=1,source='sidecar',stage='context_select',cuda_result=0),
        trace('quiesce_cuda_stage',29,pid=1,sequence=1,source='sidecar',stage='context_synchronize',cuda_result=0),
        trace('quiesce_end',30,pid=1,sequence=1,source='sidecar',sync_success=True),
        trace('hybrid_active_set',31,reason='all_live_stopped',epoch=2,target_pids=[1]),
        trace('migration_start',32,pid=1,device=0,allocation_id='a',source='gpu',destination='shm'),
        trace('migration_start',37,pid=1,device=0,allocation_id='b',source='shm',destination='hostmem'),
        trace('migration_end',42,pid=1,device=0,allocation_id='a',source='gpu',destination='shm',duration_ns=10,success=True,bytes=100),
        trace('migration_end',47,pid=1,device=0,allocation_id='b',source='shm',destination='storage',duration_ns=10,success=True,bytes=100),
        trace('hybrid_active_set',50,reason='enable',enabled_pid=1),
        trace('schedule_switch_end',51,pid=1,source='scheduler'),
        task('optimizer_step',60,step=2,samples=16,loss=.8),task('complete',70,success=True),
    ]


class CriticalPathTests(unittest.TestCase):
    def test_unsubmitted_dead_owner_cancellation_has_no_copy_envelope_or_bytes(self):
        fields=dict(pid=2,device=0,allocation_id='dead',source='gpu',destination='shm',migration_cycle_id=7,planned_bytes=4096)
        rows=fixture()+[
            trace('migration_process_exit_cancelled',40,**fields,rpc_submitted=False,os_confirmed_dead=True,copy_success=False),
            trace('migration_cancelled',41,**fields,duration_ns=None,success=False,bytes=0),
            trace('gpu_space_token',42,pid=2,device=0,allocation_id='dead',migration_cycle_id=7,reason='ProcessExited',released_bytes=4096,copy_success=False),
            trace('migration_workers_drained',49,migration_cycle_id=7,active_workers=0),
        ]
        result=analyze_records(rows,{},dict(status='PASS'))
        self.assertEqual(result['errors'],[])
        self.assertEqual(result['summary']['unsubmitted_transfer_cancellations'],1)
        self.assertEqual(result['summary']['copy_attempts'],2)
        self.assertEqual(result['summary']['copied_bytes'],200)
        self.assertEqual(result['summary']['process_exit_capacity_token_bytes'],4096)
        event=next(i for i in result['intervals'] if i['stage']=='unsubmitted_transfer_cancellation')
        self.assertIsNone(event['start']);self.assertEqual(event['start_ns'],event['end_ns'])
        self.assertEqual(result['cycles'][0]['copy_union_ns'],15)

    def test_cycle_identity_does_not_pair_terminal_with_another_cycle(self):
        fields=dict(pid=1,device=0,allocation_id='same',source='gpu',destination='shm')
        rows=[trace('migration_start',10,**fields,migration_cycle_id=1),
              trace('migration_end',20,**fields,migration_cycle_id=2,duration_ns=10,success=True,bytes=8)]
        intervals,_,errors=pair_trace(rows,30)
        self.assertTrue(errors)
        self.assertEqual(intervals[0]['status'],'right_censored_no_terminal')

    def test_runtime_failure_is_observed_even_without_copy_terminal(self):
        rows=[r for r in fixture() if r.get('event_type') not in {'migration_end','schedule_switch_end'}
              and not(r.get('event_type')=='hybrid_active_set' and r.get('reason')=='enable')]
        rows.append(trace('hybrid_failure',65,pid=1,error='injected fail closed'))
        result=analyze_records(rows,{},dict(status='FAIL'))
        self.assertEqual(result['cycles'][0]['status'],'observed_runtime_failure')
        self.assertEqual(result['summary']['incomplete_copy_attempts'],2)
        self.assertEqual(result['source_status'],'FAIL')

    def test_overlap_uses_union_and_exclusive_partition_not_stage_sum(self):
        result=analyze_records(fixture(),{},dict(status='PASS'))
        self.assertEqual(result['errors'],[])
        cycle=result['cycles'][0]
        self.assertEqual(cycle['copy_union_ns'],15)
        self.assertEqual(cycle['stop_to_enable_ns'],30)
        self.assertEqual(cycle['stop_to_progress_ns'],40)
        self.assertEqual(sum(cycle['stage_partition_ns'].values()),30)
        self.assertTrue(any('copy_gpu_to_shm + copy_shm_to_storage'==key for key in cycle['stage_partition_ns']))
        self.assertEqual(cycle['quiescence'][0]['lease_drain_ns'],2)
        self.assertEqual(cycle['quiescence'][0]['context_sync_bracket_ns'],5)
        self.assertEqual(result['intervals'][1]['planned_destination'],'hostmem')

    def test_legacy_trace_does_not_invent_exact_drain_time(self):
        rows=[r for r in fixture() if r.get('event_type')!='quiesce_leases_drained']
        rows.append(trace('quiesce_cuda_stage',23,pid=1,sequence=1,source='sidecar',stage='device_enumeration',cuda_result=0))
        result=analyze_records(rows,{},dict(status='PASS'))
        attempt=result['quiescence'][0]
        self.assertIsNone(attempt['lease_drain_ns'])
        self.assertEqual(attempt['legacy_drain_plus_enumeration_ns'],2)
        self.assertEqual(result['summary']['legacy_unmeasured_lease_drain_attempts'],1)

    def test_migration_task_end_is_not_inferred_as_success(self):
        rows=fixture()+[trace('migration_task_start',31,pid=1,source='scheduler'),
                        trace('migration_task_end',49,pid=1,source='scheduler',duration_ns=18)]
        result=analyze_records(rows,{},dict(status='FAIL'))
        intervals=[r for r in result['intervals'] if r['stage']=='migration_task_envelope']
        self.assertEqual(intervals[0]['status'],'terminal_observed_outcome_unencoded')
        self.assertEqual(result['cycles'][0]['migration_task_envelope_union_ns'],18)
        self.assertEqual(sum(result['cycles'][0]['stage_partition_ns'].values()),30)

    def test_missing_copy_terminal_and_no_enable_are_preserved_as_censored(self):
        rows=[r for r in fixture() if r.get('event_type') not in {'migration_end','schedule_switch_end'}
              and not (r.get('event_type')=='hybrid_active_set' and r.get('reason')=='enable')
              and r.get('event') not in {'complete'} and r.get('step')!=2]
        rows.append(task('failure',75,error='controller RAM floor'))
        result=analyze_records(rows,{},dict(status='FAIL'))
        self.assertEqual(result['source_status'],'FAIL')
        self.assertEqual(result['summary']['incomplete_copy_attempts'],2)
        cycle=result['cycles'][0]
        self.assertTrue(cycle['primary_eligible'])
        self.assertEqual(cycle['status'],'stop_without_enable_right_censored')
        self.assertIsNone(cycle['stop_to_progress_ns'])
        self.assertEqual(cycle['copy_union_ns'],43)

    def test_multiple_stops_before_one_step_are_not_summed(self):
        rows=fixture()+[trace('schedule_switch_start',52,pid=1,source='scheduler'),
            trace('hybrid_stop_start',53,epoch=3,target_pids=[1]),
            trace('hybrid_active_set',54,reason='all_live_stopped',epoch=4,target_pids=[1]),
            trace('hybrid_active_set',58,reason='enable',enabled_pid=1)]
        report=analyze_records(rows,{},dict(status='PASS'))
        self.assertEqual(report['cycles'][0]['intervening_stops_before_progress'],1)
        self.assertEqual(report['summary']['primary_stop_to_progress_observed_union_ns'],40)
        self.assertEqual(sum(c['stop_to_progress_ns'] for c in report['cycles']),47)

    def test_initialization_hold_and_post_training_are_explicit_exclusions(self):
        for extra,expected in [([task('first_step_ready',11)],'first_step_held_without_release'),
                               ([task('first_step_ready',11),task('first_step_released',55)],'initialization_or_first_step_or_hold')]:
            report=analyze_records(fixture()+extra,{},dict(status='FAIL'))
            self.assertEqual(report['cycles'][0]['phase'],expected)
            self.assertEqual(report['summary']['primary_steady_training_cycles'],0)
        rows=fixture()+[trace('schedule_switch_start',64,pid=1,source='scheduler'),
                       trace('hybrid_stop_start',65,epoch=3,target_pids=[1])]
        self.assertEqual(analyze_records(rows,{},dict(status='PASS'))['cycles'][1]['phase'],'post_training_evaluation_or_exit')

    def test_invalid_duplicate_or_nonzero_drain_is_not_silently_accepted(self):
        rows=fixture()+[fixture()[4]]
        self.assertEqual(analyze_records(rows,{},dict(status='PASS'))['analysis_status'],'INVALID_INPUT')
        rows=fixture();rows[5]['active_leases']=1
        self.assertEqual(analyze_records(rows,{},dict(status='PASS'))['analysis_status'],'INVALID_INPUT')

    def test_failed_cuda_attempt_retains_raw_code_and_false_sync(self):
        rows=[r for r in fixture() if r.get('event_type')!='quiesce_cuda_stage']
        rows.append(trace('quiesce_cuda_stage',24,pid=1,sequence=1,source='sidecar',stage='device_enumeration',cuda_result=4,cuda_result_name='CUDA_ERROR_DEINITIALIZED'))
        for row in rows:
            if row.get('event_type')=='quiesce_end':row['sync_success']=False
        report=analyze_records(rows,{},dict(status='FAIL'))
        self.assertEqual(report['cycles'][0]['status'],'observed_failure')
        self.assertFalse(report['quiescence'][0]['sync_success'])
        self.assertEqual(report['quiescence'][0]['raw_cuda_errors'][0]['cuda_result'],4)

    def test_request_exposure_reports_unfinished_denominator_and_unions(self):
        rows=fixture()+[dict(event='request_done',monotonic_ns=65,pid=2,kind='llm',request_id=1,
                           arrival_ns=15,service_start_ns=16,done_ns=65,ttft_ms=1,tpot_ms=2)]
        arrivals=[dict(request_id=1,arrival_ns=15),dict(request_id=2,arrival_ns=55)]
        result=analyze_records(rows,dict(requests=2),dict(status='FAIL'),arrivals=arrivals)
        self.assertEqual(result['summary']['completed_requests'],1)
        self.assertEqual(result['summary']['censored_requests'],1)
        request=result['requests'][0]
        self.assertEqual(request['e2e_ns'],50)
        self.assertEqual(request['stop_control_exposure_union_ns'],30)
        self.assertEqual(request['copy_exposure_union_ns'],15)
        self.assertIsNone(result['requests'][1]['e2e_ns'])

    def test_reader_records_line_origins_and_rejects_malformed_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'daemon.trace.log'
            path.write_text('prefix NIXIE_EVENT '+json.dumps(trace('hybrid_stop_start',5))+'\nNIXIE_EVENT {bad}\n')
            rows,receipt,errors=read_rows(path)
            self.assertEqual(rows[0]['_line'],1)
            self.assertEqual(len(receipt['sha256']),64)
            self.assertEqual(len(errors),1)


if __name__=='__main__':unittest.main()
