"""Complete original screening attempts; retain one safety abort and one separate recheck."""
import hashlib,json
from pathlib import Path
import launcher as h
from run_capacity_nixie_matrix import checked
from run_capacity_hostfix_gates import restore

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

if __name__=='__main__':
    initial_design=h.ROOT/'capacity-nixie-screening-design.json'
    initial_summary=h.ROOT/'capacity-nixie-screening-summary.json'
    design=json.loads(initial_design.read_text());rows=json.loads(initial_summary.read_text())
    assert len(rows)==5 and all(r['validation_status']=='PASS' for r in rows[:4])
    failed=rows[4];assert failed['status']==failed['validation_status']=='FAIL'
    assert Path(failed['path']).name=='20261024-041433-163532-temporal-tuned-w12288-s41-n2'
    original_result=json.loads((Path(failed['path'])/'results.json').read_text())
    assert len(original_result['errors'])==1 and 'TimeoutExpired' in original_result['errors'][0] and 'nvidia-smi' in original_result['errors'][0]
    assert [(r['width'],r['seed'],r['max_active']) for r in rows]==[tuple(x) for x in design['order'][:5]]
    for row in rows:row.update(attempt_role='original_screening',validation_filename='independent-capacity-validation.json')
    identifier=h.stamp()+'-screening-resume'
    plan=dict(original_design=str(initial_design),original_design_sha256=sha(initial_design),
        original_summary=str(initial_summary),original_summary_sha256=sha(initial_summary),
        original_requested_attempts=18,remaining_original_order=design['order'][5:],
        supplemental_order=[design['order'][4]],supplemental_budget=1,
        reason='Controller resource query exceeded existing 3s timeout and correctly cancelled. Original FAIL retained; no numerical or protocol completion inferred.',
        rule='Unchanged worker, source, monitor, floors, deadline, selected quantum and remaining order. Complete original13 then one separately marked infrastructure recheck. Stop on any new failure; never retry until success.')
    h.save_json(h.ROOT/(identifier+'-design.json'),plan)
    try:
        work=[(entry,'original_screening') for entry in design['order'][5:]]+[(design['order'][4],'supplemental_infrastructure_recheck')]
        for (width,seed,limit),role in work:
            quantum=design['selected'][str(limit)]['quantum_ms']
            row=checked(width,limit,quantum,seed,design['steps'],'temporal-tuned' if limit==1 else 'hybrid-tuned')
            row.update(attempt_role=role,validation_filename='independent-capacity-validation.json')
            if role.startswith('supplemental'):row['recheck_of']=failed['path']
            rows.append(row);h.save_json(h.ROOT/(identifier+'-summary.json'),rows)
            assert row['status']=='PASS' and row['validation_status']=='PASS' and row['backend_order_gate_pass'],row
        destination=h.ROOT/'capacity-nixie-screening-completed-summary.json'
        assert not destination.exists()
        h.save_json(destination,dict(original_requested=18,supplemental_requested=1,
            original_status_counts={status:sum(r['attempt_role']=='original_screening' and r['status']==status for r in rows) for status in ['PASS','FAIL']},
            supplemental_status_counts={status:sum(r['attempt_role'].startswith('supplemental') and r['status']==status for r in rows) for status in ['PASS','FAIL']},
            rows=rows,scope='Supplemental completion never replaces the original failure or its denominator. All timing summaries remain instrumented and conditional on completion.'))
        print('SCREENING_COMPLETE_ORIGINAL18_PLUS_SUPPLEMENTAL1',flush=True)
    finally:restore()
