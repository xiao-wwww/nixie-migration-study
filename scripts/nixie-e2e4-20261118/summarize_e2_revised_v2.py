"""Read-only re-audit and paired summary; never replaces a failed experiment."""
import argparse
import hashlib
import json
from pathlib import Path
from e2_formal_audit import audit_case


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(batch):
    batch = Path(batch).resolve()
    progress = load(batch / 'progress.json')
    assert progress['planned'] == 15 and progress['attempted'] == 15
    assert not progress['unexecuted']
    records = []
    integrity_errors = []
    for row in progress['rows']:
        root = batch.parent / row['root_name']
        completion = load(root / 'completion.json')
        recorded = load(root / 'formal-gate.json')
        audited = audit_case(root)
        if digest(root / 'completion.json') != row['completion_sha256']:
            integrity_errors.append(row['root_name'] + ': completion hash changed')
        for field in ('status', 'errors', 'missing_evidence', 'metrics', 'input_sha256'):
            if (recorded[field] if field != 'input_sha256' else {k.replace(chr(92), '/'): v for k,v in recorded[field].items()}) != (audited[field] if field != 'input_sha256' else {k.replace(chr(92), '/'): v for k,v in audited[field].items()}):
                integrity_errors.append(row['root_name'] + ': audit differs for ' + field)
        copies = audited['copy_chains']
        waits = audited['pressure_bound_kernel_waits']
        overlap = sum(max(0, min(c['end']['monotonic_ns'], w['resume']['monotonic_ns']) -
                          max(c['start']['monotonic_ns'], w['block']['monotonic_ns']))
                      for c in copies for w in waits) / 1e6
        record = dict(repeat=row['repeat'], condition=row['condition'], root_name=row['root_name'],
                      execution_status=completion['status'], cleanup_status=completion['cleanup']['status'],
                      gate_status=audited['status'], errors=audited['errors'],
                      missing_evidence=audited['missing_evidence'], metrics=audited['metrics'],
                      migration_layers=audited['migration_layers'],
                      outbound_copy_rpc_ms=sum(c['end']['duration_ns'] for c in copies)/1e6,
                      pending_A_kernel_copy_rpc_overlap_ms=overlap,
                      resource_minima_bytes=audited['resource_minima_bytes']['all'],
                      audit_sha256=digest(root / 'formal-gate.json'),
                      completion_sha256=digest(root / 'completion.json'))
        records.append(record)
    paired = []
    for repeat in range(1, 6):
        group = {r['condition']: r for r in records if r['repeat'] == repeat}
        p, q, a = (group[c] for c in ('pressure', 'roomy', 'a-c'))
        paired.append(dict(repeat=repeat, complete_triplet_pass=all(r['gate_status'] == 'PASS' for r in group.values()),
                           pressure_minus_roomy_p95_ms=p['metrics']['e2e_ms']['p95']-q['metrics']['e2e_ms']['p95'],
                           pressure_minus_ac_p95_ms=p['metrics']['e2e_ms']['p95']-a['metrics']['e2e_ms']['p95'],
                           pressure_kernel_wait_ms=p['metrics']['pressure_bound_kernel_wait_ms'],
                           roomy_kernel_wait_ms=q['metrics']['measured_kernel_wait_ms'],
                           ac_kernel_wait_ms=a['metrics']['measured_kernel_wait_ms'],
                           pending_kernel_copy_rpc_overlap_ms=p['pending_A_kernel_copy_rpc_overlap_ms']))
    hard_errors = integrity_errors + [r['root_name'] for r in records if r['errors'] or
        r['execution_status'] != 'PASS' or r['cleanup_status'] != 'PASS' or r['gate_status'] == 'FAIL']
    eligible = [p['repeat'] for p in paired if p['complete_triplet_pass'] and p['pending_kernel_copy_rpc_overlap_ms'] > 0]
    if hard_errors:
        decision = 'BLOCKED_HARD_FAILURE'
    elif len(eligible) == 5:
        decision = 'E3_ENTRY_SUPPORTED_ALL_FIVE_REVISED_TRIPLETS'
    elif eligible:
        decision = 'E3_ENTRY_CONDITIONAL_ON_PRESERVED_SUCCESSFUL_TRIPLETS'
    else:
        decision = 'E3_ENTRY_NOT_ESTABLISHED'
    summary = dict(schema='e2-revised-cohort-re-audit-v2-cross-platform-path-keys', decision=decision,
        planned_runs=15, attempted_runs=15, pass_runs=sum(r['gate_status']=='PASS' for r in records),
        scene_not_covered_runs=sum(r['gate_status']=='NOT_COVERED' for r in records),
        failed_runs=sum(r['gate_status']=='FAIL' for r in records), pressure_planned=5,
        pressure_pass=sum(r['condition']=='pressure' and r['gate_status']=='PASS' for r in records),
        eligible_complete_triplet_repeats=eligible, hard_errors=hard_errors, paired=paired, runs=records,
        scope=['v1 audit classified Windows/Linux path separator key differences as integrity errors; v2 normalizes keys only and still compares every byte digest.', 'Revised independent C helper cohort, not the original literal A-alone design.',
               'All 15 cases retained, including scene-only misses. Subset eligibility is unrelated to latency direction.',
               'Copy RPC envelopes and host blocking overlap are measured; hardware DMA overlap is unknown.',
               'Control waits include the conservative C reservation/selection behavior. Their entire wait is not a migration cost.',
               'E3 must use a separate bounded protocol and checker. E4 compares same-build control/global/local to avoid conflating controller changes.'],
        batch_progress_sha256=digest(batch/'progress.json'), analyzer_sha256=digest(Path(__file__)))
    output = batch / 'cohort-re-audit-v2.json'
    if output.exists():
        assert load(output) == summary, 'Refusing to overwrite different evidence'
    else:
        output.write_text(json.dumps(summary, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({k:summary[k] for k in ('decision','pass_runs','scene_not_covered_runs','pressure_pass','eligible_complete_triplet_repeats','hard_errors','paired')}, indent=2))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch',type=Path)
    run(parser.parse_args().batch)
