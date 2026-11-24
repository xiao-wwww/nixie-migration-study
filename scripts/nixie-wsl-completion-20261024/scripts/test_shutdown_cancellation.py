import json
import tempfile
import unittest
from pathlib import Path
from validate_shutdown_cancellation import validate_shutdown_cancellations


def fixture():
    sidecar = [
        dict(event_type='quiesce_begin', source='sidecar', pid=1, sequence=1, monotonic_ns=100, in_flight=0, sync_success=False),
        dict(event_type='quiesce_end', source='sidecar', pid=1, sequence=1, monotonic_ns=110, in_flight=0, sync_success=True),
        dict(event_type='quiesce_begin', source='sidecar', pid=1, sequence=2, monotonic_ns=200, in_flight=0, sync_success=False),
        dict(event_type='quiesce_cuda_stage', source='sidecar', pid=1, tid=2, sequence=2, monotonic_ns=205,
             stage='device_enumeration', cuda_result=4, cuda_result_name='CUDA_ERROR_DEINITIALIZED', context='0x0'),
        dict(event_type='quiesce_end', source='sidecar', pid=1, sequence=2, monotonic_ns=210, in_flight=0, sync_success=False),
    ]
    error = 'Disable device enumeration failed: CUDA_ERROR_DEINITIALIZED (code 4)'
    daemon = [
        dict(event_type='hybrid_stop_start', monotonic_ns=190, epoch=3, target_pids=[1], active_pids=[1]),
        dict(event_type='hybrid_schedule_wait_for_exit', monotonic_ns=220, pid=1, original_error=error,
             synchronized=False, migration_authorized=False, os_confirmed_dead=False, wait_started_ns=None),
        dict(event_type='hybrid_schedule_cancelled_os_dead', monotonic_ns=230, pid=1, original_error=error,
             synchronized=False, migration_authorized=False, os_confirmed_dead=True, wait_started_ns=220),
        dict(event_type='hybrid_active_set', reason='all_live_stopped', monotonic_ns=240, epoch=4,
             target_pids=[1], acknowledged_pids=[1], os_confirmed_dead_pids=[1], quiesced_pids=[], active_pids=[]),
    ]
    return sidecar, daemon


class ShutdownCancellationTests(unittest.TestCase):
    def check(self, mutate=None, codes=None):
        sidecar, daemon = fixture()
        if mutate:
            mutate(sidecar, daemon)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name, events in [('task.log', sidecar), ('daemon.trace.log', daemon)]:
                (folder / name).write_text(''.join(json.dumps(e) + '\n' for e in events))
            return validate_shutdown_cancellations(folder, allow_empty=True,
                exit_codes_by_pid={1: 0} if codes is None else codes)

    def test_no_application_complete_marker_needed_for_os_death_proof(self):
        result = self.check()
        self.assertEqual(result['status'], 'PASS', result['errors'])
        self.assertEqual(result['strict_report']['status'], 'FAIL')
        self.assertEqual(result['terminal_cancellation_count'], 1)
        self.assertFalse(result['complete_marker_used'])

    def test_live_process_timeout_is_not_cancellation(self):
        self.assertEqual(self.check(lambda s,d: d.__setitem__(2, dict(d[2], event_type='hybrid_schedule_exit_timeout', os_confirmed_dead=False)))['status'], 'FAIL')

    def test_other_cuda_error_cannot_be_excused(self):
        self.assertEqual(self.check(lambda s,d: s[3].update(cuda_result=700, cuda_result_name='CUDA_ERROR_ILLEGAL_ADDRESS'))['status'], 'FAIL')

    def test_missing_error_code_cannot_be_excused(self):
        self.assertEqual(self.check(lambda s,d: s.pop(3))['status'], 'FAIL')

    def test_nonzero_lease_cannot_be_excused(self):
        self.assertEqual(self.check(lambda s,d: s[2].update(in_flight=1))['status'], 'FAIL')

    def test_nonzero_exit_cannot_be_excused(self):
        self.assertEqual(self.check(codes={1: 1})['status'], 'FAIL')

    def test_missing_os_death_cannot_be_excused(self):
        self.assertEqual(self.check(lambda s,d: d[2].update(os_confirmed_dead=False))['status'], 'FAIL')

    def test_cancellation_before_wait_cannot_be_excused(self):
        self.assertEqual(self.check(lambda s,d: d[2].update(monotonic_ns=215))['status'], 'FAIL')

    def test_dead_pid_cannot_remain_in_dma_authority(self):
        self.assertEqual(self.check(lambda s,d: d[3].update(quiesced_pids=[1]))['status'], 'FAIL')

    def test_dead_pid_cannot_be_enabled_again(self):
        self.assertEqual(self.check(lambda s,d: d.append(dict(event_type='hybrid_active_set', reason='enable', enabled_pid=1, active_pids=[1], monotonic_ns=250)))['status'], 'FAIL')

    def test_dead_pid_cannot_be_migrated_again(self):
        self.assertEqual(self.check(lambda s,d: d.append(dict(event_type='migration_start', pid=1, monotonic_ns=250)))['status'], 'FAIL')

    def test_successful_ack_claim_on_cancellation_is_rejected(self):
        self.assertEqual(self.check(lambda s,d: d[2].update(synchronized=True))['status'], 'FAIL')

    def test_wrong_stop_inventory_is_rejected(self):
        self.assertEqual(self.check(lambda s,d: d[3].update(target_pids=[1,2]))['status'], 'FAIL')

    def test_unrelated_strict_error_is_not_removed(self):
        self.assertEqual(self.check(lambda s,d: s[1].update(in_flight=1))['status'], 'FAIL')

    def test_default_requires_a_real_successful_quiescence_pair(self):
        self.assertEqual(self.check(lambda s,d: s.__delitem__(slice(0,2)))['status'], 'FAIL')

    def test_repeated_failed_attempt_is_rejected(self):
        self.assertEqual(self.check(lambda s,d: s.extend([dict(s[2], sequence=3, monotonic_ns=211), dict(s[4], sequence=3, monotonic_ns=212)]))['status'], 'FAIL')

    def test_default_uses_one_authoritative_daemon_stream(self):
        sidecar, daemon = fixture()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name, events in [('task.log', sidecar), ('daemon.trace.log', daemon), ('daemon.stdout.log', daemon)]:
                (folder / name).write_text(''.join(json.dumps(e) + '\n' for e in events))
            result = validate_shutdown_cancellations(folder, allow_empty=True, exit_codes_by_pid={1: 0})
            self.assertEqual(result['status'], 'PASS', result['errors'])
            self.assertFalse(any(item['path'].endswith('daemon.stdout.log') for item in result['input_files']))
            duplicate = validate_shutdown_cancellations(folder, allow_empty=True, exit_codes_by_pid={1: 0},
                log_names=['task.log', 'daemon.trace.log', 'daemon.stdout.log'])
            self.assertEqual(duplicate['status'], 'FAIL')
            self.assertTrue(any('Duplicate daemon event streams selected' in error for error in duplicate['errors']))


if __name__ == '__main__':
    unittest.main()
