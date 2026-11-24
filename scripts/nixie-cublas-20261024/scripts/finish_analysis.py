"""Clarify failed-attempt counters without changing any original run result."""
import csv,json
import launcher as h
folder=h.ROOT/'analysis';rows=json.loads((folder/'application-runs.json').read_text())
for row in rows:
    if row['status']=='FAIL' and row['cohort']=='state-eviction':
        r=json.loads((h.ROOT/'real-app-runs'/row['run_id']/'results.json').read_text())
        storage=json.loads((folder/(row['run_id']+'-storage-final.json')).read_text())
        row.update(migration_operations=r['protocol_validation']['positive_migration_operations'],
            state_attributed_operations=storage['state_attributed_operations'],
            separate_forensic_protocol_status=r['protocol_validation']['status'],
            separate_forensic_numerical_status=json.loads((folder/'first-full-state-attempt-numerical.json').read_text())['status'])
        assert row['status']=='FAIL'
h.save_json(folder/'application-runs.json',rows)
with (folder/'application-runs.csv').open('w',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
    writer.writeheader();writer.writerows(rows)
s=json.loads((folder/'summary.json').read_text());s['aggregate_scope']='Call, quiescence and migration totals include PASS Nixie real-application runs only. Original failed attempt and native runs remain separately listed.'
h.save_json(folder/'summary.json',s);h.mirror(folder)
print('ANALYSIS_FINAL_PASS')
