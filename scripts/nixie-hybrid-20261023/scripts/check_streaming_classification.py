import launcher as h
folder=h.ROOT/'builds'/(h.stamp()+'-streaming-classification')
env=h.ENV.copy();env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
rc,out=h.command(folder,'streaming-error-classification',['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixiesidecar','--lib','-j','2','checked_migration_tests'],env=env,timeout=60,required=False)
h.mirror(folder);print(out[-3000:],flush=True);raise SystemExit(rc)
