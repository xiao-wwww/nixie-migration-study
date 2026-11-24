"""Summarize all fixed E4 cells; no selection based on performance direction."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

def stats(values):
    return dict(n=len(values),median=median(values) if values else None,
                minimum=min(values) if values else None,maximum=max(values) if values else None)

def run(batch):
    batch=Path(batch).resolve();source=batch/'independent-batch-audit.json'
    audit=json.loads(source.read_text(encoding='utf-8-sig'))
    assert audit['phase']=='formal' and audit['declared_cases']==135
    cases={(c.get('size_mib'),c.get('a_kind'),c.get('repeat'),c.get('mode')):c for c in audit['cases']}
    pair_gates={(p['size_mib'],p['a_kind'],p['repeat']):p for p in audit['paired_triplets']}
    cells=[]
    for size in (16,256,1024):
        for workload in ('compute','memory','intermittent'):
            records=[]
            for repeat in range(1,6):
                triplet={mode:cases.get((size,workload,repeat,mode)) for mode in ('control','global','local')}
                status={mode:c['status'] if c else 'UNEXECUTED' for mode,c in triplet.items()}
                gate=pair_gates[(size,workload,repeat)]
                row=dict(repeat=repeat,status=status,paired_qualification=gate,
                         complete_valid_triplet=all(v=='PASS' for v in status.values()) and gate['status']=='PASS')
                if all(c and c.get('metrics') for c in triplet.values()):
                    metrics={m:c['metrics'] for m,c in triplet.items()}
                    row['p95_gpu_completion_ms']={m:v['scheduled_to_sync']['p95_ms'] for m,v in metrics.items()}
                    row['copy_phase_sum_ms']={m:sum(v['direction_copy_envelope_ms'].values()) for m,v in metrics.items()}
                    row['copy_phase_by_direction_ms']={m:dict(v['direction_copy_envelope_ms']) for m,v in metrics.items()}
                    row['copy_rpc_sum_ms']={m:sum(sum(x) for x in v['direction_rpc_ms'].values()) for m,v in metrics.items()}
                    row['migration_and_fixed_hold_roundtrip_ms']={m:v['roundtrip_host_ms'] for m,v in metrics.items()}
                    row['forced_A_pause_ms']={m:sum(v['a_gate_pause_host_ms']) for m,v in metrics.items()}
                    row['completed_in_window']={m:v['completed_in_fixed_window'] for m,v in metrics.items()}
                    row['local_minus_global_p95_ms']=row['p95_gpu_completion_ms']['local']-row['p95_gpu_completion_ms']['global']
                    row['local_minus_global_copy_phase_ms']=row['copy_phase_sum_ms']['local']-row['copy_phase_sum_ms']['global']
                    row['local_minus_control_p95_ms']=row['p95_gpu_completion_ms']['local']-row['p95_gpu_completion_ms']['control']
                records.append(row)
            valid=[r for r in records if r['complete_valid_triplet']]
            cells.append(dict(size_mib=size,a_kind=workload,planned_triplets=5,qualified_triplets=len(valid),
                local_minus_global_p95_ms=stats([r['local_minus_global_p95_ms'] for r in valid]),
                local_minus_global_copy_phase_ms=stats([r['local_minus_global_copy_phase_ms'] for r in valid]),
                local_minus_control_p95_ms=stats([r['local_minus_control_p95_ms'] for r in valid]),
                per_mode_p95_ms={m:stats([r['p95_gpu_completion_ms'][m] for r in valid]) for m in ('control','global','local')},
                per_mode_copy_phase_ms={m:stats([r['copy_phase_sum_ms'][m] for r in valid]) for m in ('control','global','local')},
                observed_local_p95_lower_pairs=sum(r['local_minus_global_p95_ms']<0 for r in valid),records=records))
    assert sum(c['qualified_triplets'] for c in cells)==audit['qualified_complete_triplets'], 'Strict paired denominator differs from independent audit'
    result=dict(schema='e4-paired-screening-summary-v2-timing-qualified',audit_status=audit['status'],original_planned_cases=135,
        original_planned_triplets=45,status_counts=audit['status_counts'],qualified_complete_triplets=sum(c['qualified_triplets'] for c in cells),
        cells=cells,source_audit_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        interpretation=['A negative local-minus-global P95 difference means the qualified paired run had a lower A completion-latency P95; it does not imply every request was faster.',
                        'Positive local-minus-global copy-phase time means local pause delayed B transfer phases.',
                        'The copy-phase sum excludes the intentionally fixed time B is held out; full roundtrip is recorded separately.',
                        'All 135 cells and all five paired repeats remain listed. Aggregate deltas require the independent timing-qualified paired gate as well as protocol/numerical success; no filtering by performance direction.',
                        'Intermittent triplets must share the same actual arrival-emission phase in both transfer directions. This describes emission timing, not instantaneous GPU busy state.',
                        'Control always runs first; global/local order alternates by repeat. Control contrasts retain an order limitation.',
                        'GPU completion is host-observed synchronization return. Output verification occurs after the observation window.',
                        'Five pairs describe screening observations and ranges, not production tail reliability or proof of DMA concurrency.'])
    output=batch/'paired-screening-summary.json'
    assert not output.exists(),'Refusing to replace a summary'
    output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=result['audit_status'],counts=result['status_counts'],qualified_triplets=result['qualified_complete_triplets'],cells=[{k:c[k] for k in ('size_mib','a_kind','qualified_triplets','local_minus_global_p95_ms','local_minus_global_copy_phase_ms')} for c in cells]),indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('batch',type=Path);run(p.parse_args().batch)
