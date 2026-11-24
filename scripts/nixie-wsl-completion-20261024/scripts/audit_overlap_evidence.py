"""CPU-only independent checksum and source integrity audit of completed runs."""
import argparse,hashlib,json,time
from pathlib import Path

MOD=1<<64
def mul(a,b):
    return tuple(sum(a[i*2+k]*b[k*2+j] for k in range(2))%MOD for i in range(2) for j in range(2))
def transform(steps):
    # Independent homogeneous 2x2 matrix formulation; no worker code imported.
    matrix=(2862933555777941757,3037000493,0,1);acc=(1,0,0,1)
    while steps:
        if steps&1:acc=mul(acc,matrix)
        matrix=mul(matrix,matrix);steps//=2
    return acc

def audit(result_path):
    r=json.loads(result_path.read_text());errors=[];count=0;cache={};folder=result_path.parent
    if r.get('status')!='PASS':return dict(path=str(result_path),status='NOT_PASS_NO_CHECKSUM_CLAIM')
    compiler=r['metadata']['compiler']
    for filename,key in [('device_overlap.cu','source_sha256'),('device_overlap.cubin','cubin_sha256')]:
        if hashlib.sha256((folder/filename).read_bytes()).hexdigest()!=compiler[key]:errors.append(filename+' hash mismatch')
    for k in r['kernels']:
        value=k['tag']+1;last=0
        for timestamp,sm,actual,iterations in k['samples']:
            delta=iterations-last
            if delta<=0:errors.append('Nonpositive iteration delta');break
            if delta not in cache:cache[delta]=transform(delta*128)
            m=cache[delta];value=(m[0]*value+m[1])%MOD
            if value!=actual:errors.append('Independent matrix checksum mismatch');break
            count+=1;last=iterations
    return dict(path=str(result_path),status='INDEPENDENT_CHECKSUM_AND_CUBIN_PASS' if not errors else 'FAIL',
        sample_checks=count,kernels=len(r['kernels']),errors=errors,result_sha256=hashlib.sha256(result_path.read_bytes()).hexdigest())

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',type=Path,default=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024'))
    p.add_argument('--output',type=Path,required=True);a=p.parse_args();rows=[]
    for pattern in ['overlap-runs/*/payload/task*/result.json','cupti-runs/*/payload/task*/workload/result.json','cupti-runs/*/payload/workload/result.json','overlap-runs/*/task*/result.json','cupti-runs/*/task*/workload/result.json','cupti-runs/*/workload/result.json']:
        for path in sorted(a.base.glob(pattern)):rows.append(audit(path))
    result=dict(timestamp_ns=time.time_ns(),gpu_actions=False,source_script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        methodology='Independent 2x2 homogeneous integer matrix powers modulo 2^64; all stored sample checksums replayed. Every original CUDA source/cubin hash checked. Existing result files read-only.',
        records=rows,total_samples=sum(x.get('sample_checks',0) for x in rows),failures=[x['path'] for x in rows if x['status']=='FAIL'])
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(dict(results=len(rows),samples=result['total_samples'],failures=result['failures'],output=str(a.output))))
