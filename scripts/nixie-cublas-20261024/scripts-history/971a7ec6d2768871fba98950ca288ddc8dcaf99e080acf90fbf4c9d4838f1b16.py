"""Instrumented real-application correctness pilot; not a performance benchmark."""
import argparse,gzip,hashlib,json,os,struct,time,traceback
from pathlib import Path
import numpy as np
import torch

p=argparse.ArgumentParser();p.add_argument('--kind',choices=['llm','train'],required=True);p.add_argument('--run-dir',type=Path,required=True)
p.add_argument('--assets',type=Path,required=True);p.add_argument('--seed',type=int,required=True);p.add_argument('--steps',type=int,default=4096);p.add_argument('--resume-half',action='store_true')
p.add_argument('--backend',choices=['native','nixie'],default='native')
a=p.parse_args();d=a.run_dir;d.mkdir(parents=True,exist_ok=True)
torch.set_num_threads(1);torch.set_num_interop_threads(1);torch.manual_seed(a.seed);torch.cuda.manual_seed_all(a.seed)
torch.backends.cuda.matmul.allow_tf32=False;torch.backends.cudnn.allow_tf32=False;torch.use_deterministic_algorithms(True)
torch.autograd.set_multithreading_enabled(False)
def emit(event,**kw):
    r=dict(event=event,monotonic_ns=time.monotonic_ns(),wall_ns=time.time_ns(),pid=os.getpid(),kind=a.kind,seed=a.seed,**kw)
    os.write(1,(json.dumps(r)+'\n').encode());return r
def write(name,obj):(d/name).write_text(json.dumps(obj,indent=2)+'\n')
def storages(phase,model,opt=None):
    records=[]
    for name,t in model.named_parameters():
        if t.is_cuda:records.append(dict(name='parameter.'+name,ptr=t.untyped_storage().data_ptr(),bytes=t.untyped_storage().nbytes()))
    if opt:
        for index,state in enumerate(opt.state.values()):
            for name,t in state.items():
                if torch.is_tensor(t) and t.is_cuda:records.append(dict(name=f'optimizer.{index}.{name}',ptr=t.untyped_storage().data_ptr(),bytes=t.untyped_storage().nbytes()))
    emit('storage_manifest',phase=phase,storages=records)
def wait_start():
    write(a.kind+'.ready.json',emit('ready',allocated_bytes=torch.cuda.memory_allocated(),reserved_bytes=torch.cuda.memory_reserved()))
    limit=time.monotonic()+90
    while not (d/'go.json').exists():
        if time.monotonic()>limit:raise TimeoutError('GO timeout')
        time.sleep(.01)
    return json.loads((d/'go.json').read_text())
def statehash(model,opt):
    h=hashlib.sha256()
    def visit(x):
        if torch.is_tensor(x):h.update(str((str(x.dtype),tuple(x.shape))).encode());h.update(x.detach().cpu().contiguous().numpy().tobytes())
        elif isinstance(x,dict):
            for k in sorted(x,key=str):h.update(str(k).encode());visit(x[k])
        elif isinstance(x,(tuple,list)):
            for v in x:visit(v)
        else:h.update(repr(x).encode())
    visit(model.state_dict());visit(opt.state_dict());return h.hexdigest()
def train():
    def images(name):
        data=gzip.decompress((a.assets/'data/mnist'/name).read_bytes());magic,n,r,c=struct.unpack('>IIII',data[:16]);assert magic==2051
        return torch.from_numpy(np.frombuffer(data,offset=16,dtype=np.uint8).copy()).reshape(n,r*c).float().div_(255)
    def labels(name):
        data=gzip.decompress((a.assets/'data/mnist'/name).read_bytes());magic,n=struct.unpack('>II',data[:8]);assert magic==2049
        return torch.from_numpy(np.frombuffer(data,offset=8,dtype=np.uint8).copy()).long()
    x=images('train-images-idx3-ubyte.gz');y=labels('train-labels-idx1-ubyte.gz')
    tx=images('t10k-images-idx3-ubyte.gz');ty=labels('t10k-labels-idx1-ubyte.gz')
    order=torch.randperm(len(x),generator=torch.Generator().manual_seed(a.seed+1000))
    def create():
        m=torch.nn.Sequential(torch.nn.Linear(784,256),torch.nn.ReLU(),torch.nn.Linear(256,128),torch.nn.ReLU(),torch.nn.Linear(128,10)).cuda()
        return m,torch.optim.Adam(m.parameters(),lr=.001)
    m,opt=create();initial=statehash(m,opt);storages('ready',m,opt);go=wait_start();start=time.monotonic_ns();first_loss=None;step_times=[];resumed=False
    for step in range(a.steps):
        t=time.monotonic_ns();idx=order[(torch.arange(128)+step*128)%len(x)]
        logits=m(x[idx].cuda());loss=torch.nn.functional.cross_entropy(logits,y[idx].cuda())
        opt.zero_grad(set_to_none=True);loss.backward();opt.step();torch.cuda.synchronize();done=time.monotonic_ns();value=loss.item()
        if first_loss is None:first_loss=value
        step_times.append(done);emit('optimizer_step',step=step+1,samples=(step+1)*128,loss=value,step_ns=done-t)
        if step==0:storages('after_first_optimizer_step',m,opt)
        if a.resume_half and step+1==a.steps//2:
            before=statehash(m,opt);cp=d/'training-half.pt';rng=torch.get_rng_state();cuda_rng=torch.cuda.get_rng_state_all()
            torch.save(dict(model=m.state_dict(),optimizer=opt.state_dict(),step=step+1,rng=rng,cuda_rng=cuda_rng),cp)
            emit('storage_invalidate',phase='checkpoint_recreate')
            del m,opt
            m,opt=create();saved=torch.load(cp,map_location='cpu',weights_only=True);m.load_state_dict(saved['model']);opt.load_state_dict(saved['optimizer'])
            torch.set_rng_state(saved['rng']);torch.cuda.set_rng_state_all(saved['cuda_rng']);assert saved['step']==step+1
            after=statehash(m,opt);assert before==after,'checkpoint model/optimizer mismatch'
            resumed=True;emit('checkpoint_restored',step=step+1,state_sha256=after,checkpoint_sha256=hashlib.sha256(cp.read_bytes()).hexdigest())
            storages('checkpoint_restored',m,opt)
    finish=time.monotonic_ns();m.eval();correct=0
    with torch.inference_mode():
        for idx in range(0,len(tx),256):correct+=int((m(tx[idx:idx+256].cuda()).argmax(-1).cpu()==ty[idx:idx+256]).sum())
    accuracy=correct/len(tx);final=statehash(m,opt)
    assert np.isfinite(value) and accuracy>.80,'Training did not demonstrate valid learning'
    out=emit('complete',success=True,steps=a.steps,effective_samples=a.steps*128,elapsed_s=(finish-start)/1e9,
        samples_per_s=a.steps*128/((finish-start)/1e9),max_no_progress_ms=max(b-c for c,b in zip([start]+step_times[:-1],step_times))/1e6,
        initial_loss=first_loss,last_loss=value,test_accuracy=accuracy,initial_state_sha256=initial,final_state_sha256=final,
        resumed_half=resumed,peak_allocated_bytes=torch.cuda.max_memory_allocated(),peak_reserved_bytes=torch.cuda.max_memory_reserved(),start_ns=start,end_ns=finish)
    write('train.result.json',out)
