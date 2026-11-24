"""Small synthetic safety-check tests; these are not experimental results."""
import json
from pathlib import Path
import tempfile
import unittest

from device_overlap import analyze,sweep
from validate_hybrid import validate


class EvidenceSafetyTests(unittest.TestCase):
    def fixture(self,folder):
        def put(name,value):
            (folder/name).write_text(json.dumps(value))
        put('metadata.json',dict(task_ids=[1],backend='nixie',global_residency_budget_bytes=96*1024**2,
            hybrid_max_active=2,hybrid_design=dict(iterations_each=3),
            task_specs={'1':dict(wss_mib=96)}))
        put('results.json',dict(exit_codes=[0],go_monotonic_ns=2))
        records=[
            dict(event_type='quiesce_begin',source='sidecar',pid=101,sequence=1,
                 monotonic_ns=4,in_flight=1,sync_success=False),
            dict(event_type='quiesce_end',source='sidecar',pid=101,sequence=1,
                 monotonic_ns=5,in_flight=0,sync_success=True),
            dict(event_type='integrity',phase='final',success=True,checked_elements=96*1024**2//4,
                 checksum=123,expected_checksum=123),
            dict(event_type='complete',success=True,pid=101,monotonic_ns=100,iterations=3)]
        (folder/'task1.log').write_text('\n'.join(map(json.dumps,records)))
        put('processes-after.log',[])
        return [dict(event_type='hybrid_stop_start',epoch=1,active_pids=[],target_pids=[101],monotonic_ns=3),
            dict(event_type='hybrid_active_set',epoch=2,active_pids=[],reason='all_live_stopped',
                 budget_bytes=96*1024**2,max_active=2,monotonic_ns=6,target_pids=[101],
                 acknowledged_pids=[101],os_confirmed_dead_pids=[],all_quiesced=True),
            dict(event_type='hybrid_evict_quiesced',epoch=2,active_pids=[],target_pids=[101],
                 all_quiesced=True,monotonic_ns=7),
            dict(event_type='migration_start',source='gpu',destination='shm',pid=101,monotonic_ns=8),
            dict(event_type='hybrid_admission',epoch=2,active_pids=[],candidate_pids=[101],pid=101,
                 managed_resident_bytes=96*1024**2,pending_bytes=0,budget_bytes=96*1024**2,
                 inventory_complete=True,monotonic_ns=9),
            dict(event_type='hybrid_active_set',epoch=3,active_pids=[101],reason='enable',enabled_pid=101,
                 budget_bytes=96*1024**2,max_active=2,monotonic_ns=10)],records

    def check(self,change=None,sidecar_change=None):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);events,records=self.fixture(folder)
            if change:change(events)
            if sidecar_change:sidecar_change(records)
            (folder/'task1.log').write_text('\n'.join(map(json.dumps,records)))
            (folder/'daemon.trace.log').write_text('\n'.join('NIXIE_EVENT '+json.dumps(e) for e in events))
            return validate(folder)

    def test_quiescent_copy_and_coherent_admission_pass(self):
        self.assertEqual(self.check()['status'],'PASS')

    def test_migration_while_enabled_is_rejected(self):
        result=self.check(lambda events:events[1].update(active_pids=[101]))
        self.assertEqual(result['status'],'FAIL')
        self.assertTrue(any('enabled group' in e for e in result['errors']))

    def test_pending_allocation_counts_toward_budget(self):
        self.assertEqual(self.check(lambda events:events[-2].update(pending_bytes=1))['status'],'FAIL')

    def test_incomplete_inventory_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[-2].update(inventory_complete=False))['status'],'FAIL')

    def test_empty_daemon_active_set_without_sidecar_ack_is_rejected(self):
        r=self.check(sidecar_change=lambda records:records.pop(1))
        self.assertEqual(r['status'],'FAIL')
        self.assertTrue(any('fresh matching sidecar' in e for e in r['errors']))

    def test_mismatched_sidecar_sequence_is_rejected(self):
        self.assertEqual(self.check(sidecar_change=lambda records:records[1].update(sequence=2))['status'],'FAIL')

    def test_failed_cuda_synchronization_is_rejected(self):
        self.assertEqual(self.check(sidecar_change=lambda records:records[1].update(sync_success=False))['status'],'FAIL')

    def test_nonzero_inflight_ack_is_rejected(self):
        self.assertEqual(self.check(sidecar_change=lambda records:records[1].update(in_flight=1))['status'],'FAIL')

    def test_missing_stop_target_ack_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[1].update(acknowledged_pids=[]))['status'],'FAIL')

    def test_migration_pid_outside_acknowledged_group_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[3].update(pid=999))['status'],'FAIL')

    def test_stale_enable_admission_generation_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[-1].update(epoch=4))['status'],'FAIL')

    def test_unrelated_member_change_on_enable_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[-1].update(active_pids=[101,102]))['status'],'FAIL')

    def test_os_dead_ack_before_workload_complete_is_rejected(self):
        self.assertEqual(self.check(lambda events:events[1].update(os_confirmed_dead_pids=[101]))['status'],'FAIL')

    def test_old_sidecar_sequence_cannot_prove_later_stop(self):
        def change(events):
            events.extend([
                dict(event_type='hybrid_stop_start',epoch=4,active_pids=[101],target_pids=[101],monotonic_ns=11),
                dict(event_type='hybrid_active_set',epoch=5,active_pids=[],reason='all_live_stopped',
                     budget_bytes=96*1024**2,max_active=2,monotonic_ns=12,target_pids=[101],
                     acknowledged_pids=[101],os_confirmed_dead_pids=[],all_quiesced=True)])
        self.assertEqual(self.check(change)['status'],'FAIL')

    def test_stop_without_final_ack_is_rejected(self):
        self.assertEqual(self.check(lambda events:events.append(
            dict(event_type='hybrid_stop_start',epoch=4,active_pids=[101],target_pids=[101],monotonic_ns=11)))['status'],'FAIL')

    def test_nominal_profiler_clock_without_error_bound_is_unmeasured(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);self.fixture(folder)
            (folder/'task1.log').write_text('\n'.join(map(json.dumps,[
                dict(event_type='profiler_start',pid=101,wall_time_ns=1_000_000_000),
                dict(event_type='profiler_export',pid=101,wall_time_ns=1_001_000_000)])))
            (folder/'task1.trace.json').write_text(json.dumps(dict(baseTimeNanoseconds=1_000_000_000,
                traceEvents=[dict(ph='X',cat='kernel',ts=100,dur=20,name='synthetic-only',args=dict(device=0))])))
            report=analyze(folder)
            self.assertTrue(report['nominal_time_alignment_valid'])
            self.assertEqual(report['status'],'UNMEASURED')
            self.assertIsNone(report['device_overlap_observed'])

    def test_distinct_pid_overlap_and_touching_intervals(self):
        intervals,busy,peak=sweep({(0,101):[(1,5),(5,9)],(0,102):[(4,6),(9,10)]})
        self.assertEqual(sum(i['duration_ns'] for i in intervals),2)
        self.assertEqual(busy,9)
        self.assertEqual(peak,2)

    def test_same_pid_multiple_streams_are_not_cross_pid_overlap(self):
        intervals,busy,peak=sweep({(0,101):[(1,7),(3,9)]})
        self.assertEqual(intervals,[])
        self.assertEqual((busy,peak),(8,1))


if __name__=='__main__':
    unittest.main()
