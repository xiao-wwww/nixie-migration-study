"""Selected CPU regressions and final release rebuild; never starts GPU clients."""
import argparse, hashlib, json, os, re, subprocess, time
from pathlib import Path
HERE=Path(__file__).resolve().parent
REPO=Path('/home/biubiu/nixie-experiments/e5-isolated-source-20261118-01')
BASE=Path('/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01')
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
    p=argparse.ArgumentParser();p.add_argument('attempt');a=p.parse_args()
    if not re.fullmatch(r'cpu-tests-[0-9]+',a.attempt):raise ValueError('new cpu-tests-NN attempt required')
    out=HERE/a.attempt;out.mkdir()
    old={n:sha(BASE/'target/release'/n) for n in ('nixie','libnixiesidecar.so')}
    env=dict(os.environ,CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',LD_LIBRARY_PATH='/usr/lib/wsl/lib')
    cargo='/home/biubiu/.cargo/bin/cargo';steps=[];ok=True
    tests=[('cohort_common','nixie_common','cohort::tests'),('cohort_allocation','nixiesidecar','cohort_alloc::tests'),
           ('scheduler','nixie','runtime::schedule::'),('submission_gate','nixiesidecar','submission_tests'),
           ('checked_migration','nixiesidecar','checked_migration_tests'),('shm_buffer','nixie_common','shm_buffer::tests')]
    commands=[(name,[cargo,'test','--release','--offline','--locked','-j','2','-p',package,selector,'--','--nocapture'],True)
              for name,package,selector in tests]
    commands.append(('final_release_build',[cargo,'build','--release','--offline','--locked','-j','2'],False))
    for name,argv,is_test in commands:
        print('CPU_STEP_START',name,flush=True);start=time.monotonic();log=out/(name+'.log')
        with log.open('x') as stream:proc=subprocess.run(argv,cwd=REPO,env=env,stdout=stream,stderr=subprocess.STDOUT)
        text=log.read_text();count=sum(int(x) for x in re.findall(r'test result: ok\. (\d+) passed;',text))
        passed=proc.returncode==0 and (not is_test or count>0)
        steps.append(dict(name=name,argv=argv,exit_code=proc.returncode,passed_tests=count,status='PASS' if passed else 'FAIL',
                          elapsed_seconds=time.monotonic()-start,log_sha256=sha(log)))
        print('CPU_STEP_RESULT',name,steps[-1]['status'],'tests',count,flush=True)
        if not passed:ok=False;break
    unchanged=old=={n:sha(BASE/'target/release'/n) for n in old}
    result=dict(status='PASS' if ok and unchanged else 'FAIL',steps=steps,inherited_binary_unchanged=unchanged,
                scope='Pure CPU selected test functions plus final release rebuild; no daemon/worker/GPU workload executed')
    (out/'result.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2),flush=True)
    raise SystemExit(0 if result['status']=='PASS' else 1)
if __name__=='__main__':main()
