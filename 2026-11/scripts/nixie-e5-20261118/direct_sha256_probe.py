"""CPU-only Linux O_DIRECT SHA-256 with bounded aligned anonymous storage.

Never falls back to cached reads. Does not load CUDA, alter files, issue fadvise,
drop caches, change WSL settings or claim to remove pre-existing cached pages.
"""
import argparse
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import stat
import time


def file_identity(info):
    return dict(device=info.st_dev,inode=info.st_ino,size=info.st_size,
                mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns)


def direct_sha256(path,chunk_bytes=4*1024*1024,alignment=4096):
    """Return digest and actual I/O receipt; require stable regular-file identity."""
    if not hasattr(os,'O_DIRECT') or not hasattr(os,'preadv'):
        raise RuntimeError('Linux O_DIRECT and preadv are required; no cached fallback')
    if chunk_bytes<=0 or alignment<=0 or chunk_bytes%alignment:
        raise ValueError('Positive aligned chunk size required')
    path=Path(path).resolve(strict=True)
    if not path.is_absolute():raise ValueError('Absolute existing path required')
    begin=time.monotonic_ns();fd=os.open(path,os.O_RDONLY|os.O_DIRECT|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):raise ValueError('Regular file required')
        digest=hashlib.sha256();offset=0;calls=0;short_reads=[]
        with mmap.mmap(-1,chunk_bytes,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,
                       prot=mmap.PROT_READ|mmap.PROT_WRITE) as storage:
            address=ctypes.addressof(ctypes.c_char.from_buffer(storage))
            if address%alignment:raise RuntimeError('Anonymous buffer is not sufficiently aligned')
            view=memoryview(storage)
            try:
                while offset<before.st_size:
                    if offset%alignment:raise RuntimeError('Unaligned nonfinal short read; no fallback')
                    while True:
                        try:count=os.preadv(fd,[view],offset);break
                        except InterruptedError:continue
                    calls+=1
                    if count<=0 or count>before.st_size-offset:
                        raise RuntimeError('Unexpected EOF or size change during direct read')
                    part=view[:count]
                    try:digest.update(part)
                    finally:part.release()
                    if count<chunk_bytes:short_reads.append(dict(offset=offset,bytes=count,ends_at_expected_EOF=offset+count==before.st_size))
                    offset+=count
            finally:view.release()
        after=os.fstat(fd);pathname=os.stat(path)
        if file_identity(before)!=file_identity(after) or file_identity(after)!=file_identity(pathname):
            raise RuntimeError('File generation/size/timestamps changed during direct verification')
        return digest.hexdigest(),dict(path=str(path),io_mode='O_RDONLY|O_DIRECT|O_CLOEXEC + preadv',
            cached_read_fallback=False,chunk_bytes=chunk_bytes,alignment_bytes=alignment,buffer_address_mod_alignment=address%alignment,
            bytes_read=offset,preadv_calls=calls,short_reads=short_reads,identity_before=file_identity(before),identity_after=file_identity(after),
            begin_ns=begin,end_ns=time.monotonic_ns())
    finally:os.close(fd)


def meminfo():
    raw=Path('/proc/meminfo').read_text();values={}
    for line in raw.splitlines():
        name,value=line.split(':',1);parts=value.split()
        if len(parts)==2 and parts[1]=='kB':values[name]=int(parts[0])*1024
    return dict(monotonic_ns=time.monotonic_ns(),raw=raw,bytes=values)


def main():
    p=argparse.ArgumentParser();p.add_argument('--input-freeze',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if args.output.exists():raise ValueError('New output path required')
    frozen_raw=args.input_freeze.read_bytes();frozen=json.loads(frozen_raw);expected=frozen['forward_library_sha256']
    if len(expected)!=2:raise ValueError('Exactly the two frozen cuBLAS DSOs required')
    result=dict(schema='e5-direct-sha256-probe-v1',status='FAIL',input_freeze_sha256=hashlib.sha256(frozen_raw).hexdigest(),files=[],
                scope='Read-only direct-I/O hash validation; memory deltas are diagnostics, not a causal guarantee or a resource-gate bypass')
    result['meminfo_before']=meminfo()
    try:
        for path,wanted in expected.items():
            record=dict(path=path,expected_sha256=wanted,meminfo_before=meminfo())
            try:
                observed,receipt=direct_sha256(path);record.update(receipt=receipt,actual_sha256=observed,status='PASS' if observed==wanted else 'FAIL')
                if observed!=wanted:raise ValueError('Direct hash differs from frozen SHA256')
            finally:record['meminfo_after']=meminfo();result['files'].append(record)
        result['status']='PASS'
    except BaseException as exc:result['error']=repr(exc)
    finally:
        result['meminfo_after']=meminfo();result['helper_sha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        with args.output.open('x') as stream:json.dump(result,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(status=result['status'],files=[dict(path=r['path'],status=r.get('status'),bytes=r.get('receipt',{}).get('bytes_read'),sha256=r.get('actual_sha256')) for r in result['files']],error=result.get('error'))),flush=True)
    raise SystemExit(0 if result['status']=='PASS' else 1)
if __name__=='__main__':main()
