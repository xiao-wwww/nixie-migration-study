"""Readonly idle comparison; no CUDA context or allocation, no daemon mutation."""
import json,subprocess,time
import launcher as h
import nvml_memory_probe as p
from monitor_cohort import identity

folder=h.ROOT/'monitor-controls'/(h.stamp()+'-idle-comparison');folder.mkdir(parents=True)
h.save_json(folder/'monitor-identity.json',identity());rows=[]
try:
    for index in range(12):
        a=p.resources(env=h.ENV)
        start=time.monotonic_ns()
        raw=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,memory.total,memory.free,memory.used','--format=csv,noheader,nounits'],env=h.ENV,text=True,capture_output=True,timeout=3)
        end=time.monotonic_ns();fields=[s.strip() for s in raw.stdout.strip().split(',')]
        b=p.resources(env=h.ENV)
        row=dict(index=index,before=a,cli=dict(start_ns=start,end_ns=end,returncode=raw.returncode,stdout=raw.stdout,stderr=raw.stderr),after=b)
        rows.append(row);h.save_json(folder/'observations.json',rows)
        assert raw.returncode==0 and len(fields)==4, row
        assert fields[0]==a['monitor']['gpu_uuid']==b['monitor']['gpu_uuid'],row
        assert int(fields[1])*h.MIB<=a['monitor']['total_bytes']<(int(fields[1])+1)*h.MIB,row
        assert min(a['gpu_free_bytes'],b['gpu_free_bytes'])-16*h.MIB <= int(fields[2])*h.MIB <= max(a['gpu_free_bytes'],b['gpu_free_bytes'])+16*h.MIB,row
    h.save_json(folder/'summary.json',dict(status='PASS',repetitions=len(rows),comparison_tolerance_bytes=16*h.MIB,
        boundary='Sequential idle same-device agreement, not load latency guarantee.',
        max_direct_duration_ms=max(x[k]['monitor']['parent_duration_ns']/1e6 for x in rows for k in ('before','after')),
        max_cli_duration_ms=max((x['cli']['end_ns']-x['cli']['start_ns'])/1e6 for x in rows)))
finally:h.mirror(folder)
print('IDLE_MONITOR_CONTROL '+str(folder),flush=True)
