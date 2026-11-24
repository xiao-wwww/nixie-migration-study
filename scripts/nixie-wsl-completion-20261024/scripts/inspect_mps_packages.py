"""Download only official NVIDIA package INDEXES, not binaries; no installs."""
import gzip,hashlib,json,time,urllib.request
from pathlib import Path

root=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/mps-package-index')
root.mkdir(parents=True,exist_ok=False)
out=[]
for distro in ['ubuntu2204','ubuntu2404','wsl-ubuntu']:
    url=f'https://developer.download.nvidia.com/compute/cuda/repos/{distro}/x86_64/Packages.gz'
    try:
        with urllib.request.urlopen(url,timeout=30) as r:blob=r.read(32*1024*1024+1)
        if len(blob)>32*1024*1024:raise RuntimeError('Package index size cap exceeded')
        (root/(distro+'-Packages.gz')).write_bytes(blob)
        text=gzip.decompress(blob).decode()
        candidates=[]
        for block in text.split('\n\n'):
            fields={};key=None
            for line in block.splitlines():
                if line[:1].isspace() and key:fields[key]+='\n'+line
                elif ': ' in line:key,value=line.split(': ',1);fields[key]=value
            name=fields.get('Package','');version=fields.get('Version','')
            if ('mps' in name or 'compute-utils' in name or 'nvidia-compute' in name) and (version.startswith('610.') or 'mps' in name):
                candidates.append(fields)
        out.append(dict(distro=distro,url=url,timestamp_ns=time.time_ns(),bytes=len(blob),
            sha256=hashlib.sha256(blob).hexdigest(),candidates=candidates))
    except Exception as exc:out.append(dict(distro=distro,url=url,error=repr(exc)))
(root/'candidates.json').write_text(json.dumps(out,indent=2)+'\n')
print(json.dumps(out))
