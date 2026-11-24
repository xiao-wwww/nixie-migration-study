"""Read-only git archive of fixed upstream HEAD; separate target, no daemon launch."""
import io,os,subprocess,tarfile
from pathlib import Path
import launcher as h

if __name__=='__main__':
    folder=h.ROOT/'baseline-original';folder.mkdir(exist_ok=True)
    checkout=folder/'checkout'
    if checkout.exists():raise RuntimeError('Refusing to overwrite existing baseline checkout')
    checkout.mkdir()
    archive=subprocess.check_output(['git','archive','HEAD'],cwd=h.REPO)
    (folder/'source.tar').write_bytes(archive)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        for m in tf.getmembers():
            assert (checkout/m.name).resolve().is_relative_to(checkout.resolve())
            assert not (m.issym() or m.islnk())
        tf.extractall(checkout)
    env=h.ENV.copy();env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',CARGO_TARGET_DIR=str(folder/'target'))
    argv=['/home/biubiu/.cargo/bin/cargo','build','--release','--locked','--offline','-j','2','--manifest-path',str(checkout/'Cargo.toml')]
    rc,_=h.command(folder,'build',argv,timeout=600,env=env,required=False)
    h.save_json(folder/'result.json',dict(status='BUILD_PASS' if rc==0 else 'BUILD_FAIL',exit_code=rc,
        commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=h.REPO,text=True).strip(),
        source_archive_sha256=h.hashlib.sha256(archive).hexdigest(),no_portability_patches=True,no_gpu_or_daemon_started=True))
    # target cache is excluded from delivery. Source archive and complete compiler log are retained.
    for p in folder.iterdir():
        if p.is_file():
            target=h.MIRROR/'baseline-original'/p.name;target.parent.mkdir(exist_ok=True);target.write_bytes(p.read_bytes())
    print('ORIGINAL_BUILD_EXIT='+str(rc),flush=True)
