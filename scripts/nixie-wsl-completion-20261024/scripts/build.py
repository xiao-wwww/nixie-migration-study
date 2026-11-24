"""Compile and test the Hybrid source, preserving exact tracked and new source evidence."""
from pathlib import Path
import sys
import launcher as h

h.ROOT.mkdir(parents=True,exist_ok=True)
folder=h.ROOT/'builds'/h.stamp();folder.mkdir(parents=True)
h.command(folder,'source-diff',['git','diff','--no-ext-diff','HEAD'])
h.command(folder,'diff-check',['git','diff','--check'])
_,untracked=h.command(folder,'untracked-files',['git','ls-files','--others','--exclude-standard'])
source_hashes={}
for name in untracked.splitlines():
    source=h.REPO/name
    if source.suffix=='.rs':
        target=folder/'untracked-source'/name;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(source.read_bytes());source_hashes[name]=h.hashlib.sha256(source.read_bytes()).hexdigest()
env=h.ENV.copy()
for key in ('NIXIE_HYBRID_MAX_ACTIVE','NIXIE_HYBRID_TEST_FAIL_SYNC','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER'):
    env.pop(key,None)
env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
cargo='/home/biubiu/.cargo/bin/cargo'
checks=[('evidence-unit',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_evidence_checks.py','-v']),
        ('common-unit',[cargo,'test','--locked','-p','nixie_common','--lib','-j','2']),
        ('schedule-unit',[cargo,'test','--locked','-p','nixie','--bin','nixie','-j','2','runtime::schedule::']),
        ('migration-unit',[cargo,'test','--locked','-p','nixie','--bin','nixie','-j','2','runtime::migration::']),
        ('hostmem-budget-unit',[cargo,'test','--locked','-p','nixie','--bin','nixie','-j','2','hostmem_budget_tests']),
        ('submission-unit',[cargo,'test','--locked','-p','nixiesidecar','--lib','-j','2','submission_tests']),
        ('cublas-unit',[cargo,'test','--locked','-p','nixiesidecar','--lib','-j','2','intercept_cublas::tests']),
        ('cublas-evidence-unit',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_cublas_trace_validator.py','-v']),
        ('migration-sidecar-unit',[cargo,'test','--locked','-p','nixiesidecar','--lib','-j','2','checked_migration_tests']),
        ('all-evidence-unit',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_*.py','-v']),
        ('release',[cargo,'build','--release','--locked','-j','2'])]
for label,argv in checks:
    print('RUNNING '+label,flush=True)
    code,output=h.command(folder,label,argv,env=env,timeout=300,required=False)
    h.mirror(folder)
    if code:
        print(output[-8000:],flush=True);raise SystemExit(code)
current=h.hashlib.sha256(h.subprocess.check_output(['git','diff','--no-ext-diff','HEAD'],cwd=h.REPO)).hexdigest()
assert current==h.hashlib.sha256((folder/'source-diff.log').read_bytes()).hexdigest(),'Source changed during build'
for name,digest in source_hashes.items():assert h.hashlib.sha256((h.REPO/name).read_bytes()).hexdigest()==digest,'New source changed during build'
manifest=dict(argv=checks[-1][1],source_diff_sha256=current,untracked_source_sha256=source_hashes,
    env={key:env[key] for key in ('CUDARC_CUDA_VERSION','RUSTFLAGS','LD_LIBRARY_PATH')},
    binary_sha256={p.name:h.hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')})
h.save_json(h.ROOT/'build-manifest.json',manifest);h.save_json(folder/'build-manifest.json',manifest);h.mirror(folder)
print('BUILD_PASS '+str(folder),flush=True)
