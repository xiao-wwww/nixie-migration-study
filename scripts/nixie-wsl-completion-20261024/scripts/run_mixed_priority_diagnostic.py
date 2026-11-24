"""Two prospective equal-priority attribution probes; no performance comparison."""
import json
import traceback
from pathlib import Path
import launcher as h
from backend_order_gate import run as backend_gate
from monitor_cohort import sha
from monitor_cohort_v2 import installed, identity
from run_capacity_hostfix_gates import start_bounded, restore
from run_mixed_equal_priority import case
from run_mixed_window48 import active_window
from run_persistent_monitor_cohorts import solo_demand
from validate_mixed_capacity import validate


def main():
    phase = 'mixed-priority-diagnostic'
    folder = h.ROOT/'direct-monitor-cohorts'/(h.stamp()+'-'+phase)
    folder.mkdir(parents=True)
    order = [dict(policy=p, arrival='burst', interval_ms=4000, requests=48,
                  width=10240, seed=20, repeat=0) for p in ('hybrid', 'temporal')]
    selected = json.loads((h.ROOT/'capacity-selected-quantum.json').read_text())
    design = dict(cohort='PERSISTENT_NVML_V2', phase=phase,
        comparison_set='MIXED_EQUAL_PRIORITY_DIAGNOSTIC_V1', allow_performance=False,
        monitor_identity=identity(), order=order, requested_widths=[10240],
        runner_sha256=sha(Path(__file__)), case_runner_sha256=sha(h.SCRIPTS/'run_mixed_equal_priority.py'),
        active_window_dependency_sha256=sha(h.SCRIPTS/'run_mixed_window48.py'),
        selected_quantum=selected, requests=48, training_steps=32, tokens_per_request=16,
        priority_intent=dict(llm='interactive', train0='interactive', train1='interactive'),
        gpu_floor_mib=1024, ram_floor_mib=1536, query_deadline_seconds=3.0,
        managed_mib=4096, shmem_mib=2048, hostmem_mib=256, hostmem_burst_mib=0,
        llm_deadline_seconds=90, cohort_deadline_seconds=180,
        reason='053707 batch 20MiB memory/yield request waited 41.337s until interactive LLM exited despite available capacity. Only training priority changes; no scheduler code or arrival change.',
        stop_rule='First non-PASS source/independent/backend/active-window stops; each policy at most once, no retries or horizon extension.',
        scope='Configuration attribution probe only. Not a new runtime mechanism, held-out trial, formal performance comparison, or replacement for blocked 48-request phases.')
    h.save_json(folder/'design.json', design)
    for name in [Path(__file__).name, 'run_mixed_equal_priority.py', 'run_mixed_window48.py']:
        (folder/name).write_bytes((h.SCRIPTS/name).read_bytes())
    rows = []; status = 'FAIL'
    try:
        with installed(folder) as ident:
            for item in order:
                limit = 2 if item['policy'] == 'hybrid' else 1
                demand, refs = solo_demand(10240, 20, 32)
                start_bounded(4096, limit, selected[str(limit)]['quantum_ms'], '2048m')
                run, result = case(item['policy'], width=10240, steps=32, requests=48,
                    seed=20, arrival_pattern='burst', interval_ms=4000, solo_increment=demand)
                validation = validate(run, h.ROOT/'capacity-runs', h.ROOT/'mixed-capacity-runs')
                filename = 'independent-mixed-validation.json'
                h.save_json(run/filename, validation)
                backend = backend_gate(run); h.save_json(run/'backend-order-gate.json', backend)
                window = active_window(run, validation); h.save_json(run/'active-request-state-window.json', window)
                row = dict(**item, comparison_set=design['comparison_set'], path=str(run),
                    status=result['status'], validation_status=validation['status'],
                    validation_filename=filename, validation_sha256=sha(run/filename), monitor_identity=ident,
                    numerical_reference_candidates=refs, makespan_s=validation.get('application_makespan_s'),
                    backend_order_status=backend['status'], backend_order_gate_pass=backend['gate_pass'],
                    active_window_status=window['status'], active_window_sha256=sha(run/'active-request-state-window.json'),
                    errors=validation.get('errors'), missing_evidence=validation.get('missing_evidence'))
                rows.append(row); h.save_json(folder/'summary.json', rows)
                h.mirror(run); h.mirror(folder)
                print('PRIORITY_DIAGNOSTIC '+json.dumps({k: row[k] for k in ['path', 'policy', 'status', 'validation_status', 'backend_order_status', 'active_window_status', 'errors', 'missing_evidence']}), flush=True)
                assert result['status'] == validation['status'] == window['status'] == 'PASS', row
                assert backend['gate_pass'], backend
        status = 'PASS'
    except BaseException:
        (folder/'error.log').write_text(traceback.format_exc()); raise
    finally:
        try:
            restore()
        except BaseException:
            status = 'FAIL'; (folder/'cleanup-error.log').write_text(traceback.format_exc()); raise
        finally:
            h.save_json(folder/'completion.json', dict(status=status, attempted=len(rows), planned=len(order)))
            h.mirror(folder)
    print('PRIORITY_DIAGNOSTIC_COMPLETE '+str(folder), flush=True)


if __name__ == '__main__':
    main()
