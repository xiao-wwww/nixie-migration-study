"""Small CPU boundary fixtures; no original evidence or GPU is touched."""
import copy
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).with_name('e5_resident_pressure_audit_v2.py')
spec = importlib.util.spec_from_file_location('resident_independent', path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def fixture():
    config = {'session_id': 's', 'roles': {r: {'pid': 10 + i, 'starttime_ticks': 100 + i,
                                             'quota_bytes': 1000} for i, r in enumerate(m.ROLES)}}
    series, lifetime, maps, events, acks, retired = {}, {}, {}, [], [], {}
    size = {'A': 100, 'B': 80, 'C': 80}
    for role in m.ROLES:
        alloc = {1000: {'bytes': size[role], 'handles': {(1, 1): size[role]}}}
        raw_alloc = [{'pointer': 1000, 'bytes': size[role],
                      'handles': [{'idx': 1, 'generation': 1, 'bytes': size[role]}]}]
        series[role] = [{'monotonic_ns': 1, 'phase': 'commit', 'allocations': alloc,
                         'pending_bytes': 0, 'committed_bytes': size[role], 'raw': {}}]
        lifetime[role] = {(1, 1): {'base': 1000, 'allocation_pointer': 1000,
                                  'bytes': size[role], 'commit_ns': 1, 'free_ns': None}}
        maps[role] = {(1, 1): {'monotonic_ns': 2, 'base': 1000, 'bytes': size[role]}}
        handles = [{'idx': 1, 'generation': 1, 'bytes': size[role]}]
        ack = dict(config['roles'][role], session_id='s', role=role, device=0,
                   managed_inventory_complete=True, credit={'pending_bytes': 0,
                       'logical_committed_bytes': size[role], 'allocations': raw_alloc},
                   on_gpu_handles=handles if role != 'B' else [],
                   off_gpu_handles=handles if role == 'B' else [])
        event = {'event_type': 'e5_sidecar', 'phase': 'ack', 'monotonic_ns': 15,
                 '_file': role + '.log', '_line': 1, 'ack': ack}
        acks.append(ack)
        events.append(event)
        retired[role] = {'terminal_allocations': raw_alloc, 'daemon_guard_completed_ns': 50}
    sealed = {'payload_bytes': 80, 'handles': [{'idx': 1, 'generation': 1, 'bytes': 80}],
              'credit': {'allocations': retired['B']['terminal_allocations']}}
    return dict(config=config, series=series, lifetime=lifetime, maps=maps,
                events=events, inventory_acks=acks, window=[10, 20],
                release_begin={'A': 30, 'C': 25}, sealed=sealed,
                retirements=retired, named_sets={'A': {(1, 1)}, 'C': {(1, 1)}})


class BoundTests(unittest.TestCase):
    def test_complete_whole_sets(self):
        out = m.eligible_intervals(**fixture())
        self.assertEqual(out['maximum_counterfactual_ABC_bytes'], 260)
        self.assertEqual(out['qualified_intervals'], 1)

    def test_same_pointer_in_distinct_processes_is_not_deduplicated(self):
        out = m.eligible_intervals(**fixture())
        self.assertEqual(out['candidate_intervals'][0]['role_bytes'], {'A': 100, 'C': 80})

    def test_future_map_keeps_rejected_prefix(self):
        data = fixture(); data['maps']['A'][(1, 1)]['monotonic_ns'] = 12
        out = m.eligible_intervals(**data)
        self.assertEqual(out['rejected_intervals'], 1)
        self.assertEqual(out['maximum_tied_intervals'], [[12, 20]])

    def test_no_map_before_any_candidate(self):
        data = fixture(); data['maps']['A'][(1, 1)]['monotonic_ns'] = 21
        out = m.eligible_intervals(**data)
        self.assertIsNone(out['maximum_counterfactual_ABC_bytes'])

    def test_free_before_release_rejected_even_after_candidate(self):
        data = fixture(); data['lifetime']['A'][(1, 1)]['free_ns'] = 29
        out = m.eligible_intervals(**data)
        self.assertIsNone(out['maximum_counterfactual_ABC_bytes'])

    def test_free_at_release_is_allowed(self):
        data = fixture(); data['lifetime']['A'][(1, 1)]['free_ns'] = 30
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 1)

    def test_retirement_does_not_resurrect_earlier_free(self):
        data = fixture(); data['lifetime']['A'][(1, 1)]['free_ns'] = 5
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_no_terminal_retirement_for_unfreed_generation(self):
        data = fixture(); data['retirements']['C']['terminal_allocations'] = []
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_ack_must_be_bound_to_actual_inventory(self):
        data = fixture(); data['inventory_acks'] = data['inventory_acks'][1:]
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_ack_must_have_exact_whole_set(self):
        data = fixture(); data['events'][0]['ack']['on_gpu_handles'] = []
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_pending_is_not_allocated_residency(self):
        data = fixture(); data['series']['C'][0]['pending_bytes'] = 1
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_B_mutation_during_held_window_hard_rejected(self):
        data = fixture(); data['series']['B'].append(dict(data['series']['B'][0], monotonic_ns=12))
        with self.assertRaises(ValueError): m.eligible_intervals(**data)

    def test_any_A_migration_hard_rejected(self):
        data = fixture(); data['events'].append({'event_type': 'migration_start', 'pid': 10, 'monotonic_ns': 3})
        with self.assertRaises(ValueError): m.eligible_intervals(**data)

    def test_named_generation_cannot_disappear_from_full_set(self):
        data = fixture(); data['named_sets']['A'].add((2, 1))
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_witness_outside_common_window_not_admitted(self):
        data = fixture(); data['events'][2]['monotonic_ns'] = 20
        self.assertEqual(m.eligible_intervals(**data)['qualified_intervals'], 0)

    def test_equal_timestamp_map_boundary_is_deterministic(self):
        data = fixture(); data['maps']['A'][(1, 1)]['monotonic_ns'] = 10
        self.assertEqual(m.eligible_intervals(**data)['maximum_tied_intervals'], [[10, 20]])

    def test_duplicate_generation_rejected(self):
        with self.assertRaises(ValueError):
            m.handles([{'idx': 1, 'generation': 1, 'bytes': 1}] * 2)

    def test_same_process_overlapping_allocations_rejected(self):
        with self.assertRaises(ValueError):
            m.allocations([{'pointer': 100, 'bytes': 10, 'handles': [{'idx': 1, 'generation': 1, 'bytes': 10}]},
                           {'pointer': 105, 'bytes': 10, 'handles': [{'idx': 2, 'generation': 1, 'bytes': 10}]}])


