"""Default-policy regression, sampling pilots, and logical-cap capability tests."""
from launcher import *

def checked(*args,**kwargs):
    path,result=run_case(*args,**kwargs)
    if result['status']!='PASS':raise RuntimeError('Validation failed: '+str(path))
    return path,result

ROOT.mkdir(parents=True,exist_ok=True)
tests=ROOT/'tests'/stamp()
build_env=ENV.copy()
build_env.update(CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib')
command(tests,'empty-migration-unit-test',['/home/biubiu/.cargo/bin/cargo','test','--locked',
        '-p','nixie','--bin','nixie','-j','2','empty_task_detection_includes_gpu_and_every_backend_direction'],
        timeout=240,env=build_env)
mirror(tests)
start_daemon()
command(tests,'open-abi-intercepted',[NIXIE,'run',str(MIRROR/'tests/open_abi_regression')])
mirror(tests)
checked('postbuild-correctness-single',seconds=3,hold=1)
checked('postbuild-correctness-dual',tasks=(1,2),seconds=4,hold=1)
checked('postbuild-P768-single',mode='allocation',wss=768,seconds=3,hold=1)
checked('postbuild-P768-dual',tasks=(1,2),mode='allocation',wss=768,seconds=3,hold=1)

# Exploratory measurement overhead: interleaved observations, no P99 or policy claim.
for repeat in range(3):
    for interval,sampling,label in [(1,False,'off'),(1,True,'1s'),(.25,True,'250ms')]:
        checked(f'sampler-pilot-r{repeat+1}-{label}',mode='compute',seconds=2,hold=0,
                interval=interval,sampling=sampling)

start_daemon(budget='g:192m')
checked('cap192-smoke',seconds=2,hold=0)
checked('cap192-WSS128-single',mode='allocation',wss=128,seconds=3,hold=1)
checked('cap192-WSS128-dual',tasks=(1,2),mode='allocation',wss=128,seconds=3,hold=1)
start_daemon(budget='g:96m')
checked('cap96-smoke',seconds=2,hold=0)
path,result=run_case('cap96-WSS128-budget-rejection',mode='allocation',wss=128,seconds=3,hold=1)
text=(path/'task1.log').read_text()
expected_failure=result['status']=='FAIL' and ('out of memory' in text.lower() or 'OutOfMemory' in text)
save_json(path/'budget-rejection-check.json',dict(expected_failure_observed=expected_failure,
          interpretation='Per-process logical cap rejection; not physical VRAM exhaustion or migration'))
mirror(path)
if not expected_failure:raise RuntimeError('Unexpected cap96 outcome: '+str(path))

# Change SHM independently, hold hostmem fixed, and smoke each config.
for shm in ('256m','512m'):
    start_daemon(shmem=shm)
    checked(f'shm{shm}-smoke',seconds=2,hold=0)
    checked(f'shm{shm}-WSS128-smoke',mode='allocation',wss=128,seconds=2,hold=0)
print('POST_BUILD_VALIDATION_PASS',flush=True)
