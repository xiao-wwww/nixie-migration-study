"""Record source before final build; verify and snapshot exact CPU-qualified outputs."""
import argparse, hashlib, json, shutil, subprocess
from pathlib import Path
HERE=Path(__file__).resolve().parent
REPO=Path('/home/biubiu/nixie-experiments/e5-isolated-source-20261118-01')
BASE=Path('/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01')
ORIGINAL=Path('/home/biubiu/Nixie')
OUT=HERE/'build-e5-01'
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def git(repo,*args):return subprocess.check_output(['git','-C',str(repo),*args])
def names(repo):return sorted(x.decode() for x in git(repo,'ls-files','--cached','--others','--exclude-standard','-z').split(b'\0') if x)
def files(repo):return {n:dict(sha256=sha(repo/n),bytes=(repo/n).stat().st_size) for n in names(repo)}
def save(path,value):
    with path.open('x') as f:json.dump(value,f,indent=2);f.write('\n')
def source_manifest():return dict(source_root=str(REPO),head=git(REPO,'rev-parse','HEAD').decode().strip(),files=files(REPO),
                                 diff_sha256=hashlib.sha256(git(REPO,'diff','--binary')).hexdigest())
def verify_prior():
    inherited=json.loads((HERE/'inherited-source-manifest.json').read_text())
    assert files(BASE)==inherited['files'],'Inherited E3/E4 source changed'
    assert {n:sha(BASE/'target/release'/n) for n in inherited['source_binary_sha256']}==inherited['source_binary_sha256']
    old=json.loads((HERE.parent/'nixie-e2e4-20261118/build-bounded-01/build-manifest.json').read_text())
    assert hashlib.sha256(git(ORIGINAL,'diff','--binary')).hexdigest()==old['original_diff_sha256']
    assert {n:sha(ORIGINAL/'target/release'/n) for n in old['original_binary_sha256']}==old['original_binary_sha256']
    return dict(original_binary_sha256=old['original_binary_sha256'],original_diff_sha256=old['original_diff_sha256'],
                inherited_binary_sha256=inherited['source_binary_sha256'],inherited_source_files_verified=len(inherited['files']),
                scope='Original tracked unstaged git diff and two binaries; original untracked files are outside this comparison. All inherited E3/E4 git-listed tracked/nonignored files and two binaries verified.')
def main():
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['prepare','finish']);a=p.parse_args()
    if a.phase=='prepare':
        OUT.mkdir();manifest=source_manifest();prior=verify_prior()
        save(OUT/'source-manifest.json',manifest);save(OUT/'prior-trees-verification.json',prior)
        for name,record in manifest['files'].items():
            dest=OUT/'source'/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(REPO/name,dest)
            assert sha(dest)==record['sha256']
        (OUT/'source.diff').write_bytes(git(REPO,'diff','--binary'))
        print(json.dumps(dict(status='SOURCE_SNAPSHOTTED',files=len(manifest['files']))))
    else:
        source=json.loads((OUT/'source-manifest.json').read_text());assert source_manifest()==source,'Source changed during final test/build'
        prior=verify_prior();assert prior==json.loads((OUT/'prior-trees-verification.json').read_text())
        testpath=HERE/'cpu-tests-03/result.json';tests=json.loads(testpath.read_text());assert tests['status']=='PASS'
        assert tests['steps'][-1]['name']=='final_release_build' and tests['steps'][-1]['status']=='PASS'
        binaries={n:sha(REPO/'target/release'/n) for n in ('nixie','libnixiesidecar.so')}
        (OUT/'binaries').mkdir()
        for name,digest in binaries.items():
            shutil.copy2(REPO/'target/release'/name,OUT/'binaries'/name);assert sha(OUT/'binaries'/name)==digest
        result=dict(status='PASS',schema='e5-build-v1',source_root=str(REPO),source_manifest_sha256=sha(OUT/'source-manifest.json'),
                    source_files=source['files'],source_diff_sha256=source['diff_sha256'],binary_sha256=binaries,
                    original_binary_sha256=prior['original_binary_sha256'],original_diff_sha256=prior['original_diff_sha256'],
                    prior_trees_verification=prior,steps=tests['steps'],cpu_tests_result_sha256=sha(testpath),
                    passed_cpu_tests=sum(s['passed_tests'] for s in tests['steps']),
                    snapshot_source='source/',snapshot_binaries='binaries/',gpu_validation='NOT_YET_RUN',
                    scope='Default-off E5 core CPU-qualified build; real Torch ownership/API/CPU-preload/GPU correctness and managed-budget calibration remain required.')
        save(OUT/'build-manifest.json',result);print(json.dumps(dict(status='PASS',manifest=str(OUT/'build-manifest.json'),binary_sha256=binaries,tests=result['passed_cpu_tests'])))
if __name__=='__main__':main()
