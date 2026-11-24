"""Create a fresh external input ledger before an E5 probe/calibration run."""
import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime,timezone

HERE=Path(__file__).resolve().parent
def sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024**2),b''):digest.update(chunk)
    return digest.hexdigest()
def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('profile','source-manifest','build-manifest','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--controller',type=Path,required=True)
    for name in ('worker','role-checker','native-checker'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--forward-library',type=Path,action='append',required=True)
    p.add_argument('--preload-gate',type=Path)
    args=p.parse_args()
    if args.output.exists():raise RuntimeError('Existing external freeze is preserved')
    build=load(args.build_manifest);source=load(args.source_manifest)
    if build['status']!='PASS' or build['source_manifest_sha256']!=sha(args.source_manifest):raise RuntimeError('Verified source/build binding required')
    repo=Path(source['source_root'])
    for name,record in source['files'].items():
        path=(repo/name).resolve()
        if not path.is_relative_to(repo.resolve()) or sha(path)!=record['sha256']:raise RuntimeError('Source identity changed: '+name)
    for name in ('nixie','libnixiesidecar.so'):
        if sha(repo/'target/release'/name)!=build['binary_sha256'][name]:raise RuntimeError('Binary identity changed: '+name)
    scripts=dict(worker=args.worker.resolve(),controller=args.controller.resolve(),role_checker=args.role_checker.resolve(),native_checker=args.native_checker.resolve())
    helpers={path.name:path for path in (HERE.parent/'nixie-wsl-completion-20261024/scripts').glob('*.py')}
    for name in ('bounded_e1_v3.py','e2_pressure_pilot_v3.py'):helpers[name]=HERE.parent/'nixie-e0-20261118'/name
    if not helpers:raise RuntimeError('Helper inventory empty')
    profile=load(args.profile)
    for refs in profile['native_references'].values():
        for role,ref in refs.items():
            approval=ref.get('audit_file','independent-native-audit-v1.json')
            if approval not in ('independent-native-audit-v1.json','independent-native-audit-v2.json'):raise RuntimeError('Unrecognized Native approval filename')
            report=Path(ref['root'])/approval
            if sha(report)!=ref['audit_sha256'] or load(report)['status']!='PASS':raise RuntimeError('Reference approval missing/changed: '+role)
    result=dict(schema='e5-cohort-input-freeze-v1',created_utc=datetime.now(timezone.utc).isoformat(),
                profile_sha256=sha(args.profile),script_sha256={name:sha(path) for name,path in scripts.items()},
                helper_sha256={name:sha(path) for name,path in helpers.items()},build_manifest_sha256=sha(args.build_manifest),
                source_manifest_sha256=sha(args.source_manifest),freeze_script_sha256=sha(__file__))
    equivalence=profile.get('native_A_equivalence')
    if equivalence:
        gate_path=Path(equivalence['path']);gate=load(gate_path)
        if sha(gate_path)!=equivalence['sha256'] or gate.get('status')!='PASS' or gate.get('candidate_worker_sha256')!=result['script_sha256']['worker']:
            raise RuntimeError('A numerical-reference equivalence gate missing/changed')
        result['native_A_equivalence_sha256']=sha(gate_path)
    libraries={str(path.resolve()):sha(path.resolve()) for path in args.forward_library}
    names={Path(path).name for path in libraries}
    if len(libraries)!=2 or not all(any(name.startswith(prefix) for name in names) for prefix in ('libcublas.so.12','libcublasLt.so.12')):
        raise RuntimeError('Exactly the two already-used cuBLAS 12 shared libraries are required')
    result['forward_library_sha256']=libraries
    if args.preload_gate:
        gate=load(args.preload_gate)
        if gate['status']!='PASS' or gate['profile_sha256']!=result['profile_sha256'] or gate['binary_sha256']!=build['binary_sha256']:raise RuntimeError('Matching CPU preload gate required')
        result['preload_gate_sha256']=sha(args.preload_gate)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(result,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(output=str(args.output),sha256=sha(args.output),helpers=len(helpers),preload_gate=bool(args.preload_gate))))

if __name__=='__main__':main()
