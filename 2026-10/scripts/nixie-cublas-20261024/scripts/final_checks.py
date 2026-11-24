"""After GPU cohorts finish: regressions, final source snapshot and idle restoration."""
import json,shutil,sys,hashlib,subprocess
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import probe

def sha(p):
    v=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):v.update(b)
    return v.hexdigest()

if __name__=='__main__':
    try:
        hybrid.start(512,True)
        _,r=probe(script='cublas_negative_fixture.py',extra=['--case','foreign_context'])
        assert r['status']=='PASS' and r['call_validation']['status']=='PASS'
        hybrid.start(None,False,False)
        hybrid.case('v4-flags-off-pointwise-regression',cap=None,hybrid=False,tasks=(1,2),iterations=40,wss=12,mode='correctness')
        hybrid.start(288,True)
        hybrid.case('v4-migration-pointwise-regression',iterations=250,require_migration=True)
    finally:hybrid.start(None,False,False)
    d=h.ROOT/'source-final';d.mkdir(exist_ok=True)
    h.command(d,'git-head',['git','rev-parse','HEAD'])
    h.command(d,'git-status',['git','status','--short'])
    h.command(d,'git-diff',['git','diff','--no-ext-diff','--binary','HEAD'])
    h.command(d,'git-diff-check',['git','diff','--check'])
    manifest=json.loads((h.ROOT/'build-manifest.json').read_text())
    assert manifest['source_diff_sha256']==sha(d/'git-diff.log')
    for name,expected in manifest['untracked_source_sha256'].items():assert sha(h.REPO/name)==expected
    for name,expected in manifest['binary_sha256'].items():assert sha(h.REPO/'target/release'/name)==expected
    names=subprocess.check_output(['git','diff','--name-only','HEAD'],cwd=h.REPO,text=True).splitlines()+list(manifest['untracked_source_sha256'])
    for name in names:
        p=h.REPO/name
        if p.is_file():target=d/'files'/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
    for name in manifest['binary_sha256']:shutil.copy2(h.REPO/'target/release'/name,d/name)
    shutil.copy2(h.ROOT/'build-manifest.json',d/'build-manifest.json')
    base=Path('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages')
    libs=[base/'torch/lib/libtorch_cuda.so',base/'torch/lib/libtorch_cpu.so',*list((base/'nvidia/cublas/lib').glob('*.so.12'))]
    h.save_json(d/'linked-libraries.json',{str(p):dict(bytes=p.stat().st_size,sha256=sha(p)) for p in libs})
    h.mirror(d)
    f=h.ROOT/'final-state';f.mkdir(exist_ok=True)
    h.command(f,'cpu-evidence-tests',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_*.py','-v'],timeout=60)
    _,clients=h.command(f,'processes',[h.NIXIE,'status','process','--json']);assert json.loads(clients)==[]
    h.command(f,'status',[h.NIXIE,'status','-v']);live=h.daemons();assert len(live)==1;h.check_shm(live[0])
    h.save_json(f/'state.json',dict(status='PASS',registered_clients=[],daemon_pid=live[0],resources=h.resources(),
        config=json.loads((h.ROOT/'current-daemon.json').read_text()),source_and_binary_match_tested_build=True))
    h.mirror(f)
    print('FINAL_CHECKS_PASS',flush=True)
