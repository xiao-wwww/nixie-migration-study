"""Build and run CPU regressions in the isolated tree; never invokes a GPU worker."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

HERE=Path(__file__).resolve().parent
REPO=Path('/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01')
ORIGINAL=Path('/home/biubiu/Nixie')

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def run(name):
    output=HERE/name
    output.mkdir()
    manifest_path=HERE/'core-bounded-source-review/source-manifest.json'
    source=json.loads(manifest_path.read_text())
    source_hash=sha(manifest_path)
    for relative,record in source['files'].items():
        assert sha(REPO/relative)==record['sha256'], relative
    original_binaries={n:sha(ORIGINAL/'target/release'/n) for n in ('nixie','libnixiesidecar.so')}
    original_diff=subprocess.check_output(['git','diff','--binary'],cwd=ORIGINAL)
    original_diff_sha=hashlib.sha256(original_diff).hexdigest()
    env=dict(os.environ,CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',LD_LIBRARY_PATH='/usr/lib/wsl/lib')
    result=dict(status='BUILDING',source_root=str(REPO),source_manifest_sha256=source_hash,
                source_files=source['files'],original_binary_sha256=original_binaries,
                original_diff_sha256=original_diff_sha,steps=[])
    def save():
        (output/'build-manifest.json').write_text(json.dumps(result,indent=2)+'\n')
    def step(label,argv):
        started=time.monotonic()
        print('BUILD_STEP_START',label,flush=True)
        with (output/(label+'.log')).open('x') as log:
            proc=subprocess.run(argv,cwd=REPO,env=env,stdout=log,stderr=subprocess.STDOUT)
        result['steps'].append(dict(label=label,argv=argv,exit_code=proc.returncode,
                                  elapsed_seconds=time.monotonic()-started,log_sha256=sha(output/(label+'.log'))))
        save()
        print('BUILD_STEP_RESULT',label,proc.returncode,flush=True)
        if proc.returncode:raise RuntimeError(label+' failed; inspect immutable log')
        if label.endswith('-tests'):
            passed=[int(v) for v in re.findall(r'test result: ok\. (\d+) passed;', (output/(label+'.log')).read_text())]
            assert sum(passed)>0, label+' matched no tests'
            result['steps'][-1]['passed_tests']=sum(passed)
            save()
    save()
    try:
        if not (REPO/'target').exists():
            step('copy-cache',['cp','-a','--reflink=auto',str(ORIGINAL/'target'),str(REPO/'target')])
        cargo='/home/biubiu/.cargo/bin/cargo'
        step('release-build',[cargo,'build','--release','--locked','--offline','-j','2'])
        for label,package,selection in [('schedule-tests','nixie','runtime::schedule::'),
             ('sidecar-gate-tests','nixiesidecar','submission_tests'),
             ('checked-migration-tests','nixiesidecar','checked_migration_tests'),
             ('shm-buffer-tests','nixie_common','shm_buffer::tests')]:
            step(label,[cargo,'test','--release','--locked','--offline','-j','2','-p',package,selection,'--','--test-threads=1'])
        for relative,record in source['files'].items():
            assert sha(REPO/relative)==record['sha256'], 'Source changed during build: '+relative
        assert sha(manifest_path)==source_hash, 'Source declaration changed during build'
        assert {n:sha(ORIGINAL/'target/release'/n) for n in original_binaries}==original_binaries
        assert hashlib.sha256(subprocess.check_output(['git','diff','--binary'],cwd=ORIGINAL)).hexdigest()==original_diff_sha
        result.update(status='PASS',binary_sha256={n:sha(REPO/'target/release'/n) for n in original_binaries},
                      original_tree_and_binary_verification='PASS',gpu_validation='NOT_YET_RUN')
    except Exception as exc:
        result.update(status='FAIL',error=repr(exc))
        raise
    finally:
        save()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('attempt_name')
    value=parser.parse_args().attempt_name
    assert value.startswith('build-bounded-') and all(c.isalnum() or c=='-' for c in value)
    run(value)
