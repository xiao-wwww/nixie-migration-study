"""Lightweight receipt/count audit of a completed cohort's named validation reports."""
import argparse,hashlib,json
from collections import Counter
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('summary',type=Path);p.add_argument('--output',type=Path,required=True)
a=p.parse_args();design=json.loads(a.summary.read_text());rows=[];errors=[];totals=Counter();seen=set()
for item in design:
    folder=Path(item['path']);name=item.get('validation_filename','independent-capacity-validation.json');path=folder/name
    if folder.name in seen:errors.append('Duplicate run '+folder.name)
    seen.add(folder.name);raw=path.read_bytes();report=json.loads(raw);sha=hashlib.sha256(raw).hexdigest()
    if item.get('validation_sha256') and sha!=item['validation_sha256']:errors.append('Validation hash mismatch '+folder.name)
    terminal=report.get('protocol',{}).get('terminal_migration_audit')
    if terminal is None:errors.append('Terminal audit missing '+folder.name);terminal={}
    status=terminal.get('status');counts=terminal.get('counts',{})
    totals['runs']+=1;totals['runs_with_terminal']+=bool(sum(counts.values()))
    totals['submitted']+=counts.get('submitted',0);totals['unsubmitted']+=counts.get('unsubmitted',0)
    if status not in {'PASS_OS_DEAD_NO_COPY','NOT_APPLICABLE_NO_TERMINAL_CANCELLATION'}:errors.append('Terminal audit not accepted '+folder.name)
    if report.get('status')!=item.get('validation_status'):errors.append('Summary validation status mismatch '+folder.name)
    rows.append(dict(run_id=folder.name,validation_file=name,validation_sha256=sha,validation_status=report.get('status'),
        original_validation_status=item.get('original_validation_status'),max_active=item.get('max_active'),quantum_ms=item.get('quantum_ms'),
        terminal_status=status,counts=counts,accepted_cancellations=terminal.get('accepted_cancellations',[]),
        strict_protocol_status=report.get('protocol',{}).get('strict_report',{}).get('status'),
        cuBLAS_status=report.get('cuBLAS',{}).get('status')))
out=dict(status='FAIL' if errors else 'PASS_NAMED_REPORT_RECEIPTS',errors=errors,totals=dict(totals),runs=rows,
    summary_file=str(a.summary),summary_sha256=hashlib.sha256(a.summary.read_bytes()).hexdigest(),
    scope='Counts only explicitly named completed-cohort reports. Does not rerun experiments or turn cancellation into successful copied bytes; raw strict failures remain in their original reports.')
with a.output.open('x') as f:json.dump(out,f,indent=2);f.write('\n')
print(json.dumps(dict(status=out['status'],totals=out['totals'],errors=errors,
    triggered=[r['run_id'] for r in rows if sum(r['counts'].values())])));raise SystemExit(bool(errors))
