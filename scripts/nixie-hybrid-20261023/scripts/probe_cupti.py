"""Tiny native CUPTI initialization diagnostic; no daemon/driver configuration changes."""
import ctypes as c, hashlib,importlib.metadata,json,os
from pathlib import Path
import torch
path=Path('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cuda_cupti/lib/libcupti.so.12')
x=torch.ones(1024,device='cuda');torch.cuda.synchronize()
lib=c.CDLL(str(path));lib.cuptiGetResultString.argtypes=[c.c_int,c.POINTER(c.c_char_p)]
def status(rc):
    out=c.c_char_p();lib.cuptiGetResultString(rc,c.byref(out));return dict(code=rc,name=out.value.decode() if out.value else None)
version=c.c_uint32();lib.cuptiGetVersion.argtypes=[c.POINTER(c.c_uint32)]
results=dict(version_status=status(lib.cuptiGetVersion(c.byref(version))),api_version=version.value)
callback_type=c.CFUNCTYPE(None,c.c_void_p,c.c_int,c.c_uint32,c.c_void_p)
callback=callback_type(lambda *args:None);subscriber=c.c_void_p()
lib.cuptiSubscribe.argtypes=[c.POINTER(c.c_void_p),callback_type,c.c_void_p]
rc=lib.cuptiSubscribe(c.byref(subscriber),callback,None);results['subscribe']=status(rc)
if rc==0:results['unsubscribe']=status(lib.cuptiUnsubscribe(subscriber))
header=(path.parent.parent/'include/cupti_activity.h').read_text();assert 'CUPTI_ACTIVITY_KIND_CONCURRENT_KERNEL = 10' in header
rc=lib.cuptiActivityEnable(10);results['enable_concurrent_kernel']=status(rc)
if rc==0:results['disable_concurrent_kernel']=status(lib.cuptiActivityDisable(10))
print(json.dumps(dict(data_status='NATIVE_INITIALIZATION_DIAGNOSTIC',nixie_interposition=False,LD_PRELOAD=os.environ.get('LD_PRELOAD'),LD_LIBRARY_PATH=os.environ.get('LD_LIBRARY_PATH'),torch=torch.__version__,cuda=torch.version.cuda,gpu=torch.cuda.get_device_name(),compute_capability=torch.cuda.get_device_capability(),cupti_package=importlib.metadata.version('nvidia-cuda-cupti-cu12'),cupti_library=str(path),cupti_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),results=results)),flush=True)
