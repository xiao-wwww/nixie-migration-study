"""Small correctness/actual-binding probe, not a benchmark."""
import json,os,time,torch
torch.set_num_threads(1);torch.set_num_interop_threads(1)
torch.backends.cuda.matmul.allow_tf32=False;torch.manual_seed(123)
def emit(**kw):os.write(1,(json.dumps(dict(event_type='probe',pid=os.getpid(),monotonic_ns=time.monotonic_ns(),**kw))+'\n').encode())
for dtype in (torch.float32,torch.float16):
    a=torch.ones((128,128),device='cuda',dtype=dtype);b=torch.full_like(a,2)
    for name,fn in [('mm',lambda:torch.mm(a,b)),('addmm',lambda:torch.addmm(torch.ones_like(a),a,b)),
                    ('bmm',lambda:torch.bmm(a.unsqueeze(0).repeat(3,1,1),b.unsqueeze(0).repeat(3,1,1)))]:
        out=fn();torch.cuda.synchronize();expected=257 if name=='addmm' else 256
        assert bool(torch.all(out==expected));emit(op=name,dtype=str(dtype),result=expected,correct=True)
emit(status='PASS',torch_version=torch.__version__,allocated=torch.cuda.memory_allocated(),reserved=torch.cuda.memory_reserved())
