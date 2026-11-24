"""Rebuild without altering the daemon; each attempt is retained."""
from launcher import *

folder=ROOT/'builds'/stamp()
folder.mkdir(parents=True)
command(folder,'source-diff',['git','diff','--no-ext-diff','HEAD'])
command(folder,'diff-check',['git','diff','--check'])
env=ENV.copy()
env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
argv=['/home/biubiu/.cargo/bin/cargo','build','--release','--locked','-j','2']
print('BUILD_LOG='+str(folder/'release-build.log'),flush=True)
rc,output=command(folder,'release-build',argv,timeout=300,required=False,env=env)
manifest=dict(timestamp_ns=time.time_ns(),argv=argv,exit_code=rc,
              env={k:env[k] for k in ('CUDARC_CUDA_VERSION','RUSTFLAGS','LD_LIBRARY_PATH')},
              source_diff_sha256=hashlib.sha256((folder/'source-diff.log').read_bytes()).hexdigest())
if rc==0:
    manifest['binary_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in (Path(NIXIE),REPO/'target/release/libnixiesidecar.so')}
    save_json(ROOT/'build-manifest.json',manifest)
save_json(folder/'build-manifest.json',manifest)
mirror(folder)
print('BUILD_RESULT='+json.dumps(manifest),flush=True)
if rc:print(output[-6000:],flush=True)
raise SystemExit(rc)
