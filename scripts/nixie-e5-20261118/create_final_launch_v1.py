"""Bind a fresh explicit cohort launch; does not execute an experiment."""
import argparse, hashlib, json
from pathlib import Path
HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('case-name','input-freeze','arrival','phase'):p.add_argument('--'+name,required=True)
    p.add_argument('--strategy',default='wait',choices=('wait','global','local'))
    p.add_argument('--repeat',type=int,default=1,choices=(1,2,3))
    p.add_argument('--preload-gate');p.add_argument('--formal-manifest');p.add_argument('--formal-gates');p.add_argument('--formal-case-id')
    p.add_argument('--host-guard-dir',default='host-guard-cohort-03')
    args=p.parse_args()
    if args.arrival not in ('steady','burst') or args.phase not in ('cpu_preload','pilot','formal'):raise ValueError('Invalid phase or arrival')
    if (args.phase!='cpu_preload')!=bool(args.preload_gate):raise ValueError('Matching preload gate required for GPU case')
    formal=(args.formal_manifest,args.formal_gates,args.formal_case_id)
    if (args.phase=='formal' and not all(formal)) or (args.phase!='formal' and any(formal)):raise ValueError('Only formal requires complete formal bindings')
    files=dict(controller='e5_cohort_case_v5.py',input_freeze=args.input_freeze,profile=f'e5-candidate-profile-{args.arrival}-v1.json',
        build_manifest='build-e5-01/build-manifest.json',source_manifest='build-e5-01/source-manifest.json',
        runner='run_final_cohort_v1.ps1',worker='e5_app_worker_v3.py',role_checker='e5_role_audit_v3.py',native_checker='e5_native_audit_v3.py',
        formal_admission='e5_formal_admission_v1.py',restore_scheduler='e5_restore_schedule_v1.py')
    if args.preload_gate:files['preload_gate']=args.preload_gate
    if args.phase=='formal':files.update(formal_manifest=args.formal_manifest,formal_gates=args.formal_gates)
    bindings={}
    for key,name in files.items():
        path=(HERE/name).resolve(strict=True)
        if not path.is_relative_to(HERE):raise ValueError('Binding escaped E5')
        bindings[key]=dict(file=path.relative_to(HERE).as_posix(),sha256=sha(path))
    if bindings['controller']['sha256']!='137b2db5c83aff96f3c083a3a36530cd6b596f07b75cd37f59ebe8d0c5d0e2a3':raise ValueError('Final controller changed')
    if bindings['formal_admission']['sha256']!='76dd698b2d9362919789ffd96d056f4b6372415b3d063b4f296d330223e3140d':raise ValueError('Final admission changed')
    record=dict(schema='e5-explicit-launch-v1',case_name=args.case_name,phase=args.phase,strategy=args.strategy,arrival=args.arrival,repeat=args.repeat,
        host_guard_dir=args.host_guard_dir,bindings=bindings,creator_sha256=sha(__file__))
    if args.phase=='formal':record.update(formal_case_id=args.formal_case_id,execution_ledger='e5-formal-execution-ledger-01')
    out=HERE/(args.case_name+'-launch-v1.json')
    with out.open('x',encoding='utf-8') as f:json.dump(record,f,indent=2);f.write('\n')
    print(json.dumps(dict(path=str(out),sha256=sha(out))))
if __name__=='__main__':main()
