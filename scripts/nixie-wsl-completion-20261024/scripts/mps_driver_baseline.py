"""Tiny Native driver-init control: no context, allocation, kernel, or daemon."""
import argparse,ctypes as C,hashlib,json,os,subprocess,sys,time
from pathlib import Path

def child():
    lib=C.CDLL('/usr/lib/wsl/lib/libcuda.so.1')
    version=C.c_int();lib.cuDriverGetVersion.argtypes=[C.POINTER(C.c_int)];lib.cuDriverGetVersion.restype=C.c_int
    before=int(lib.cuDriverGetVersion(C.byref(version)))
    lib.cuInit.argtypes=[C.c_uint];lib.cuInit.restype=C.c_int;status=int(lib.cuInit(0))
    error=C.c_char_p();lib.cuGetErrorName.argtypes=[C.c_int,C.POINTER(C.c_char_p)];lib.cuGetErrorName.restype=C.c_int
    name_status=int(lib.cuGetErrorName(status,C.byref(error)))
    maps=[x for x in Path('/proc/self/maps').read_text().splitlines() if any(y in x for y in ['libcuda','libdxcore'])]
    print(json.dumps(dict(status='DRIVER_INITIALIZATION_ONLY',pid=os.getpid(),driver_version_status=before,driver_version=version.value,
        cuInit_status=status,cuInit_name=error.value.decode() if name_status==0 and error.value else None,
        maps=maps,contexts_created=0,device_allocations=0,kernel_launches=0,daemon_operations=0)),flush=True)

def main(folder):
    folder.mkdir(parents=True,exist_ok=False);env=os.environ.copy()
    for key in list(env):
        if key.startswith(('NIXIE_','CUDA_MPS_')) or key=='LD_PRELOAD':env.pop(key)
    env.update(LD_LIBRARY_PATH='/usr/lib/wsl/lib',LD_DEBUG='libs')
    script=Path(__file__).resolve();cmd=[sys.executable,str(script),'--child']
    r=subprocess.run(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=15)
    (folder/'stdout.log').write_text(r.stdout);(folder/'lddebug.stderr.log').write_text(r.stderr)
    data=json.loads(r.stdout.strip()) if r.returncode==0 else None
    symbols=['cuPvtCompilePtx','cuPvtBinaryFree']
    result=dict(timestamp_ns=time.time_ns(),command=cmd,exit_code=r.returncode,driver=data,
        diagnostic_lines={s:[line for line in r.stderr.splitlines() if s in line] for s in symbols},
        script_sha256=hashlib.sha256(script.read_bytes()).hexdigest(),contexts_created=0,device_allocations=0,kernel_launches=0)
    result['same_private_symbol_messages_with_successful_cuInit']=bool(data and data['cuInit_status']==0 and all(result['diagnostic_lines'].values()))
    result['interpretation']='The private-symbol loader messages also occur with successful Native driver initialization, so they do not establish the cause of the MPS startup failure.' if result['same_private_symbol_messages_with_successful_cuInit'] else 'Control does not reproduce both messages; MPS cause remains unresolved.'
    (folder/'result.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--child',action='store_true');p.add_argument('--run-dir',type=Path)
    a=p.parse_args()
    if a.child:child()
    else:
        if not a.run_dir:p.error('--run-dir required')
        main(a.run_dir)
