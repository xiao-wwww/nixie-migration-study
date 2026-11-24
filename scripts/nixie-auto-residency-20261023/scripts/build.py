"""Record and build the automatic admission experiment, without daemon mutation."""
import sys
from pathlib import Path

import launcher as h

h.ROOT=Path('/home/biubiu/nixie-experiments/auto-residency-20261023')
h.MIRROR=Path(__file__).resolve().parent.parent
folder=h.ROOT/'builds'/h.stamp()
folder.mkdir(parents=True)
h.command(folder,'source-diff',['git','diff','--no-ext-diff','HEAD'])
h.command(folder,'diff-check',['git','diff','--check'])
env=h.ENV.copy();env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
checks=[('common-unit',['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixie_common','--lib','-j','2']),
        ('cancel-unit',['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixie','--bin','nixie','-j','2','cancelled_source_is_never_backend_ready_data']),
        ('schedule-unit',['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixie','--bin','nixie','-j','2','runtime::schedule::']),
        ('release',['/home/biubiu/.cargo/bin/cargo','build','--release','--locked','-j','2'])]
for label,argv in checks:
    print('RUNNING '+label,flush=True)
    rc,text=h.command(folder,label,argv,env=env,timeout=300,required=False)
    h.mirror(folder)
    if rc:
        print(text[-7000:],flush=True);raise SystemExit(rc)
rc,untracked=h.command(folder,'untracked-files',['git','ls-files','--others','--exclude-standard'])
untracked_hashes={}
for name in untracked.splitlines():
    source=h.REPO/name
    if source.suffix=='.rs':
        target=folder/'untracked-source'/name;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(source.read_bytes())
        untracked_hashes[name]=h.hashlib.sha256(source.read_bytes()).hexdigest()
manifest=dict(argv=checks[-1][1],source_diff_sha256=h.hashlib.sha256((folder/'source-diff.log').read_bytes()).hexdigest(),
    untracked_source_sha256=untracked_hashes,
    env={k:env[k] for k in ('CUDARC_CUDA_VERSION','RUSTFLAGS','LD_LIBRARY_PATH')},
    binary_sha256={p.name:h.hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')})
h.save_json(h.ROOT/'build-manifest.json',manifest)
h.save_json(folder/'build-manifest.json',manifest)
h.mirror(folder)
print('BUILD_PASS '+str(folder),flush=True)
