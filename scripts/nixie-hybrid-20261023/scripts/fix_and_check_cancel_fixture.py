from pathlib import Path
import os, subprocess
repo=Path('/home/biubiu/Nixie')
p=repo/'src/daemon/src/runtime/migration/execution.rs';t=p.read_text()
old='        let (cancel_tx, cancel_rx) = watch::channel(false);';assert t.count(old)==1
t=t.replace(old,'''        // Match production: true permits migration; false requests cancellation.
        let (cancel_tx, cancel_rx) = watch::channel(true);''')
old='            cancel_tx.send(true).unwrap();';assert t.count(old)==1
t=t.replace(old,'            cancel_tx.send(false).unwrap();')
p.write_text(t)
env=dict(os.environ,CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',LD_LIBRARY_PATH='/usr/lib/wsl/lib')
log=Path(__file__).parent.parent/'review/shm-worker-fixture-verification.log'
argv=['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixie','--bin','nixie','-j','2','shm_worker_','--','--nocapture']
with log.open('w') as handle:
    handle.write('CPU-only filtered tests: '+repr(argv)+'\n');handle.flush()
    result=subprocess.run(argv,cwd=repo,env=env,stdout=handle,stderr=subprocess.STDOUT,timeout=90)
print(log.read_text())
print('SOURCE_FROZEN_FILTERED_TEST_EXIT',result.returncode)
raise SystemExit(result.returncode)
