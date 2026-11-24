"""Preserve the original pilot denominator after its observed start-resource failure."""
import hashlib,json
from datetime import datetime,timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def load(p):return json.loads(p.read_text(encoding='utf-8-sig'))
plan=ROOT/'e5-final6-pilot-plan-frozen-v1.json'
cases=[]
for row in load(plan)['cases']:
    case=Path(row['root']).name if 'root' in row else Path(row['linux_root']).name
    directory=ROOT/case
    if directory.exists():
        completion=load(directory/'completion.json');whole=load(directory/'independent-cohort-audit-v10.json')
        status=whole['status']
        if status not in ('PASS','FAIL'):raise RuntimeError('Unexpected classification')
        cases.append(dict(case_id=row['case_id'],case=case,status=status,completion=completion,
            completion_sha256=sha(directory/'completion.json'),independent_audit_file=case+'/independent-cohort-audit-v10.json',
            independent_audit_sha256=sha(directory/'independent-cohort-audit-v10.json'),errors=whole['errors']))
    else:cases.append(dict(case_id=row['case_id'],case=case,status='UNEXECUTED_DEPENDENT_BATCH_STOP'))
if [r['status'] for r in cases]!=['PASS','FAIL']+['UNEXECUTED_DEPENDENT_BATCH_STOP']*4:raise RuntimeError('Original fixed order/status differs')
record=dict(schema='e5-final-six-batch-outcome-v1',status='FAILED_PREFORMAL_RESOURCE_GATE',created_utc=datetime.now(timezone.utc).isoformat(),
    original_plan_sha256=sha(plan),planned=6,attempted=2,passed=1,failed=1,unexecuted=4,formal_attempted=0,formal_planned=18,
    no_formal_launch_authorized=True,cases=cases,limiting_gate=dict(phase='fresh_start',available_windows_bytes=4278439936,required_windows_bytes=4294967296,
    shortfall_bytes=4294967296-4278439936,workers_started=0,daemon_started=False,cleanup='PASS'),
    first_case_old_whole9_fail_preserved=True,first_case_new_whole10='PASS',
    next_condition='Restore host memory headroom and prospectively declare a new complete pilot batch; do not replace this failure or use this batch to authorize formal runs.')
out=ROOT/'e5-final6-batch01-outcome-v1.json'
with out.open('x',encoding='utf-8') as f:json.dump(record,f,indent=2);f.write('\n')
print(json.dumps(dict(path=str(out),sha256=sha(out),planned=6,passed=1,failed=1,unexecuted=4)))
