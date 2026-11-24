"""Readonly persistent-provider idle control; startup and shutdown are required."""
import subprocess,time
import launcher as h
from monitor_cohort_v2 import installed

folder=h.ROOT/'monitor-controls'/(h.stamp()+'-persistent-idle-comparison');folder.mkdir(parents=True)
rows=[]
try:
    with installed(folder):
        for index in range(12):
            a=h.resources();start=time.monotonic_ns()
            raw=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,memory.total,memory.free,memory.used','--format=csv,noheader,nounits'],env=h.ENV,text=True,capture_output=True,timeout=3)
            end=time.monotonic_ns();fields=[s.strip() for s in raw.stdout.strip().split(',')];b=h.resources()
            row=dict(index=index,before=a,cli=dict(start_ns=start,end_ns=end,returncode=raw.returncode,stdout=raw.stdout,stderr=raw.stderr),after=b)
            rows.append(row);h.save_json(folder/'observations.json',rows)
            assert raw.returncode==0 and len(fields)==4,row
            assert fields[0]==a['monitor']['gpu_uuid']==b['monitor']['gpu_uuid'],row
            assert int(fields[1])*h.MIB<=a['monitor']['total_bytes']<(int(fields[1])+1)*h.MIB,row
            assert min(a['gpu_free_bytes'],b['gpu_free_bytes'])-16*h.MIB<=int(fields[2])*h.MIB<=max(a['gpu_free_bytes'],b['gpu_free_bytes'])+16*h.MIB,row
    h.save_json(folder/'summary.json',dict(status='PASS',repetitions=len(rows),startup_and_shutdown_passed=True,
        comparison_tolerance_bytes=16*h.MIB,boundary='Idle positive control only, not a load latency guarantee.',
        max_direct_duration_ms=max(x[k]['monitor']['parent_duration_ns']/1e6 for x in rows for k in ('before','after')),
        max_cli_duration_ms=max((x['cli']['end_ns']-x['cli']['start_ns'])/1e6 for x in rows)))
finally:h.mirror(folder)
print('PERSISTENT_IDLE_CONTROL '+str(folder),flush=True)
