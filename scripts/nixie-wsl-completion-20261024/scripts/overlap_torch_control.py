"""Fresh process profiler positive control; never calls a manual cuptiSubscribe."""
import argparse
import json
import os
from pathlib import Path
import time
import traceback


def run(folder):
    folder.mkdir(parents=True,exist_ok=False)
    if os.environ.get('LD_PRELOAD') or os.environ.get('NIXIE_HYBRID_MAX_ACTIVE'):
        raise RuntimeError('Clean Native environment required')
    import torch
    torch.set_num_threads(1);torch.cuda.init()
    a=torch.ones((256,256),device='cuda');b=torch.ones_like(a)
    for _ in range(2):c=a@b
    torch.cuda.synchronize()
    anchors=dict(before_wall_ns=time.time_ns(),before_monotonic_ns=time.monotonic_ns())
    record=dict(pid=os.getpid(),torch_version=torch.__version__,cuda=torch.version.cuda,
        device=torch.cuda.get_device_name(),manual_cupti_subscription_attempted=False)
    try:
        with torch.profiler.profile(activities=[torch.profiler.ProfilerActivity.CPU,
            torch.profiler.ProfilerActivity.CUDA]) as prof:
            for _ in range(12):c=a@b
            torch.cuda.synchronize()
        prof.export_chrome_trace(str(folder/'torch.trace.json'))
        trace=json.loads((folder/'torch.trace.json').read_text())
        kernels=[r for r in trace.get('traceEvents',[]) if r.get('cat') in ('kernel','cuda_kernel') and r.get('ph')=='X']
        anchors.update(after_wall_ns=time.time_ns(),after_monotonic_ns=time.monotonic_ns())
        record.update(anchors=anchors,kernel_records=len(kernels),numerical_pass=bool(torch.all(c==256).item()),
            trace='torch.trace.json',status='MEASURED_KERNEL_ACTIVITY' if kernels else 'UNMEASURED_ZERO_KERNEL_ACTIVITY')
    except Exception as e:
        traceback.print_exc();record.update(status='ERROR',error=repr(e))
    (folder/'result.json').write_text(json.dumps(record,indent=2)+'\n')
    print(json.dumps(record),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-dir',type=Path,required=True)
    run(p.parse_args().run_dir)
