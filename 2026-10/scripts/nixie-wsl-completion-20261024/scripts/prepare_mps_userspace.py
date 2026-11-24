"""Download official package; extract only MPS executables/docs, never install.

No maintainer script is executed, no CUDA driver shared library is extracted,
and no MPS daemon/client or GPU call is started by this preparation script.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import time
import urllib.request

root=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/tools/mps')
root.mkdir(parents=True,exist_ok=False)
catalog=json.loads(Path('/home/biubiu/nixie-experiments/wsl-completion-20261024/mps-package-index/candidates.json').read_text())
distribution=next(x for x in catalog if x['distro']=='ubuntu2204')
record=next(x for x in distribution['candidates'] if x['Package']=='libnvidia-compute' and
            x['Version']=='610.57.04-1ubuntu1' and x['Architecture']=='amd64')
filename=PurePosixPath(record['Filename']).name
url='https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/x86_64/'+filename
package=root/filename;expected_size=int(record['Size'])
assert expected_size<100*1024*1024
sha=hashlib.sha256();size=0
with urllib.request.urlopen(url,timeout=60) as response,package.open('xb') as out:
    while True:
        block=response.read(1024*1024)
        if not block:break
        size+=len(block)
        if size>expected_size:raise RuntimeError('Package exceeds catalog size')
        sha.update(block);out.write(block)
assert size==expected_size,(size,expected_size)
assert sha.hexdigest()==record['SHA256'],(sha.hexdigest(),record['SHA256'])
(root/'package-metadata.json').write_text(json.dumps(dict(catalog=record,url=url,
    catalog_url=distribution['url'],catalog_sha256=distribution['sha256'],download_time_ns=time.time_ns(),
    verified_sha256=sha.hexdigest(),verified_bytes=size),indent=2)+'\n')
extract=root/'bin';extract.mkdir();docs=root/'docs';docs.mkdir();found=[];listing=[]
proc=subprocess.Popen(['dpkg-deb','--fsys-tarfile',str(package)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
with tarfile.open(fileobj=proc.stdout,mode='r|') as archive:
    for member in archive:
        path=PurePosixPath(member.name);listing.append(dict(name=member.name,size=member.size,type=member.type.decode(errors='replace'),link=member.linkname))
        if path.name.startswith('nvidia-cuda-mps') and member.isfile():
            destination=(extract if '/bin/' in member.name else docs)/path.name
            if member.size>16*1024*1024:raise RuntimeError('Unexpected MPS member size')
            data=archive.extractfile(member).read()
            destination.write_bytes(data)
            if destination.parent==extract:destination.chmod(0o755)
            found.append(dict(package_member=member.name,path=str(destination),bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
error=proc.stderr.read().decode(errors='replace');code=proc.wait()
if code:raise RuntimeError(f'dpkg-deb {code}: {error}')
(root/'package-file-list.json').write_text(json.dumps(listing,indent=2)+'\n')
for entry in found:
    path=Path(entry['path'])
    if path.parent==extract:
        result=subprocess.run(['readelf','-d',str(path)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=10)
        (root/(path.name+'-dynamic.log')).write_text(result.stdout)
        entry['readelf_exit']=result.returncode
receipt=dict(status='PREPARED_NOT_EXECUTED',package_sha256=sha.hexdigest(),extracted=found,
    kernel_driver_installed=False,system_files_changed=False,linux_cuda_driver_libraries_extracted=False,
    exact_host_driver_version_match=False,host_windows_driver_version='610.74',userspace_package_version=record['Version'],
    limitation='Same 610 branch but distinct Linux user-space build versus Windows/WSL driver; initialization failure alone cannot distinguish unsupported WSL from this version/ABI mismatch.')
if not any(Path(x['path']).name=='nvidia-cuda-mps-control' for x in found):receipt['status']='MPS_EXECUTABLES_NOT_FOUND_IN_PACKAGE'
(root/'preparation.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt),flush=True)
