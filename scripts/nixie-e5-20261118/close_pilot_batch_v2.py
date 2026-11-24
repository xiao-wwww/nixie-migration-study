import argparse,hashlib,json
from pathlib import Path
from datetime import datetime,timezone
HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
p=argparse.ArgumentParser();p.add_argument('--plan',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
plan=load(a.plan);rows=[]
for row in plan['cases']:
    root=HERE/Path(row['root']).name
    if root.exists():
        report=root/'independent-cohort-audit-v10.json';completion=load(root/'completion.json')
        rows.append(dict(case_id=row['case_id'],execution_case_id=row.get('execution_case_id'),root=root.name,status=load(report)['status'],
          completion_sha256=sha(root/'completion.json'),audit_sha256=sha(report),completion=completion))
    else:rows.append(dict(case_id=row['case_id'],execution_case_id=row.get('execution_case_id'),root=root.name,status='UNEXECUTED_DEPENDENT_BATCH_STOP'))
counts={s:sum(r['status']==s for r in rows) for s in ('PASS','FAIL','NOT_COVERED','INCOMPLETE_EVIDENCE','UNEXECUTED_DEPENDENT_BATCH_STOP')}
if len(rows)!=6 or counts['FAIL']!=1:raise RuntimeError('Expected one observed failure in original six')
out=dict(schema='e5-final-six-batch-outcome-v2',batch_id=plan['batch_id'],status='FAILED_PREFORMAL_RESOURCE_GATE',created_utc=datetime.now(timezone.utc).isoformat(),
    original_plan_sha256=sha(a.plan),planned=6,attempted=6-counts['UNEXECUTED_DEPENDENT_BATCH_STOP'],counts=counts,cases=rows,formal_attempted=0,formal_planned=18,no_formal_launch_authorized=True)
with a.output.open('x',encoding='utf-8') as f:json.dump(out,f,indent=2);f.write('\n')
print(json.dumps(dict(path=str(a.output),sha256=sha(a.output),counts=counts)))
