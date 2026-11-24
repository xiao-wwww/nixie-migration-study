"""Fetch and extract versioned user-space CUPTI; no install or GPU action."""
import gzip,hashlib,json,subprocess,tarfile,time,urllib.request,shutil
from pathlib import Path,PurePosixPath

root=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/tools/cupti')
root.mkdir(parents=True,exist_ok=True)
index=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/mps-package-index/wsl-ubuntu-Packages.gz')
packages=[]
for block in gzip.decompress(index.read_bytes()).decode().split('\n\n'):
    row={};key=None
    for line in block.splitlines():
        if line[:1].isspace() and key:row[key]+='\n'+line
        elif ': ' in line:key,value=line.split(': ',1);row[key]=value
    packages.append(row)
receipts=[]
for name in ['cuda-cupti-12-9','cuda-cupti-13-3','cuda-cudart-dev-13-3','cuda-cupti-dev-12-9','cuda-cupti-dev-13-3','cuda-crt-13-3']:
    folder=root/name
    candidates=[x for x in packages if x.get('Package')==name and x.get('Architecture')=='amd64']
    candidates.sort(key=lambda x:tuple(int(y) for y in x['Version'].replace('-','.').split('.') if y.isdigit()))
    if not candidates:raise RuntimeError(f'Package missing from official index: {name}')
    row=candidates[-1];folder.mkdir(exist_ok=True);filename=PurePosixPath(row['Filename']).name
    url='https://developer.download.nvidia.com/compute/cuda/repos/wsl-ubuntu/x86_64/'+filename
    archivepath=folder/filename;expected=int(row['Size']);sha=hashlib.sha256();size=0
    if expected>60*1024*1024:raise RuntimeError('Package too large for bounded user-space preparation')
    if not archivepath.exists():
        with urllib.request.urlopen(url,timeout=30) as response,archivepath.open('xb') as output:
            while True:
                data=response.read(1024*1024)
                if not data:break
                size+=len(data)
                if size>expected:raise RuntimeError('Download exceeds package size')
                sha.update(data);output.write(data)
    else:
        with archivepath.open('rb') as source:
            while True:
                data=source.read(1024*1024)
                if not data:break
                size+=len(data);sha.update(data)
    assert size==expected and sha.hexdigest()==row['SHA256']
    include=folder/'include-tree';lib=folder/'lib';include.mkdir(exist_ok=True);lib.mkdir(exist_ok=True);files=[];links=[]
    proc=subprocess.Popen(['dpkg-deb','--fsys-tarfile',str(archivepath)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    with tarfile.open(fileobj=proc.stdout,mode='r|') as tar:
        for member in tar:
            path=PurePosixPath(member.name)
            if member.isfile() and ((path.suffix in ('.h','.hpp') and 'include' in path.parts) or path.name.startswith('libcupti.so')):
                if path.suffix in ('.h','.hpp'):
                    suffix=PurePosixPath(*path.parts[path.parts.index('include')+1:])
                    assert not suffix.is_absolute() and '..' not in suffix.parts
                    target=include/str(suffix)
                else:target=lib/path.name
                target.parent.mkdir(parents=True,exist_ok=True)
                blob=tar.extractfile(member).read();target.write_bytes(blob)
                files.append(dict(member=member.name,path=str(target),bytes=len(blob),sha256=hashlib.sha256(blob).hexdigest()))
            elif member.issym() and path.name.startswith('libcupti.so'):
                links.append((path.name,PurePosixPath(member.linkname).name))
    error=proc.stderr.read();code=proc.wait()
    if code:raise RuntimeError((code,error))
    for name_,target in links:
        if (lib/target).exists() and not (lib/name_).exists():(lib/name_).symlink_to(target)
    receipt=dict(package=row,url=url,index_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
        sha256=sha.hexdigest(),bytes=size,files=files,links=links,prepared_time_ns=time.time_ns(),
        installed=False,system_files_changed=False,gpu_actions=False)
    if (folder/'receipt.json').exists() and not (folder/'receipt-flat-initial.json').exists():
        shutil.copy2(folder/'receipt.json',folder/'receipt-flat-initial.json')
    (folder/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n');receipts.append(receipt)
(root/'preparation.json').write_text(json.dumps(receipts,indent=2)+'\n')
print(json.dumps([dict(package=x['package']['Package'],version=x['package']['Version'],bytes=x['bytes'],sha256=x['sha256'],files=len(x['files'])) for x in receipts]))
