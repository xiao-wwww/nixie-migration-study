"""Renew the expired monitor binding; preserve experiment inputs and original launches."""
import hashlib,json
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
rows=[]
for cell in ('steady-global','steady-local','burst-local','burst-global','burst-wait'):
    case='e5-cohort-pilot-r1-'+cell+'-01'
    original=ROOT/(case+'-launch-v1.json')
    if (ROOT/case).exists() or (ROOT/(case+'-outer-launch-v1.jsonl')).exists():raise RuntimeError('Existing execution must not be replaced')
    obj=json.loads(original.read_text(encoding='utf-8-sig'))
    if obj['host_guard_dir']!='host-guard-cohort-03':raise RuntimeError('Unexpected prior monitor')
    obj['host_guard_dir']='host-guard-cohort-04'
    obj['resume_receipt']=dict(original_launch_file=original.name,original_launch_sha256=sha(original),reason='Prior bounded host monitor expired overnight; only monitor directory changed',script_sha256=sha(Path(__file__)))
    out=ROOT/(case+'-launch-v2.json')
    with out.open('x',encoding='utf-8') as f:json.dump(obj,f,indent=2);f.write('\n')
    rows.append(dict(path=out.name,sha256=sha(out)))
print(json.dumps(rows,indent=2))
