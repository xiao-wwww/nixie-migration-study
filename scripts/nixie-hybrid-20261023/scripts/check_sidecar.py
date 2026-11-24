import launcher as h
folder=h.ROOT/'builds'/(h.stamp()+'-sidecar-isolated')
env=h.ENV.copy();env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
rc,out=h.command(folder,'submission-unit',['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixiesidecar','--lib','-j','2','submission_tests'],env=env,timeout=300,required=False)
h.mirror(folder);print(out[-10000:],flush=True);raise SystemExit(rc)
