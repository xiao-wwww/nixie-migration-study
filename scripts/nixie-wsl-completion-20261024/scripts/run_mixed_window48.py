"""Prospective fixed 48-request comparison; old 24-request cohorts stay intact."""
import argparse
import json
import random
import traceback
from pathlib import Path

import launcher as h
from backend_order_gate import run as backend_gate
from monitor_cohort import sha
from monitor_cohort_v2 import installed, identity
from run_capacity_hostfix_gates import start_bounded, restore
from run_mixed_capacity import arrival_design, case
from run_persistent_monitor_cohorts import solo_demand
from validate_mixed_capacity import validate

COMPARISON = 'MIXED_WINDOW48_V1'


def planned_order(phase):
    if phase == 'mixed-window-pilot':
        return [dict(arrival='burst', interval_ms=4000, repeat=0, policy=p,
                     width=10240, seed=20, requests=48)
                for p in ('native-llm-solo', 'hybrid')]
    policies = (('native-llm-solo', 'native-admission') if phase == 'mixed-native'
                else ('temporal', 'hybrid'))
    rows = [dict(arrival=pattern, interval_ms=interval, repeat=r, policy=p,
                 width=10240, seed=20, requests=48)
            for pattern, interval in [('uniform', 1000), ('burst', 4000)]
            for r in range(3) for p in policies]
    if phase == 'mixed-nixie':
        random.Random(2026102403).shuffle(rows)
    return rows


def active_window(folder, validation):
    """Require actual request service during both full training states' lifetimes."""
    result = json.loads((folder/'results.json').read_text())
    states = list(validation.get('training', {}).values())
    if (result.get('status') != 'PASS' or validation.get('status') != 'PASS'
            or len(states) != 2 or any(s.get('status') != 'PASS'
                or s.get('state_inventory', {}).get('status') != 'PASS' for s in states)):
        return dict(status='INCONCLUSIVE', reason='source, independent validation or both complete state inventories did not pass')
    left = max(s['state_inventory']['manifest_ns'] for s in states)
    right = min(w['monotonic_ns'] for w in result['workers'].values())
    requests = result['llm']['requests']
    overlapping = [r['request_id'] for r in requests
                   if max(left, r['service_start_ns']) < min(right, r['done_ns'])]
    return dict(status='PASS' if overlapping else 'INCONCLUSIVE',
                state_interval_ns=[left, right], overlapping_request_ids=overlapping,
                scope='CPU-observed request service and logical state lifetime intersection; not simultaneous GPU execution')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['mixed-window-pilot', 'mixed-native', 'mixed-nixie'])
    args = parser.parse_args()
    folder = h.ROOT/'direct-monitor-cohorts'/(h.stamp()+'-window48-'+args.phase)
    folder.mkdir(parents=True)
    selected = json.loads((h.ROOT/'capacity-selected-quantum.json').read_text())
    order = planned_order(args.phase)
    design = dict(cohort='PERSISTENT_NVML_V2', comparison_set=COMPARISON,
        phase=args.phase, monitor_identity=identity(), order=order,
        all_prospective_phase_orders={p: planned_order(p) for p in
            ['mixed-window-pilot', 'mixed-native', 'mixed-nixie']},
        allow_performance=args.phase != 'mixed-window-pilot',
        runner_sha256=sha(Path(__file__)), case_runner_sha256=sha(h.SCRIPTS/'run_mixed_capacity.py'),
        selected_quantum=selected, requested_widths=[10240], requests=48,
        frozen_arrivals={pattern: arrival_design(48, pattern, interval)
                         for pattern, interval in [('uniform', 1000), ('burst', 4000)]},
        repeats=3, random_seed=2026102403, training_steps=32, tokens_per_request=16,
        gpu_floor_mib=1024, ram_floor_mib=1536, query_deadline_seconds=3.0,
        managed_mib=4096, shmem_mib=2048, hostmem_mib=256, hostmem_burst_mib=0,
        llm_deadline_seconds=90, cohort_deadline_seconds=180,
        reason='24-request burst ended at 20.62s; second full training state appeared at 25.96s. New fixed 44/47s traces are prospective and do not change old results.',
        stop_rule='First source, independent, backend or active-window non-PASS stops phase; no adaptive horizon extension or within-phase retry.',
        scope='Exploratory three fresh-process repetitions; seeds reused from tuning, no held-out or stable-tail claim; never pool 24 and 48 requests.')
    h.save_json(folder/'design.json', design)
    (folder/'driver-frozen.py').write_bytes(Path(__file__).read_bytes())
    rows = []
    status = 'FAIL'
    try:
        with installed(folder) as ident:
            for item in order:
                is_nixie = item['policy'] in {'temporal', 'hybrid'}
                demand, refs = solo_demand(10240, 20, 32)
                if is_nixie:
                    limit = 1 if item['policy'] == 'temporal' else 2
                    start_bounded(4096, limit, selected[str(limit)]['quantum_ms'], '2048m')
                run, result = case(item['policy'], width=10240, steps=32, requests=48,
                    seed=20, arrival_pattern=item['arrival'], interval_ms=item['interval_ms'],
                    solo_increment=demand)
                validation = validate(run, h.ROOT/'capacity-runs', h.ROOT/'mixed-capacity-runs')
                filename = 'independent-mixed-validation.json'
                h.save_json(run/filename, validation)
                backend = backend_gate(run) if is_nixie else None
                if backend:
                    h.save_json(run/'backend-order-gate.json', backend)
                window = active_window(run, validation) if is_nixie else None
                if window:
                    h.save_json(run/'active-request-state-window.json', window)
                row = dict(**item, comparison_set=COMPARISON, path=str(run),
                    status=result['status'], validation_status=validation['status'],
                    validation_filename=filename, validation_sha256=sha(run/filename),
                    monitor_identity=ident, numerical_reference_candidates=refs,
                    makespan_s=validation.get('application_makespan_s'),
                    errors=validation.get('errors'), missing_evidence=validation.get('missing_evidence'))
                if backend:
                    row.update(backend_order_status=backend['status'], backend_order_gate_pass=backend['gate_pass'])
                if window:
                    row.update(active_window_status=window['status'], active_window_sha256=sha(run/'active-request-state-window.json'))
                rows.append(row)
                h.save_json(folder/'summary.json', rows)
                h.mirror(run); h.mirror(folder)
                print('MIXED_WINDOW48_RUN '+json.dumps(row), flush=True)
                assert result['status'] == validation['status'] == 'PASS', row
                if backend:
                    assert backend['gate_pass'], backend
                if window:
                    assert window['status'] == 'PASS', window
        status = 'PASS'
    except BaseException:
        (folder/'error.log').write_text(traceback.format_exc())
        raise
    finally:
        try:
            if args.phase != 'mixed-native':
                restore()
        except BaseException:
            status = 'FAIL'
            (folder/'cleanup-error.log').write_text(traceback.format_exc())
            raise
        finally:
            h.save_json(folder/'completion.json', dict(status=status, attempted=len(rows), planned=len(order)))
            h.mirror(folder)
    print('MIXED_WINDOW48_COMPLETE '+str(folder), flush=True)


if __name__ == '__main__':
    main()
