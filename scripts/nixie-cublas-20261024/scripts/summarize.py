"""Read recorded evidence, add separate analysis; never rewrite run results."""
import collections,csv,hashlib,json,shutil
from pathlib import Path
import launcher as h
from validate_app_storage import validate_folder
from validate_cublas_completion import validate_with_completion_exceptions

def save(p,x):h.save_json(p,x)
out=h.ROOT/'analysis';out.mkdir(exist_ok=True)
rows=[];totals=collections.Counter();directions=collections.Counter();symbols=collections.Counter();sampled_gpu_free=[]
for d in sorted((h.ROOT/'real-app-runs').iterdir()):
    m=json.loads((d/'metadata.json').read_text());r=json.loads((d/'results.json').read_text())
    native=m['backend']=='native';cap=m['daemon']['residency_budget_mib'];pressure=m.get('pressure_mib',0)
    cohort='native' if native else 'state-eviction' if pressure else 'workspace-migration' if cap==112 else 'all-resident'
    row=dict(run_id=d.name,cohort=cohort,seed=m['seed'],steps=m['steps'],requests=m['requests'],status=r['status'],
        max_active=None if native else m['daemon']['hybrid_max_active'],cap_mib=cap,pressure_mib=pressure,resume=m['resume_half'],
        registered_peak=0,accuracy=r.get('train',{}).get('test_accuracy'),storage_status='NOT_CHECKED',migration_operations=0,
        cublas_calls=r.get('call_validation',{}).get('completed_calls',0),comparison='BASELINE' if native else 'MISSING')
    row['call_classification']=r.get('call_validation',{}).get('classification','STRICT_PASS' if r.get('call_validation',{}).get('status')=='PASS' else r.get('call_validation',{}).get('status','NOT_RUN'))
    row['post_completion_os_death_exceptions']=len(r.get('call_validation',{}).get('completion_exit_proof',{}).get('exceptions',[]))
    samples=d/'status.csv'
    if samples.exists():
        status_rows=list(csv.DictReader(samples.open()))
        row['device0_resident_procs_peak']=max([int(x['device0_procs']) for x in status_rows if x['device0_procs']]+[0])
        sampled_gpu_free.extend(int(x['gpu_free_bytes']) for x in status_rows if x['gpu_free_bytes'])
    if (d/'samples.jsonl').exists():
        for line in (d/'samples.jsonl').read_text().splitlines():
            processes=json.loads(line).get('nixie_process_json')
            if isinstance(processes,list):row['registered_peak']=max(row['registered_peak'],len(processes))
    comparison=d/'native-comparison.json'
    if comparison.exists():row['comparison']=json.loads(comparison.read_text())['status']
    if not native and r['status']=='PASS':
        call_report=validate_with_completion_exceptions(d)
        save(out/(d.name+'-calls-final.json'),call_report)
        assert call_report['status']=='PASS',(d,call_report['errors'])
        storage=validate_folder(d)
        # Earlier separate analysis is retained verbatim; final analysis uses the
        # latest strict validator and explicitly hashes its input log files.
        save(out/(d.name+'-storage.json'),storage)
        row['storage_status']=storage['status'];row['some_real_state_bidirectional']=storage.get('all_apps_have_some_parameter_and_required_optimizer_state_fully_bidirectional')
        row['state_attributed_operations']=storage.get('state_attributed_operations')
        protocol=r['protocol_validation'];row['migration_operations']=protocol['positive_migration_operations']
        directions.update(protocol['migration_bytes_by_direction']);symbols.update(r['call_validation']['observed_symbols'])
        totals['successful_quiescence_pairs']+=r['call_validation']['successful_quiescence_pairs']
        totals['call_ack_overlaps']+=r['call_validation']['acknowledged_quiescence_overlapping_cublas_calls']
        totals['migration_operations']+=row['migration_operations']
    elif not native and r['status']=='FAIL' and all(k in r for k in ['llm','train','pressure']):
        storage=validate_folder(d);save(out/(d.name+'-storage-final.json'),storage)
        calls=validate_with_completion_exceptions(d);save(out/(d.name+'-calls-final.json'),calls)
        row['storage_status']=storage['status'];row['separate_forensic_call_status']=calls['status']
        row['separate_forensic_classification']=calls['classification']
        row['source_status_preserved']='FAIL'
        row['migration_operations']=r['protocol_validation']['positive_migration_operations']
        row['state_attributed_operations']=storage['state_attributed_operations']
        row['separate_forensic_protocol_status']=r['protocol_validation']['status']
    totals[cohort+'_'+r['status']]+=1;rows.append(row)