def credit_fixture():
    config = fixture()['config']
    rows = []
    for role in m.ROLES:
        identity = config['roles'][role]
        base = dict(_file=role + '.log', _line=1, event_type='e5_credit',
                    session_id='s', role=role, pid=identity['pid'], starttime_ticks=identity['starttime_ticks'])
        h = [{'idx': 1, 'generation': 1, 'bytes': 100}]
        allocation = [{'pointer': 1000, 'bytes': 100, 'handles': h}]
        rows.append(dict(base, monotonic_ns=1, phase='reserve', extra={
            'success': True, 'transaction_id': 1, 'bytes': 100,
            'credit': {'cap_bytes': 1000, 'pending_bytes': 100, 'logical_committed_bytes': 0, 'allocations': []}}))
        # Another thread's ACK prints first despite having a later timestamp.
        rows.append(dict(base, event_type='e5_sidecar', monotonic_ns=100, phase='ack', ack={}))
        rows.append(dict(base, monotonic_ns=3, phase='commit', extra={
            'transaction_id': 1, 'bytes': 100, 'pointer': 1000, 'handles': h,
            'credit': {'cap_bytes': 1000, 'pending_bytes': 0, 'logical_committed_bytes': 100, 'allocations': allocation}}))
        rows.append(dict(base, event_type='allocation_map', monotonic_ns=4, e5=True,
                         allocation_id='1<1>', base=1000, bytes=100))
    return rows, config


class ReplayTests(unittest.TestCase):
    def test_independent_thread_log_interleaving_allowed(self):
        rows, config = credit_fixture()
        series, lives, maps = m.replay(rows, config)
        self.assertEqual(series['A'][-1]['committed_bytes'], 100)

    def test_credit_mutation_time_regression_rejected(self):
        rows, config = credit_fixture(); rows[2]['monotonic_ns'] = 0
        with self.assertRaises(ValueError): m.replay(rows, config)

    def test_tampered_snapshot_rejected(self):
        rows, config = credit_fixture(); rows[2]['extra']['credit']['logical_committed_bytes'] = 99
        with self.assertRaises(ValueError): m.replay(rows, config)

    def test_wrong_pid_generation_rejected(self):
        rows, config = credit_fixture(); rows[2]['starttime_ticks'] += 1
        with self.assertRaises(ValueError): m.replay(rows, config)

    def test_missing_map_rejected(self):
        rows, config = credit_fixture(); del rows[3]
        with self.assertRaises(ValueError): m.replay(rows, config)

    def test_map_before_commit_rejected(self):
        rows, config = credit_fixture(); rows[3]['monotonic_ns'] = 2
        with self.assertRaises(ValueError): m.replay(rows, config)

    def test_wrong_transaction_commit_rejected(self):
        rows, config = credit_fixture(); rows[2]['extra']['transaction_id'] = 2
        with self.assertRaises(ValueError): m.replay(rows, config)


if __name__ == '__main__':
    unittest.main()
