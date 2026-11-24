"""Create a fresh external input ledger before an E5 probe/calibration run."""
import argparse
import hashlib
import ctypes
import mmap
import os
import stat
import time
import json
from pathlib import Path
from datetime import datetime,timezone

HERE=Path(__file__).resolve().parent
DIRECT_HASH_PATHS=frozenset((
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublas.so.12',
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublasLt.so.12'))
DIRECT_HASH_RECEIPTS=[]

def file_identity(info):
    return dict(device=info.st_dev,inode=info.st_ino,size=info.st_size,
                mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns)

def direct_sha256(path,chunk_bytes=4*1024*1024,alignment=4096):
    """Return digest and actual I/O receipt; require stable regular-file identity."""
    if not hasattr(os,'O_DIRECT') or not hasattr(os,'preadv'):
        raise RuntimeError('Linux O_DIRECT and preadv are required; no cached fallback')
    if chunk_bytes<=0 or alignment<=0 or chunk_bytes%alignment:
        raise ValueError('Positive aligned chunk size required')
    path=Path(path).resolve(strict=True)
    if not path.is_absolute():raise ValueError('Absolute existing path required')
    begin=time.monotonic_ns();fd=os.open(path,os.O_RDONLY|os.O_DIRECT|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):raise ValueError('Regular file required')
        digest=hashlib.sha256();offset=0;calls=0;short_reads=[]
        with mmap.mmap(-1,chunk_bytes,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,
                       prot=mmap.PROT_READ|mmap.PROT_WRITE) as storage:
            address=ctypes.addressof(ctypes.c_char.from_buffer(storage))
            if address%alignment:raise RuntimeError('Anonymous buffer is not sufficiently aligned')
            view=memoryview(storage)
            try:
                while offset<before.st_size:
                    if offset%alignment:raise RuntimeError('Unaligned nonfinal short read; no fallback')
                    while True:
                        try:count=os.preadv(fd,[view],offset);break
                        except InterruptedError:continue
                    calls+=1
                    if count<=0 or count>before.st_size-offset:
                        raise RuntimeError('Unexpected EOF or size change during direct read')
                    part=view[:count]
                    try:digest.update(part)
                    finally:part.release()
                    if count<chunk_bytes:short_reads.append(dict(offset=offset,bytes=count,ends_at_expected_EOF=offset+count==before.st_size))
                    offset+=count
            finally:view.release()
        after=os.fstat(fd);pathname=os.stat(path)
        if file_identity(before)!=file_identity(after) or file_identity(after)!=file_identity(pathname):
            raise RuntimeError('File generation/size/timestamps changed during direct verification')
        return digest.hexdigest(),dict(path=str(path),io_mode='O_RDONLY|O_DIRECT|O_CLOEXEC + preadv',
            cached_read_fallback=False,chunk_bytes=chunk_bytes,alignment_bytes=alignment,buffer_address_mod_alignment=address%alignment,
            bytes_read=offset,preadv_calls=calls,short_reads=short_reads,identity_before=file_identity(before),identity_after=file_identity(after),
            begin_ns=begin,end_ns=time.monotonic_ns())
    finally:os.close(fd)

def sha(path):
    canonical=str(Path(path).resolve(strict=True))
    if canonical in DIRECT_HASH_PATHS:
        digest,receipt=direct_sha256(canonical)
        DIRECT_HASH_RECEIPTS.append(dict(receipt,sha256=digest))
        return digest
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024**2),b''):digest.update(chunk)
    return digest.hexdigest()
def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('profile','source-manifest','build-manifest','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--controller',type=Path,required=True)
    p.add_argument('--extra-script',action='append',default=[],help='Explicit additional immutable runtime dependency: key=path')
    p.add_argument('--formal-manifest',type=Path)
    p.add_argument('--formal-gates',type=Path)
    p.add_argument('--formal-case-id')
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
    for binding in args.extra_script:
        key,separator,path=binding.partition('=')
        if not separator or key not in ('formal_admission','restore_scheduler') or key in scripts:
            raise RuntimeError('Unknown or duplicate additional script binding')
        scripts[key]=Path(path).resolve(strict=True)
    helpers={path.name:path for path in (HERE.parent/'nixie-wsl-completion-20261024/scripts').glob('*.py')}
    for name in ('bounded_e1_v3.py','e2_pressure_pilot_v3.py'):helpers[name]=HERE.parent/'nixie-e0-20261118'/name
    if not helpers:raise RuntimeError('Helper inventory empty')
    profile=load(args.profile)
    for refs in profile['native_references'].values():
        for role,ref in refs.items():
            approval=ref.get('audit_file','independent-native-audit-v1.json')
            if approval not in ('independent-native-audit-v1.json','independent-native-audit-v2.json','independent-native-audit-v3.json'):raise RuntimeError('Unrecognized Native approval filename')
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
    if set(libraries)!=set(DIRECT_HASH_PATHS):raise RuntimeError('Exact direct-I/O library whitelist differs')
    names={Path(path).name for path in libraries}
    if len(libraries)!=2 or not all(any(name.startswith(prefix) for name in names) for prefix in ('libcublas.so.12','libcublasLt.so.12')):
        raise RuntimeError('Exactly the two already-used cuBLAS 12 shared libraries are required')
    result['forward_library_sha256']=libraries
    result['forward_hash_io_receipts']=list(DIRECT_HASH_RECEIPTS)
    if args.preload_gate:
        gate=load(args.preload_gate)
        if gate['status']!='PASS' or gate['profile_sha256']!=result['profile_sha256'] or gate['binary_sha256']!=build['binary_sha256']:raise RuntimeError('Matching CPU preload gate required')
        result['preload_gate_sha256']=sha(args.preload_gate)
    formal_values=(args.formal_manifest,args.formal_gates,args.formal_case_id)
    if any(formal_values):
        if not all(formal_values):raise RuntimeError('Complete formal external bindings required')
        manifest=load(args.formal_manifest);gates=load(args.formal_gates)
        if manifest.get('schema')!='e5-formal-batch-v1' or manifest.get('status')!='FROZEN_FORMAL_INPUTS' or manifest.get('formal_launch_authorized') is not True:
            raise RuntimeError('Only the final authorized formal manifest may be bound')
        cases=manifest.get('cases',[])
        if len(cases)!=18 or len({row['case_id'] for row in cases})!=18 or sum(row['case_id']==args.formal_case_id for row in cases)!=1:
            raise RuntimeError('Exact membership in the original 18 formal cells required')
        raw_checker=gates['raw_validation_receipt']['checker_sha256']
        if not isinstance(raw_checker,str) or len(raw_checker)!=64 or any(c not in '0123456789abcdef' for c in raw_checker):
            raise RuntimeError('Formal raw validation checker SHA is invalid')
        if raw_checker!=manifest['external_bindings']['raw_validation_checker_sha256']:
            raise RuntimeError('Formal raw validation authority differs')
        result.update(formal_manifest_sha256=sha(args.formal_manifest),formal_gates_sha256=sha(args.formal_gates),
                      formal_case_id=args.formal_case_id,formal_raw_adapter_sha256=raw_checker)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(result,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(output=str(args.output),sha256=sha(args.output),helpers=len(helpers),preload_gate=bool(args.preload_gate))))

if __name__=='__main__':main()
