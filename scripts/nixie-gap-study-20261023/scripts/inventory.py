"""Read-only G0 live inventory. Starts no workloads or daemons."""
import ctypes,hashlib,importlib.metadata,json,os,shutil,subprocess
from pathlib import Path
import launcher as h
h.ROOT.mkdir(parents=True,exist_ok=True)
folder=h.ROOT/'inventory'/h.stamp();folder.mkdir(parents=True)
calls=[('kernel',['uname','-a']),('os',['cat','/etc/os-release']),('memory',['free','-b']),('filesystems',['df','-B1','/dev/shm','/home/biubiu']),('git-head',['git','rev-parse','HEAD']),('git-status',['git','status','--short']),('git-diff',['git','diff','--no-ext-diff','HEAD']),('git-diff-check',['git','diff','--check']),('git-submodules',['git','submodule','status']),('nixie-help',[h.NIXIE,'--help']),('daemon-help',[h.NIXIE,'daemon','--help']),('status',[h.NIXIE,'status','-v']),('registered-processes',[h.NIXIE,'status','process','--json']),('configuration',[h.NIXIE,'config','show']),('gpu',['/usr/lib/wsl/lib/nvidia-smi']),('gpu-identity',['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=uuid,name,driver_version,memory.total,memory.used,memory.free,pci.bus_id,pcie.link.gen.current,pcie.link.width.current','--format=csv,noheader']),('gpu-processes',['/usr/lib/wsl/lib/nvidia-smi','--query-compute-apps=pid,process_name,used_memory,gpu_uuid','--format=csv']),('rust',['/home/biubiu/.cargo/bin/rustc','--version']),('cargo',['/home/biubiu/.cargo/bin/cargo','--version'])]
outputs={}
for label,argv in calls:
    rc,out=h.command(folder,label,argv,timeout=15,required=False);outputs[label]=dict(exit_code=rc,output=out)
tools={}
for name in ('nsys','ncu','nvidia-cuda-mps-control','nvidia-cuda-mps-server','nvcc','ssh','nvidia-smi'):
    path=shutil.which(name);tools[name]=path
    if path:
        flag='--version' if name in ('nsys','ncu','nvcc') else '--help'
        h.command(folder,name+'-help',[path,flag],timeout=8,required=False)
packages={}
for name in ('torch','nvidia-cuda-runtime-cu12','nvidia-cuda-cupti-cu12','transformers','diffusers','accelerate','safetensors','tokenizers','huggingface-hub','numpy','matplotlib','pandas','torchvision'):
    try:packages[name]=importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:packages[name]=None
# The controller uses system Python; query the existing workload venv separately.
probe='import importlib.metadata as m,json; names='+repr(list(packages))+'; out={};\nfor n in names:\n try:out[n]=m.version(n)\n except m.PackageNotFoundError:out[n]=None\nprint(json.dumps(out))'
rc,out=h.command(folder,'venv-packages',[h.PYTHON,'-c',probe],required=False)
venv_packages=json.loads(out) if rc==0 else None
ssh_aliases=[]
for p in (Path.home()/'.ssh/config',Path('/mnt/c/Users/wsy/.ssh/config')):
    if p.exists():
        for line in p.read_text(errors='replace').splitlines():
            if line.strip().lower().startswith('host '):ssh_aliases.extend(line.strip().split()[1:])
cache=[]
for root in (Path.home()/'.cache/huggingface/hub',Path('/mnt/c/Users/wsy/.cache/huggingface/hub'),Path('/mnt/d/wsy/.cache/huggingface/hub')):
    if root.exists():
        for p in root.iterdir():
            if p.name.startswith('models--'):
                files=[x for x in p.rglob('*') if x.is_file() and x.suffix in ('.json','.safetensors','.bin')]
                cache.append(dict(path=str(p),files=[dict(path=str(x.relative_to(p)),bytes=x.stat().st_size) for x in files[:80]]))
process_names=[]
for p in Path('/proc').iterdir():
    if p.name.isdigit():
        try:
            name=(p/'comm').read_text().strip()
            if 'mps' in name or name in ('nsys','nvprof'):process_names.append(dict(pid=int(p.name),name=name))
        except (OSError,ValueError):pass
pids=h.daemons();daemon=[]
for pid in pids:
    h.check_shm(pid)
    raw=dict(entry.split(b'=',1) for entry in (Path('/proc')/str(pid)/'environ').read_bytes().split(b'\0') if b'=' in entry)
    keys=('NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_HYBRID_TEST_FAIL_SYNC','NIXIE_EVENT_TRACE','NIXIE_DIAGNOSTIC_EVICTION','LD_LIBRARY_PATH')
    daemon.append(dict(pid=pid,argv=(Path('/proc')/str(pid)/'cmdline').read_bytes().decode().split('\0'),environment={k:raw.get(k.encode(),b'').decode() or None for k in keys},trace_path=str(h.trace_path(pid))))
record=dict(schema_version='gap-inventory-v1',timestamp_ns=h.time.time_ns(),monotonic_ns=h.time.monotonic_ns(),timezone='Asia/Shanghai',hostname=os.uname().nodename,repo=str(h.REPO),commands=outputs,tools=tools,system_python_packages=packages,workload_venv_packages=venv_packages,ssh_host_aliases=ssh_aliases,local_model_caches=cache,mps_tool_processes=process_names,daemon=daemon,binary_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(h.NIXIE),h.REPO/'target/release/libnixiesidecar.so')},baseline_source_manifest='/home/biubiu/nixie-experiments/hybrid-20261023-sealed/source-final/source-manifest.json',remote_5090_status='NOT_CONNECTED_OR_VERIFIED')
h.save_json(h.ROOT/'environment.json',record);h.save_json(folder/'environment.json',record)
shutil.copy2(h.ROOT/'environment.json',h.MIRROR/'environment.json');h.mirror(folder)
print(json.dumps({k:v for k,v in record.items() if k not in ('commands','daemon','system_python_packages')}),flush=True)
