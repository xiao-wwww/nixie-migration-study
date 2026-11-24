"""Read-only tool inventory or isolated native CUPTI / torch-profiler control.

No installation, MPS start, device-mode change, daemon action, or remote access.
--probe initializes CUDA and executes only a 256x256 matrix positive control.
"""
import argparse
import ctypes as C
import hashlib
import importlib.metadata
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback


def main(args):
    folder=args.run_dir; folder.mkdir(parents=True,exist_ok=False)
    record=dict(timestamp_ns=time.time_ns(),commands={},tools={},files={},scope='inventory_only')
    for name in ['nsys','nvcc','ncu','nvidia-cuda-mps-control','nvidia-cuda-mps-server']:
        record['tools'][name]=shutil.which(name)
    searches=[('/usr/local',['**/nsys','**/nvcc','**/nvidia-cuda-mps-control','**/nvidia-cuda-mps-server']),
        ('/opt',['**/nsys','**/nvidia-cuda-mps-control','**/nvidia-cuda-mps-server']),
        ('/usr/lib/wsl',['**/nvidia-cuda-mps-control','**/nvidia-cuda-mps-server','**/nsys']),
        ('/mnt/c/Program Files/NVIDIA Corporation',['**/nsys.exe','**/nsys-ui.exe']),
        ('/mnt/c/Program Files (x86)/NVIDIA Corporation',['**/nsys.exe','**/nsys-ui.exe']),
        ('/mnt/c/Program Files/NVIDIA GPU Computing Toolkit',['**/nsys.exe']),
        ('/mnt/c/Program Files',['NVIDIA Nsight Systems*/**/nsys.exe']),
        ('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia',['**/libcupti.so*','**/libnvrtc.so*'])]
    record['searched_paths']=[]
    for root,globs in searches:
        base=Path(root)
        hits=sorted({str(p) for pat in globs for p in base.glob(pat) if p.is_file()}) if base.exists() else []
        record['searched_paths'].append(dict(root=root,exists=base.exists(),globs=globs,hits=hits))
        for hit in hits:
            p=Path(hit);record['files'][hit]=dict(bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    for label,argv in [('uname',['uname','-a']),('wsl',['/mnt/c/Windows/System32/wsl.exe','--version']),
        ('mps-processes',['ps','-eo','pid,comm,args'])]:
        try:
            r=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace',timeout=10)
            output=r.stdout
            if label=='mps-processes':output='\n'.join(line for line in output.splitlines() if 'mps' in line.lower())
            (folder/(label+'.log')).write_text(output)
            record['commands'][label]=dict(argv=argv,exit_code=r.returncode,log=label+'.log')
        except Exception as e:record['commands'][label]=dict(argv=argv,error=repr(e))
    if args.probe:
        if os.environ.get('LD_PRELOAD') or os.environ.get('NIXIE_HYBRID_MAX_ACTIVE'):
            raise RuntimeError('Diagnostic requires clean native process')
        record['scope']='native_cuda_cupti_and_torch_profiler_positive_control'
        import torch
        torch.set_num_threads(1);torch.cuda.init()
        record['torch']=dict(version=torch.__version__,cuda=torch.version.cuda,name=torch.cuda.get_device_name(),
            compute_capability=list(torch.cuda.get_device_capability()))
        header=Path(torch.__file__).parent.parent/'nvidia/cuda_runtime/include/cuda.h'
        header_text=header.read_text();driver=C.CDLL('/usr/lib/wsl/lib/libcuda.so.1')
        driver.cuDeviceGetAttribute.argtypes=[C.POINTER(C.c_int),C.c_int,C.c_int]
        attributes={}
        for name in ['MANAGED_MEMORY','CONCURRENT_MANAGED_ACCESS','PAGEABLE_MEMORY_ACCESS',
            'VIRTUAL_MEMORY_MANAGEMENT_SUPPORTED','HOST_NATIVE_ATOMIC_SUPPORTED',
            'PAGEABLE_MEMORY_ACCESS_USES_HOST_PAGE_TABLES','DIRECT_MANAGED_MEM_ACCESS_FROM_HOST']:
            number=int(re.search(r'CU_DEVICE_ATTRIBUTE_'+name+r'\s*=\s*(\d+)',header_text).group(1))
            value=C.c_int();code=int(driver.cuDeviceGetAttribute(C.byref(value),number,0))
            attributes[name]=dict(enum=number,status=code,value=value.value if code==0 else None)
        record['driver_attributes']=attributes
        record['driver_attribute_header']=dict(path=str(header),sha256=hashlib.sha256(header.read_bytes()).hexdigest())
        lp=Path(torch.__file__).parent.parent/'nvidia/cuda_cupti/lib/libcupti.so.12'
        lib=C.CDLL(str(lp));results={}
        def status(code):
            text=C.c_char_p();lib.cuptiGetResultString(C.c_int(code),C.byref(text))
            return dict(code=code,name=text.value.decode() if text.value else None)
        version=C.c_uint();results['version']=status(lib.cuptiGetVersion(C.byref(version)))
        results['api_version']=version.value
        callbacktype=C.CFUNCTYPE(None,C.c_void_p,C.c_int,C.c_uint,C.c_void_p)
        callback=callbacktype(lambda *a:None);subscriber=C.c_void_p()
        lib.cuptiSubscribe.argtypes=[C.POINTER(C.c_void_p),callbacktype,C.c_void_p]
        sub=int(lib.cuptiSubscribe(C.byref(subscriber),callback,None));results['subscribe']=status(sub)
        enable=int(lib.cuptiActivityEnable(10));results['enable_concurrent_kernel']=status(enable)
        if enable==0:results['disable_concurrent_kernel']=status(int(lib.cuptiActivityDisable(10)))
        if sub==0:results['unsubscribe']=status(int(lib.cuptiUnsubscribe(subscriber)))
        results['library']=str(lp);results['library_sha256']=hashlib.sha256(lp.read_bytes()).hexdigest()
        record['cupti']=results
        # Keep the basic diagnostic even if torch profiler subsequently crashes.
        (folder/'diagnostics.json').write_text(json.dumps(record,indent=2)+'\n')
        # A failed cuptiSubscribe may leave library state partially initialized.
        # A fresh exec makes torch profiler independent of that diagnostic.
        try:
            cmd=[sys.executable,str(Path(__file__).with_name('overlap_torch_control.py')),
                '--run-dir',str(folder/'torch-fresh-process')]
            with (folder/'torch-fresh-process.log').open('w') as log:
                child=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=60)
            record['torch_profiler']=json.loads((folder/'torch-fresh-process/result.json').read_text())
            record['torch_profiler']['child_exit_code']=child.returncode
            record['torch_profiler']['argv']=cmd
        except Exception as e:
            traceback.print_exc();record['torch_profiler']=dict(status='ERROR',error=repr(e))
    record['mps_status']='AVAILABLE_TO_TEST' if record['tools']['nvidia-cuda-mps-control'] and record['tools']['nvidia-cuda-mps-server'] else 'UNAVAILABLE_TO_TEST_EXISTING_TOOLS_NOT_FOUND'
    record['mps_interpretation']='Tool absence is not evidence of architectural support or non-support in WSL. No MPS server was started.'
    (folder/'diagnostics.json').write_text(json.dumps(record,indent=2)+'\n')
    print(json.dumps(record),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--probe',action='store_true');main(p.parse_args())
