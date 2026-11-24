"""CPU-only E5 compile attempt; distinct cache and immutable attempt logs."""
import argparse,hashlib,json,os,subprocess,time
from pathlib import Path
HERE=Path(__file__).resolve().parent
REPO=Path('/home/biubiu/nixie-experiments/e5-isolated-source-20261118-01')
BASE=Path('/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01')
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
    parser=argparse.ArgumentParser();parser.add_argument('attempt');args=parser.parse_args()
    if not args.attempt.startswith('compile-') or not all(c.isalnum() or c=='-' for c in args.attempt):raise ValueError('New compile-* attempt name required')
    out=HERE/args.attempt;out.mkdir()
    binaries={n:sha(BASE/'target/release'/n) for n in ('nixie','libnixiesidecar.so')}
    steps=[]
    env=dict(os.environ,CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',LD_LIBRARY_PATH='/usr/lib/wsl/lib')
    def step(label,argv):
        print('CPU_STEP_START',label,flush=True);started=time.monotonic()
        with (out/(label+'.log')).open('x') as stream:
            proc=subprocess.run(argv,cwd=REPO,env=env,stdout=stream,stderr=subprocess.STDOUT)
        steps.append(dict(label=label,argv=argv,exit_code=proc.returncode,elapsed_seconds=time.monotonic()-started,log_sha256=sha(out/(label+'.log'))))
        print('CPU_STEP_RESULT',label,proc.returncode,flush=True)
        return proc.returncode
    if not (REPO/'target').exists():
        if step('copy-isolated-cache',['cp','-a','--reflink=auto',str(BASE/'target'),str(REPO/'target')]):raise RuntimeError('Cache copy failed')
    code=step('release-build',['/home/biubiu/.cargo/bin/cargo','build','--release','--offline','-j','2'])
    unchanged={n:sha(BASE/'target/release'/n) for n in binaries}==binaries
    result=dict(status='PASS' if code==0 and unchanged else 'FAIL',steps=steps,inherited_binary_unchanged=unchanged,scope='Compile only; no daemon, GPU call or worker launched; not final build provenance')
    (out/'result.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
    raise SystemExit(0 if result['status']=='PASS' else 1)
if __name__=='__main__':main()
