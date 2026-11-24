"""Small, controlled rejection checks. Does not reset devices or alter drivers."""
import ctypes
import json
import os
import threading
import time
import torch

def emit(kind,**fields):
    line=(json.dumps(dict(event_type=kind,monotonic_ns=time.monotonic_ns(),**fields))+'\n').encode()
    assert os.write(1,line)==len(line)

tensor=torch.ones(1024,device='cuda',dtype=torch.float32)
torch.cuda.synchronize()
runtime=ctypes.CDLL(None)
stream=ctypes.c_void_p(torch.cuda.current_stream().cuda_stream)
capture=runtime.cudaStreamBeginCapture;capture.argtypes=[ctypes.c_void_p,ctypes.c_int];capture.restype=ctypes.c_int
allocate=runtime.cudaMallocAsync;allocate.argtypes=[ctypes.POINTER(ctypes.c_void_p),ctypes.c_size_t,ctypes.c_void_p];allocate.restype=ctypes.c_int
release=runtime.cudaFreeAsync;release.argtypes=[ctypes.c_void_p,ctypes.c_void_p];release.restype=ctypes.c_int
memset=runtime.cudaMemset;memset.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_size_t];memset.restype=ctypes.c_int
pointer=ctypes.c_void_p()
checks=dict(capture=capture(stream,0),async_allocation=allocate(ctypes.byref(pointer),4096,stream),
            async_free_null=release(None,stream))
other=[]
worker=threading.Thread(target=lambda:other.append(memset(ctypes.c_void_p(tensor.data_ptr()),0,tensor.numel()*4)))
worker.start();worker.join(timeout=5)
assert not worker.is_alive(),'Secondary host submission blocked instead of being rejected'
checks['secondary_host_thread']=other[0]
assert all(value==801 for value in checks.values()),checks
assert pointer.value is None,'Rejected async allocation modified the output pointer'
torch.cuda.synchronize()
minimum=float(tensor.min().item());maximum=float(tensor.max().item());checksum=float(tensor.sum(dtype=torch.float64).item())
assert minimum==maximum==1 and checksum==1024
emit('negative_api_checks',success=True,codes=checks,full_checked_elements=tensor.numel(),checksum=checksum,
     interpretation='Expected API rejection, not a measured driver fault')
