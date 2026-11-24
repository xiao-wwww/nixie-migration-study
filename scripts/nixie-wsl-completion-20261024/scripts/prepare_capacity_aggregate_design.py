"""Build explicit native aggregate membership from frozen summary, no GPU work."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def read(path):return json.loads(path.read_text())
def receipt(path):return dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),bytes=path.stat().st_size)


def prepare(root):
    root=Path(root); summary_path=root/'capacity-native-screening-summary.json'
    design_path=root/'capacity-native-screening-design.json'
    rows=read(summary_path); native_design=read(design_path)
    widths=native_design['widths']; starts=[s[0] for s in native_design['seed_pairs']]
    solo_seeds=[s for pair in native_design['seed_pairs'] for s in pair]
    expected={(width,seed,'solo') for width in widths for seed in solo_seeds}
    expected|={(width,seed,policy) for width in widths for seed in starts for policy in ['native-concurrent','native-admission']}
    actual=[(r['width'],r['seed'],r['policy']) for r in rows]
    if set(actual)!=expected or len(actual)!=len(expected):raise ValueError('Native summary is missing/duplicating planned cells')
    groups={policy:dict(name=name,role=role,runs=[]) for policy,name,role in [
        ('solo','native-independent-solo-references','screening'),
        ('native-concurrent','native-concurrent-screening','native'),
        ('native-admission','native-fifo-admission-screening','native')]}
    for item in rows:
        folder=Path(item['path'])
        if folder.resolve().parent!=(root/'capacity-runs').resolve():raise ValueError('Unexpected native run root')
        meta=read(folder/'metadata.json'); result=read(folder/'results.json')
        validation_name='screening-capacity-validation.json' if item['policy']=='solo' else 'independent-capacity-validation.json'
        validation=read(folder/validation_name)
        allowed_policies={'solo','native-solo-screening'} if item['policy']=='solo' else {item['policy']}
        if (meta['backend']!='native' or meta['policy'] not in allowed_policies or meta['width']!=item['width']
                or meta['seed']!=item['seed'] or meta['steps']!=native_design['steps'] or meta['batch']!=native_design['batch']
                or result['status']!=item['status']):raise ValueError('Summary/raw mismatch '+str(folder))
        groups[item['policy']]['runs'].append(dict(run_id=folder.name,validation=validation_name,
            summary_policy=item['policy'],raw_policy=meta['policy'],source_status=result['status'],validation_status=validation['status']))
    groups=list(groups.values())
    sources=[receipt(summary_path),receipt(design_path)]
    upper_summary=root/'capacity-upper-solo-summary.json'
    if upper_summary.exists():
        upper=read(upper_summary); folder=Path(upper['path']); check=read(folder/'independent-capacity-validation.json')
        groups.append(dict(name='single-upper-boundary-characterization',role='screening',
            exclusion='Separate W13312 seed20 steps32 point; never pooled with 64-step native matrix.',
            runs=[dict(run_id=folder.name,validation='independent-capacity-validation.json',
                       source_status=upper['status'],validation_status=check['status'])]))
        sources.extend([receipt(upper_summary),receipt(root/'capacity-upper-solo-design.json')])
    return dict(schema='capacity-final-aggregate-design-draft-v1',status='DRAFT_NATIVE_MEMBERSHIP_COMPLETE_NIXIE_PENDING',
        sources=sources,native_expected_attempts=len(expected),native_source_status_counts=dict(Counter(r['status'] for r in rows)),
        grouping_policy='Membership and selected validation filenames are explicit. Do not overwrite old reports or let a later PASS hide an original FAIL.',
        groups=groups,pending_groups=[
            dict(name='nixie-equal-budget-quantum-tuning',role='tuning',status='WAITING_FOR_RAW_SUMMARY',
                 expected=dict(max_active=[1,2],quantum_ms=[10,50,100,250],job_seeds=[20,21],steps=32,pairs_per_candidate=1,
                               managed_mib=4096,shmem_mib=2048,hostmem_base_mib=256,hostmem_burst_mib=0),
                 selection_rule='For each slot count, among passing candidates within 5% of minimum application makespan choose largest quantum; same four-candidate budget. No tuning result is a final test repeat.'),
            dict(name='nixie-temporal-tuned-screening',role='formal',status='WAITING_FOR_HOSTFIX_GATE_SUPPORTED_WIDTHS_AND_RAW_SUMMARY',
                 expected=dict(seed_pairs=[[41,42],[43,44],[45,46]],steps=64,max_active=1)),
            dict(name='nixie-hybrid-tuned-screening',role='formal',status='WAITING_FOR_HOSTFIX_GATE_SUPPORTED_WIDTHS_AND_RAW_SUMMARY',
                 expected=dict(seed_pairs=[[41,42],[43,44],[45,46]],steps=64,max_active=2)),
            dict(name='mixed-real-state-foreground-background',role='mixed',status='WAITING_FOR_SEPARATE_BOUNDING_SMOKE_AND_FROZEN_COHORT')],
        interpretation=['All failures/refusals/incomplete attempts remain in inventory, including unassigned early gates.',
                        'Native safety refusal is not measured OOM.',
                        'Sum-solo peaks rho, exact live training storage and sampled physical NVML consumption are separate quantities.',
                        'Three independent paired final runs are exploratory, not a stable P99/significance claim.',
                        'Only extend via a new version after raw summary and selected quantum receipts exist.'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    report=prepare(args.root)
    with args.output.open('x') as handle:json.dump(report,handle,indent=2)
    print(json.dumps(dict(native_attempts=report['native_expected_attempts'],native_statuses=report['native_source_status_counts'],
                          groups=[dict(name=g['name'],runs=len(g['runs'])) for g in report['groups']])))
