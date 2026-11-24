"""Read-only positive control for WSL compute-PID observations during Native A."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def identity(pid):
    fields=(Path('/proc')/str(pid)/'stat').read_text().rsplit(')',1)[1].split()
    return dict(pid=pid,starttime_ticks=int(fields[19]),pgid=int(fields[2]))

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
args=p.parse_args()
if args.output.exists():raise RuntimeError('Existing observation preserved')
launch=load(args.root/'launch.json');expected=launch['identity'];pid=expected['pid']
if identity(pid)!=expected:raise RuntimeError('Native worker identity differs')
ready=load(args.root/'A/ready.json');cuda=load(args.root/'A/cuda-identity.json')
if ready['pid']!=pid or cuda['pid']!=pid:raise RuntimeError('Native A readiness differs')
begin=time.monotonic_ns()
command=subprocess.run(['/usr/lib/wsl/lib/nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits'],capture_output=True,timeout=3)
end=time.monotonic_ns()
fds=[]
for path in sorted((Path('/proc')/str(pid)/'fd').iterdir()):
    try:fds.append(dict(fd=int(path.name),target=str(path.readlink())))
    except FileNotFoundError:pass
after=identity(pid)
lines=[x.strip() for x in command.stdout.decode(errors='replace').splitlines() if x.strip()]
parsed=command.returncode==0 and all(x.isdigit() for x in lines)
reported=[int(x) for x in lines] if parsed else None
record=dict(schema='e5-wsl-native-gpu-pid-positive-control-v1',root=str(args.root),identity_before=expected,identity_after=after,
            query_start_ns=begin,query_end_ns=end,exit_code=command.returncode,stdout=command.stdout.decode(errors='replace'),stderr=command.stderr.decode(errors='replace'),
            parsed_pids=reported,owned_native_gpu_pid_reported=parsed and pid in reported,fd_targets=fds,
            gpu_device_fd_targets=[x for x in fds if x['target'].startswith(('/dev/dxg','/dev/nvidia'))],
            identity_stable=expected==after,fresh=end-begin<=3_000_000_000,
            script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            scope='Positive control only. No process mutation and no additional application CUDA call.')
with args.output.open('x',encoding='utf-8') as stream:json.dump(record,stream,indent=2);stream.write('\n')
print(json.dumps({k:record[k] for k in ('owned_native_gpu_pid_reported','parsed_pids','gpu_device_fd_targets','identity_stable','fresh')}))