save(out/'application-runs.json',rows)
keys=list(dict.fromkeys(k for r in rows for k in r))
with (out/'application-runs.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(rows)
probes=[]
for p in sorted((h.ROOT/'diagnostics').glob('*/results.json')):
    r=json.loads(p.read_text());v=r.get('call_validation',{})
    probes.append(dict(run_id=p.parent.name,status=r.get('status'),exit_code=r.get('exit_code'),validation=v.get('status'),
        observed_symbols=v.get('observed_symbols',{}),rejections=v.get('rejected_calls'),reason_verified=r.get('actual_rejection_reason_verified')))
save(out/'probes.json',probes)
all_free=sampled_gpu_free.copy()
for p in (h.ROOT/'real-app-runs').glob('*/results.json'):
    r=json.loads(p.read_text())
    all_free.extend(x['gpu_free_bytes'] for x in r.get('resources',[]) if x.get('gpu_free_bytes') is not None)
summary=dict(status='MEASURED',counts=dict(totals),real_app_observed_symbols=dict(symbols),real_app_migration_bytes=dict(directions),
    physical_gpu_min_free_bytes=min(all_free) if all_free else None,run_count=len(rows),
    decision='BOUNDED_CUBLAS_AND_APPLICATION_CORRECTNESS; overall research G4 remains INCONCLUSIVE',
    full_state_pass_runs=[x['run_id'] for x in rows if x['storage_status']=='PASS' and x['status']=='PASS'],
    cap112_state_inconclusive_runs=[x['run_id'] for x in rows if x['cohort']=='workspace-migration' and x['storage_status']=='INCONCLUSIVE'],
    limits=['Single visible GPU0 primary context and one host submission thread','Six typed LP64 cuBLAS entrypoints; no universal driver/CUDA interception',
        'Explicit autograd multithreading disabled, FP32 eager apps, deterministic settings','Instrumented correctness cohort: no performance or device-overlap claim',
        'Small models and artificial managed budgets: no real physical-capacity pressure claim','Server checkpoint1 remains separate MPS-only pasted evidence'])
save(out/'summary.json',summary)
history=h.ROOT/'scripts-history';history.mkdir(exist_ok=True)
current=(h.SCRIPTS/'real_app_worker.py').read_bytes()
before=current.replace(b"            emit('storage_invalidate',phase='checkpoint_recreate')\n",b'').replace(b"            storages('checkpoint_restored',m,opt)\n",b'')
for raw,label in [(current,'current'),(before,'prior observability variant reconstructed and hash-verified')]:
    digest=hashlib.sha256(raw).hexdigest();(history/(digest+'.py')).write_bytes(raw)
expected={json.loads(p.read_text())['worker_sha256'] for p in (h.ROOT/'real-app-runs').glob('*/metadata.json')}
assert expected<={p.stem for p in history.glob('*.py')},expected
save(history/'index.json',dict(recorded_worker_hashes=sorted(expected),verification='Every worker hash recorded before each launch has an exact byte-identical saved source; pre-invalidation variant recovered by reversing those two instrumentation-only lines.'))
h.mirror(history);h.mirror(out)
print(json.dumps(summary,indent=2),flush=True)
