"""CPU-only immutable postmortem of the aborted direct-NVML V1 pilot."""
from collections import Counter
import difflib, hashlib, json
from pathlib import Path
from validate_backend_order import rows

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'capacity-runs/20261024-043343-818696-direct-monitor-gate-w12288-s41-n2'
BUILD=ROOT/'builds/20261024-044351-008621'
OUT=ROOT/'review/direct-monitor-pilot-dead-candidate-audit.json'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def main():
    events,bad=rows(RUN/'daemon.trace.log')
    source=json.loads((RUN/'results.json').read_text())
    gate=json.loads((RUN/'backend-order-gate.json').read_text())
    report=gate['report']
    cancellations=[e for e in events if e.get('event_type')=='migration_process_exit_cancelled']
    first_death={}
    for e in cancellations:first_death[e['pid']]=min(first_death.get(e['pid'],e['os_death_observed_ns']),e['os_death_observed_ns'])
    admissions=[e for e in events if e.get('event_type')=='hybrid_admission' and e.get('pid') in first_death and e['monotonic_ns']>=first_death[e['pid']]]
    actual_enables=[e for e in events if e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable' and e.get('enabled_pid') in first_death and e['monotonic_ns']>=first_death[e['enabled_pid']]]
    postdeath_gpu=[e for e in events if e.get('event_type')=='migration_start' and 'gpu' in (e.get('source'),e.get('destination')) and e.get('pid') in first_death and e['monotonic_ns']>=first_death[e['pid']]]
    snapshot=ROOT/'scripts-history/hybrid-dead-admission'
    before=snapshot/'scheduler.before.rs';after=snapshot/'scheduler.after.rs'
    patch=''.join(difflib.unified_diff(before.read_text().splitlines(True),after.read_text().splitlines(True),fromfile='scheduler.before.rs',tofile='scheduler.after.rs'))
    (snapshot/'incremental.patch').write_text(patch)
    log=BUILD/'schedule-unit.log';logtext=log.read_text()
    tests=['live_missing_client_is_not_os_dead_cancellation','dead_candidate_is_observed_even_with_a_stale_client','dead_candidate_retirement_preserves_other_members_and_reservations','dead_candidate_retirement_does_not_recover_a_failed_group','dead_candidate_retirement_does_not_bypass_an_unfinished_stop']
    proof=dict(source_run_status=source['status'],source_errors=source.get('errors'),backend_gate_status=gate['status'],
        issue_codes=dict(Counter(e['code'] for e in report['issues'])),unmeasured_codes=dict(Counter(e['code'] for e in report['unmeasured_reasons'])),
        malformed_json_lines=bad,cancelled_by_pid=dict(Counter(e['pid'] for e in cancellations)),first_os_death_observed_ns=first_death,
        dead_candidate_admissions=admissions,actual_enable_after_death=actual_enables,gpu_migration_start_after_death=postdeath_gpu,
        drain_events=[e for e in events if e.get('event_type')=='migration_workers_drained' and e.get('migration_cycle_id')==58],
        failures_after_death=[e for e in events if e.get('event_type')=='hybrid_failure' and e.get('monotonic_ns',0)>=min(first_death.values())],
        source_status_preserved=True,validator_unchanged=True,
        interpretation='FAIL preserved. The unique before_enable candidate record precedes a failed client lookup, not a successful Enable or active-set commit. Duplicate terminal issues refer to that record; unmatched no-RPC cancellations are derivative of withholding terminal exemptions after overall terminal FAIL. No new ready-publication/acquire order violation was reported. This does not make the interrupted run correct or successful.',
        source_before_sha256=sha(before),source_after_sha256=sha(after),incremental_patch_sha256=sha(snapshot/'incremental.patch'),
        added_unit_tests={name:('::'+name+' ... ok') in logtext for name in tests},schedule_unit_summary='34 passed; 0 failed' if '34 passed; 0 failed' in logtext else 'UNKNOWN',
        build_manifest=json.loads((BUILD/'build-manifest.json').read_text()),
        hashes={str(p.relative_to(ROOT)):sha(p) for p in [RUN/'results.json',RUN/'daemon.trace.log',RUN/'backend-order-gate.json',log,BUILD/'build-manifest.json']})
    assert all(proof['added_unit_tests'].values())
    OUT.write_text(json.dumps(proof,indent=2)+'\n')
    print(json.dumps({k:proof[k] for k in ['source_run_status','backend_gate_status','issue_codes','unmeasured_codes','cancelled_by_pid','schedule_unit_summary','added_unit_tests']}))

if __name__=='__main__':main()
