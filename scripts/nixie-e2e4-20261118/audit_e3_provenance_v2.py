"""Supplement the frozen E3 protocol checker with loaded-library and exit-barrier evidence."""
import argparse
import hashlib
import json
from pathlib import Path

def load(path):return json.loads(path.read_text(encoding='utf-8-sig'))
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def run(batch):
    batch=Path(batch).resolve();manifest=load(batch/'design.json');build=load(batch.parent/'build-bounded-01/build-manifest.json')
    errors=[];records=[]
    def require(ok,message):
        if not ok:errors.append(message)
    for name,digest in manifest['frozen_files'].items():
        require(sha(batch.parent/name)==digest,'Frozen input changed: '+name)
    expected_lib=build['source_root']+'/target/release/libnixiesidecar.so'
    expected_daemon=build['source_root']+'/target/release/nixie'
    for case in manifest['cases']:
        root=(batch/case['root']).resolve();prefix=case['case_id']+': '
        completion=load(root/'completion.json');design=load(root/'design.json')
        ready=load(root/'ready-identities.json');barrier=load(root/'exit-barrier.json');release=load(root/'release-workers.json')
        require(load(root/'build-manifest.json')==build and design['build_manifest_sha256']==sha(batch.parent/'build-bounded-01/build-manifest.json'),prefix+'Build snapshot mismatch')
        require(load(root/'source-manifest.json')==load(batch.parent/'core-bounded-source-review/source-manifest.json') and design['source_manifest_sha256']==sha(batch.parent/'core-bounded-source-review/source-manifest.json'),prefix+'Source snapshot mismatch')
        require(completion['status']=='PASS' and completion['cleanup']['status']=='PASS',prefix+'Execution/cleanup not PASS')
        require(release['session_id']==design['session_id'] and release['roles']==['A','B'],prefix+'Exit release identity mismatch')
        require(barrier['status']=='PASS' and barrier['certified_ns']<=release['monotonic_ns'],prefix+'Barrier not certified before release')
        commands=[json.loads(s) for s in (root/'launch-commands.jsonl').read_text().splitlines()]
        require(len(commands)==2 and {x['role'] for x in commands}=={'A','B'},prefix+'Worker launches not exact')
        require(all(x['argv'][0]==expected_daemon for x in commands),prefix+'Worker launcher not isolated binary')
        for role in ('A','B'):
            info=load(root/role/'ready.json');finish=load(root/role/'finish-ready.json');result=load(root/role/'result.json')
            require(all(info['bindings'][name]['path']==expected_lib for name in ('cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize')),prefix+role+' Loaded interception library mismatch')
            require(sha(root/role/'finish-ready.json')==barrier['roles'][role]['finish_ready_sha256'],prefix+role+' Finish marker digest mismatch')
            require(all(finish[k]==info[k] for k in ('pid','starttime_ticks','allocations','role','seed')),prefix+role+' Finish identity/allocation changed')
            require(finish['allocation_release_authorized'] is False and finish['status']=='PASS',prefix+role+' Premature release')
            require(finish['monotonic_ns']<=barrier['certified_ns']<=release['monotonic_ns']<=result['completed_ns'],prefix+role+' Exit ordering mismatch')
            require(result['status']=='PASS' and completion['exit_codes'][role]==0 and result['freed_bytes']==sum(a['bytes'] for a in info['allocations']),prefix+role+' Actual successful exit/free missing')
            ownership=barrier['roles'][role]['ownership']
            require(ownership['status']=='owned-live' and ownership['identity']['pid']==info['pid'] and ownership['identity']['starttime_ticks']==info['starttime_ticks'],prefix+role+' Live ownership barrier mismatch')
        records.append(dict(case_id=case['case_id'],loaded_interceptor=expected_lib,
            exit_barrier_sha256=sha(root/'exit-barrier.json'),release_sha256=sha(root/'release-workers.json'),
            completion_sha256=sha(root/'completion.json')))
    result=dict(schema='e3-loaded-code-and-exit-provenance-v2-json-snapshot-values',status='FAIL' if errors else 'PASS',errors=errors,
                planned_cases=len(manifest['cases']),audited_cases=len(records),cases=records,
                manifest_sha256=sha(batch/'design.json'),auditor_sha256=sha(Path(__file__)),
                scope='v1 incorrectly compared JSON reserialization byte hashes; v2 compares every JSON value plus original artifact hashes declared before execution. Supplementary provenance and completed worker lifecycle only; the frozen independent checker determines migration/progress correctness.')
    output=batch/'loaded-code-and-exit-audit-v2.json'
    assert not output.exists(), 'Do not overwrite an audit'
    output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=result['status'],audited_cases=len(records),errors=errors),indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('batch',type=Path);run(parser.parse_args().batch)
