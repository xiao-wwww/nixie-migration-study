"""Resume the frozen eight-point design after a versioned checker schema correction.

No prior raw run or failing report is changed. No candidate is rerun or replaced.
"""
import hashlib,json
from pathlib import Path
import launcher as h
from run_capacity_nixie_matrix import checked
from run_capacity_hostfix_gates import restore

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

if __name__=='__main__':
    original_design=h.ROOT/'capacity-quantum-tuning-design.json'
    original_summary=h.ROOT/'capacity-quantum-tuning-summary.json'
    design=json.loads(original_design.read_text());rows=json.loads(original_summary.read_text())
    assert len(rows)==5 and [(r['max_active'],r['quantum_ms']) for r in rows]==[tuple(x) for x in design['order'][:5]]
    identifier=h.stamp()+'-quantum-resume'
    current_build=json.loads((h.ROOT/'build-manifest.json').read_text())
    corrections={'20261024-040544-476320-quantum-tuning-w10240-s20-n2':'independent-capacity-validation-v2.json'}
    for row in rows:
        folder=Path(row['path']);metadata=json.loads((folder/'metadata.json').read_text())
        assert metadata['build']==current_build,'Cannot pool a different tested source/binary'
        report_name=corrections.get(folder.name,'independent-capacity-validation.json')
        report_path=folder/report_name;report=json.loads(report_path.read_text())
        assert row['status']=='PASS' and report['status']=='PASS' and row['backend_order_gate_pass']
        row.update(original_validation_status=row['validation_status'],validation_status=report['status'],
            validation_filename=report_name,validation_sha256=sha(report_path))
        if folder.name in corrections:
            row['correction_reason']='Original strict storage pairing did not represent independently proved no-RPC OS-dead cancellation; original FAIL report preserved. No GPU rerun, success bytes, state coverage, or numerical exemption added.'
    continuation=dict(original_design=str(original_design),original_design_sha256=sha(original_design),
        original_summary=str(original_summary),original_summary_sha256=sha(original_summary),
        corrections=corrections,remaining_order=design['order'][5:],
        rule='Same frozen order/budget/selection, one original raw run per candidate; keep original failed validation alongside explicit corrected evidence.',
        source_build=current_build)
    h.save_json(h.ROOT/(identifier+'-design.json'),continuation)
    target=h.ROOT/'capacity-quantum-tuning-completed-summary.json'
    assert not target.exists(),'Do not overwrite a completed cohort'
    try:
        for limit,quantum in design['order'][5:]:
            row=checked(design['width'],limit,quantum,20,32,'quantum-tuning')
            report_path=Path(row['path'])/'independent-capacity-validation.json'
            row.update(validation_filename=report_path.name,validation_sha256=sha(report_path))
            rows.append(row);h.save_json(h.ROOT/(identifier+'-summary.json'),rows)
            assert row['status']=='PASS' and row['validation_status']=='PASS' and row['backend_order_gate_pass'],row
            assert row['observed_quantum_ms']==[quantum],row
        selected={}
        for limit in [1,2]:
            candidates=[row for row in rows if row['max_active']==limit]
            assert len(candidates)==4
            minimum=min(row['makespan_s'] for row in candidates)
            best=max((row for row in candidates if row['makespan_s']<=minimum*1.05),key=lambda row:row['quantum_ms'])
            selected[str(limit)]=dict(quantum_ms=best['quantum_ms'],minimum_observed_s=minimum,
                selected_tuning_run=best['path'],selected_tuning_s=best['makespan_s'],
                selected_validation_filename=best['validation_filename'])
        assert not (h.ROOT/'capacity-selected-quantum.json').exists()
        h.save_json(target,rows);h.save_json(h.ROOT/'capacity-selected-quantum.json',selected)
        print('SELECTED_QUANTUM '+json.dumps(selected),flush=True)
    finally:restore()