def llm():
    from transformers import AutoTokenizer,GPTNeoXForCausalLM
    manifest=json.loads((a.assets/'model-manifest.json').read_text());modeldir=manifest['model_dir']
    tok=AutoTokenizer.from_pretrained(modeldir,local_files_only=True)
    model=GPTNeoXForCausalLM.from_pretrained(modeldir,local_files_only=True,torch_dtype=torch.float32,attn_implementation='eager').cuda().eval()
    prompts=['The purpose of a scientific experiment is','A student opened the book and began','The computer stores information using','In a small town near the river']
    ids=[tok(s,return_tensors='pt').input_ids[:,:64].cuda() for s in prompts]
    with torch.inference_mode():model(ids[0],use_cache=True)
    torch.cuda.synchronize();storages('ready',model);go=wait_start();count=go['requests'];seen=set();rows=[];deadline=time.monotonic()+90
    while len(rows)<count:
        if time.monotonic()>deadline:raise TimeoutError('Request stream timeout')
        queue=d/'arrivals.jsonl'
        pending=[]
        if queue.exists():
            for line in queue.read_text().splitlines():
                try:r=json.loads(line)
                except json.JSONDecodeError:continue
                if r['request_id'] not in seen:pending.append(r)
        if not pending:time.sleep(.001);continue
        for req in pending:
            seen.add(req['request_id']);start=time.monotonic_ns();inp=ids[req['prompt_id']];past=None;tokens=[];token_times=[];logit_hashes=[]
            with torch.inference_mode():
                for i in range(16):
                    out=model(input_ids=inp,past_key_values=past,use_cache=True)
                    inp=out.logits[:,-1,:].argmax(-1,keepdim=True);past=out.past_key_values
                    token=int(inp.item());tokens.append(token);token_times.append(time.monotonic_ns())
                    logit_hashes.append(hashlib.sha256(out.logits[:,-1,:].cpu().contiguous().numpy().tobytes()).hexdigest())
            done=time.monotonic_ns();row=emit('request_done',**req,service_start_ns=start,done_ns=done,generated_token_ids=tokens,
                input_tokens=int(ids[req['prompt_id']].numel()),output_tokens=16,ttft_ms=(token_times[0]-req['arrival_ns'])/1e6,
                tpot_ms=(token_times[-1]-token_times[0])/15e6,e2e_ms=(done-req['arrival_ns'])/1e6,queue_ms=(start-req['arrival_ns'])/1e6,
                token_timestamps_ns=token_times,full_logits_sha256_each_token=logit_hashes)
            rows.append(row)
    write('llm.result.json',emit('complete',success=True,requests=rows,completed=len(rows),model_revision=manifest['revision'],
        peak_allocated_bytes=torch.cuda.max_memory_allocated(),peak_reserved_bytes=torch.cuda.max_memory_reserved()))
try:
    emit('initialize',torch_version=torch.__version__,device=torch.cuda.get_device_name(),backend=a.backend,ld_preload=os.environ.get('LD_PRELOAD'),
        deterministic=True,tf32=False,autograd_multithreading=False,cohort='CUBLAS_CORRECTNESS_INSTRUMENTED_NOT_PERFORMANCE')
    train() if a.kind=='train' else llm()
except Exception as e:
    write(a.kind+'.failure.json',emit('failure',error=repr(e)));traceback.print_exc();raise
