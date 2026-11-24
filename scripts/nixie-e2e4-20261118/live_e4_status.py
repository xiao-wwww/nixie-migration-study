"""Read compact E4 progress; never decide whether an experiment should pass."""
import json
import sys
from pathlib import Path

batch=Path(sys.argv[1]).resolve()
progress=json.loads((batch/'progress.json').read_text(encoding='utf-8-sig'))
result={k:progress[k] for k in ('phase','planned','attempted','passed','not_covered','failed','unexecuted')}
groups={}
late=[]
for row in progress['rows']:
    if row['status'] not in ('PASS','NOT_COVERED'):
        continue
    val=json.loads((batch.parent/row['root_name']/'validation.json').read_text(encoding='utf-8-sig'))
    if val['a_kind']=='intermittent':
        groups.setdefault((val['size_mib'],val['repeat']),{})[val['mode']]=val.get('timing_coverage',{})
    for direction,timing in val.get('timing_coverage',{}).items():
        late.append(timing['actual_request_lateness_ns']/1e6)
    if row['status']=='NOT_COVERED':
        result.setdefault('not_covered_details',[]).append({'case_id':row['case_id'],'missing':val.get('missing')})
result['completed_intermittent_triplets']=0
result['intermittent_phase_mismatches']=[]
for (size,repeat),modes in groups.items():
    if len(modes)!=3:
        continue
    result['completed_intermittent_triplets']+=1
    for action in ('evict','restore'):
        phases={m:v[action]['arrival_emission_phase'] for m,v in modes.items()}
        if len(set(phases.values()))!=1:
            result['intermittent_phase_mismatches'].append(dict(size_mib=size,repeat=repeat,action=action,phases=phases))
result['actual_request_lateness_range_ms']=[min(late),max(late)] if late else None
print(json.dumps(result,indent=2))
