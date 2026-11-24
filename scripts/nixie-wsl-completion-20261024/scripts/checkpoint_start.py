"""Preserve prior tested binaries/source and validate immutable evidence before edits."""
import hashlib,json,shutil,subprocess
from pathlib import Path
import launcher as h

def digest_file(p):
    v=hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda:f.read(4*1024*1024),b''):v.update(block)
    return v.hexdigest()

h.ROOT.mkdir(parents=True,exist_ok=True)
d=h.ROOT/'inventory';d.mkdir(exist_ok=True)
prior=h.MIRROR.parent/'nixie-cublas-20261024'
receipt=json.loads((h.MIRROR.parent/'nixie-cublas-20261024-seal.json').read_text())
z=h.MIRROR.parent/'nixie-cublas-20261024-evidence.zip'
digest=digest_file(z)
assert digest==receipt['sha256']
shutil.copytree(prior/'source-final',d/'previous-tested-source',dirs_exist_ok=True)
for f in ['nixie','libnixiesidecar.so']:
    src=h.REPO/'target/release'/f
    target=d/'previous-tested-binaries'/f;target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(src,target)
    assert digest_file(src)==json.loads((prior/'source-final/build-manifest.json').read_text())['binary_sha256'][f]
h.save_json(d/'provenance.json',dict(prior_zip=str(z),sha256=digest,prior_unchanged=True,
    old_source='Previous sealed source-final; before new diagnostic instrumentation',
    copies_are_evidence_not_runtime=True))
h.command(d,'repo-readme',['cat','README.md'])
h.command(d,'gpu-query',['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=name,uuid,memory.total,memory.free,driver_version','--format=csv'])
h.command(d,'disk',['df','-h','/home/biubiu','/dev/shm',str(h.MIRROR)])
h.mirror(d)
print('START_CHECKPOINT_VERIFIED',flush=True)
