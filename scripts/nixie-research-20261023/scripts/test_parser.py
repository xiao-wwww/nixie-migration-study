#!/usr/bin/env python3
"""Small evidence-fidelity checks, including the preserved concurrent run."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile

module_path = Path(__file__).with_name('parser.py')
spec = importlib.util.spec_from_file_location('nixie_parser', module_path)
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)

with tempfile.TemporaryDirectory(prefix='nixie-parser-check-') as temporary:
    root = Path(temporary)
    (root / 'metadata.json').write_text(json.dumps({'run_id': 'synthetic'}))
    structured = {'event_type': 'migration_end', 'timestamp_ns': 1780000000123456789,
                  'monotonic_ns': 10123456789, 'pid': 42, 'device': 0, 'bytes': 33554432,
                  'allocation_id': '1<2>', 'source': 'gpu', 'destination': 'shm',
                  'duration_ns': 3500123, 'success': True, 'error': None}
    lines = [
        '2026-10-22T17:25:41.263747Z DEBUG migration: Created migration task: {"shm -> gpu":{"42":"0.00 B(0)"}} for 669 us',
        '2026-10-22T17:25:41.263748Z DEBUG migration: Created organize task: {} with 4 us',
        '2026-10-22T17:25:41.263749Z DEBUG migration: Created migration task: {"gpu -> shm":{"42":"32.00 MiB(1)"}} for 12 us',
        '2026-10-22T17:25:42.263749Z DEBUG migration: Data migration completed in 0.003s, largest transfer size = 32.00 MiB, speed = 11.185 GB/s',
        '2026-10-22T17:25:42.263750Z DEBUG migration: NIXIE_EVENT ' + json.dumps(structured),
        '2026-10-22T17:25:42.263751Z DEBUG migration: NIXIE_EVENT ' + json.dumps({**structured, 'success': False, 'bytes': None, 'error': 'AlreadyFreed'}),
    ]
    for source, destination in [('shm', 'gpu'), ('hostmem', 'shm'), ('shm', 'hostmem')]:
        lines.append('2026-10-22T17:25:42.263752Z DEBUG migration: NIXIE_EVENT ' + json.dumps({**structured, 'source': source, 'destination': destination}))
    # Actual fallback destination can differ from the start request. End events
    # carry their own exact elapsed interval; pairing by destination is invalid.
    lines.append('2026-10-22T17:25:42.263753Z DEBUG migration: NIXIE_EVENT ' + json.dumps({**structured, 'event_type': 'migration_start', 'bytes': None, 'source': 'shm', 'destination': 'hostmem', 'success': None, 'duration_ns': None}))
    lines.append('2026-10-22T17:25:42.263754Z DEBUG migration: NIXIE_EVENT ' + json.dumps({**structured, 'source': 'shm', 'destination': 'storage'}))
    (root / 'daemon.trace.log').write_text('\n'.join(lines))
    (root / 'daemon.stdout.log').write_text('01:25:42.263 INFO daemon: Client[pid=42, comm="python"] connected\n')
    (root / 'task1.log').write_text(json.dumps({'event': 'FINAL_PASS', 'time': '2026-10-22T17:25:42.123456+00:00', 'pid': 42}) + '\n' + json.dumps({'event_type': 'complete', 'wall_time_ns': 1780000000123456789, 'monotonic_ns': 1000, 'pid': 42, 'success': True}) + '\n')
    (root / 'samples.jsonl').write_text(json.dumps({'timestamp_ns': 1780000000123456789, 'monotonic_ns': 1000, 'status': 'Device 0: 2.00 GiB/7.96 GiB (25%, 2 procs)\nSHM: 32 MiB/512 MiB (6%, 1 procs)'}) + '\n')
    summary = parser.Parser(root).run()
    events = [json.loads(line) for line in (root / 'events.jsonl').read_text().splitlines()]
    assert all(set(row) == set(parser.KEYS) for row in events)
    assert len([row for row in events if row['event_type'] == 'migration_plan_empty']) == 2
    build = next(row for row in events if row['event_type'] == 'migration_plan')
    assert build['duration_ns'] is None and build['bytes'] is None and build['success'] is None
    assert build['evidence']['plan_build_duration_ns'] == 12000
    report = next(row for row in events if row['event_type'] == 'migration_completion_reported')
    assert report['bytes'] is None and report['duration_ns'] == 3000000 and report['success'] is None
    assert report['monotonic_ns'] is None
    assert summary['exact_total_migration_bytes'] == 5 * 33554432
    assert summary['structured_copy_report_counts_by_direction']['gpu->shm']['failed_copy_reports'] == 1
    for direction in ('gpu->shm', 'shm->gpu', 'hostmem->shm', 'shm->hostmem', 'shm->storage'):
        assert summary['structured_copy_report_counts_by_direction'][direction]['successful_copy_reports'] == 1
    end_events = [row for row in events if row['event_type'] == 'migration_end' and row['success'] is True]
    assert all(row['allocation_id'] == '1<2>' and row['bytes'] == 33554432 and row['duration_ns'] == 3500123 for row in end_events)
    assert all(row['timestamp_ns'] == structured['timestamp_ns'] and row['monotonic_ns'] == structured['monotonic_ns'] for row in end_events)
    client = next(row for row in events if row['event_type'] == 'process_connected')
    assert client['timestamp_ns'] is None
    final = next(row for row in events if row['event_type'] == 'workload_final_pass')
    assert final['timestamp_ns'] == parser.iso_ns('2026-10-22T17:25:42.123456+00:00')
    assert final['monotonic_ns'] is None and final['success'] is True
    complete = next(row for row in events if row['event_type'] == 'workload_complete')
    assert complete['success'] is True and complete['timestamp_ns'] == 1780000000123456789 and complete['monotonic_ns'] == 1000
    assert sorted(row['evidence']['process_count'] for row in events if row['event_type'] == 'status_sample') == [1, 2]
    print('PASS synthetic fidelity: exact schema, empty/positive plans, no invented clocks/bytes, per-buffer outcomes, status counts')

prior = module_path.parents[2] / 'nixie-concurrent-20261023/runs/20261023-012537'
if prior.exists():
    with tempfile.TemporaryDirectory(prefix='nixie-parser-old-check-') as temporary:
        root = Path(temporary)
        for name in ('daemon.trace.log', 'daemon.stdout.log', 'task1.log', 'task2.log'):
            shutil.copyfile(prior / name, root / name)
        summary = parser.Parser(root).run()
        assert summary['positive_migration_completion_reports'] == 0
        assert summary['exact_total_migration_bytes'] is None
        assert summary['event_counts'].get('migration_plan_empty', 0) > 0
        assert summary['event_counts'].get('workload_final_pass', 0) == 2
        print('PASS preserved concurrent run: both final passes, empty migration plans, zero positive migration completions')

baseline = module_path.parents[1] / 'runs/20261023-020029-581335-P-512-nixie-dual'
if baseline.exists():
    with tempfile.TemporaryDirectory(prefix='nixie-parser-baseline-check-') as temporary:
        root = Path(temporary)
        for name in ('metadata.json', 'daemon.trace.log', 'daemon.stdout.log', 'task1.log', 'task2.log', 'samples.jsonl'):
            if (baseline / name).exists():
                shutil.copyfile(baseline / name, root / name)
        summary = parser.Parser(root).run()
        events = [json.loads(line) for line in (root / 'events.jsonl').read_text().splitlines()]
        completed = [row for row in events if row['event_type'] == 'workload_complete']
        assert len(completed) == 2 and all(row['success'] is True for row in completed)
        assert all(row['timestamp_ns'] is not None and row['monotonic_ns'] is not None for row in completed)
        assert summary['event_counts'].get('status_sample', 0) > 0
        assert any(row['event_type'] == 'status_sample' and row['device'] == 0 and row['evidence']['process_count'] == 2 for row in events)
        assert summary['event_counts'].get('sampler_command_status', 0) > 0
        assert summary['positive_migration_completion_reports'] == 0
        print('PASS current pilot schema: workload_complete x2, nested status process_count2, nested command clocks, no positive migration')

diagnostic = module_path.parents[1] / 'runs/20261023-021129-716533-diagnostic-migration-single-r2'
if diagnostic.exists():
    with tempfile.TemporaryDirectory(prefix='nixie-parser-diagnostic-check-') as temporary:
        root = Path(temporary)
        for name in ('metadata.json', 'daemon.trace.log', 'daemon.stdout.log', 'task1.log', 'samples.jsonl', 'control-events.jsonl'):
            if (diagnostic / name).exists():
                shutil.copyfile(diagnostic / name, root / name)
        summary = parser.Parser(root).run()
        events = [json.loads(line) for line in (root / 'events.jsonl').read_text().splitlines()]
        ends = [row for row in events if row['event_type'] == 'migration_end']
        assert len(ends) == 8 and all(row['success'] is True for row in ends)
        assert all(row['bytes'] == 16777216 and row['duration_ns'] > 0 for row in ends)
        assert all(row['monotonic_ns'] is not None and row['timestamp_ns'] is not None and row['allocation_id'] is not None for row in ends)
        assert summary['exact_total_migration_bytes'] == 134217728
        assert all(summary['structured_copy_report_counts_by_direction'][direction]['reported_bytes'] == 33554432 for direction in ('gpu->shm', 'shm->hostmem', 'hostmem->shm', 'shm->gpu'))
        assert summary['event_counts'].get('workload_complete') == 1
        assert summary['event_counts'].get('control_prefetch_control_roundtrip') == 4
        assert not summary['warnings']
        print('PASS measured diagnostic schema: eight exact successful copy reports, 32MiB per direction, four controller intervals, workload_complete')
