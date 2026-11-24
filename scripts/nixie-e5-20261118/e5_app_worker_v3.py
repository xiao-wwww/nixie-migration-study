"""Real E5 PyTorch applications with explicit host barriers; no core control RPC.

This is correctness_instrumented_v1, not E6 performance mode. C constructs CPU
state before admission; its first CUDA operation follows the external arrival
and controller GPU permit. Native and Nixie use the same application work.
"""
import argparse
import ctypes
import gc
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
import time
import traceback

MIB=1024**2
PROMPTS=['The purpose of a scientific experiment is','A student opened the book and began',
    'The computer stores information using','In a small town near the river']


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def starttime():return int(Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19])


def run(args):
    root=args.root.resolve();folder=root/args.role;folder.mkdir()
    design=json.loads((root/'design.json').read_text());session=design['session_id'];seed=design['seeds'][args.role]
    if design.get('cohort')!='correctness_instrumented_v1':raise ValueError('Explicit instrumented cohort required')
    if design['A']['requests']!=48 or design['A']['tokens_per_request']!=16:raise ValueError('E5 fixed foreground work changed')
    training=design['training'];width=training['width'];batch=training['batch'];steps=training['steps']
    warmup=training['B_warmup_steps'];chunk_mib=training.get('hash_chunk_mib',8);evaluation=training.get('evaluation_samples',2048)
    if width not in (1024,2048,4096,6144,8192) or batch!=128 or steps!=64 or warmup not in (1,4) or not 1<=chunk_mib<=32 or not 1<=evaluation<=10000:
        raise ValueError('Outside the predeclared E5 candidate workload bounds')
    deadline=time.monotonic()+args.max_seconds;submit_thread=threading.get_ident();gpu_admitted=False
    def emit(event,**fields):
        value=dict(event=event,role=args.role,pid=os.getpid(),starttime_ticks=starttime(),seed=seed,session_id=session,
            monotonic_ns=time.monotonic_ns(),wall_ns=time.time_ns(),**fields)
        os.write(1,(json.dumps(value)+'\n').encode());return value
    def write(path,value):
        temporary=path.with_suffix(path.suffix+'.tmp')
        temporary.write_text(json.dumps(value,indent=2)+'\n');os.replace(temporary,path)
    def cancelled():
        if (root/'stop').exists() or time.monotonic()>deadline:raise RuntimeError('Controller cancellation or worker deadline')
    def wait(path):
        while not path.exists():cancelled();time.sleep(.001)
        value=json.loads(path.read_text())
        if value.get('session_id')!=session:raise RuntimeError('Barrier session mismatch: '+path.name)
        return value
    def permit(name):
        value=wait(root/name)
        if value.get('allow') is not True or value.get('role')!=args.role:raise RuntimeError('Invalid role permission: '+name)
        if type(value.get('monotonic_ns')) is not int or value['monotonic_ns']>time.monotonic_ns():raise RuntimeError('Permission timestamp missing/from future: '+name)
        return value
    # Set CUDA configuration strings before imports; no CUDA API is called here.
    if os.environ.get('CUBLAS_WORKSPACE_CONFIG')!=':4096:8':raise RuntimeError('Required deterministic cuBLAS workspace configuration missing')
    import numpy as np
    import torch
    torch.set_num_threads(1);torch.set_num_interop_threads(1)
    torch.random.default_generator.manual_seed(seed)  # CPU generator only.
    torch.autograd.set_multithreading_enabled(False)
    torch.backends.cuda.matmul.allow_tf32=False;torch.backends.cudnn.allow_tf32=False
    torch.use_deterministic_algorithms(True)
    if getattr(torch.cuda,'_initialized',False):raise RuntimeError('Unexpected CUDA initialization before CPU preload')
    def memory():
        if not gpu_admitted:raise RuntimeError('GPU memory query before admission')
        return dict(allocated_bytes=torch.cuda.memory_allocated(),reserved_bytes=torch.cuda.memory_reserved(),
            peak_allocated_bytes=torch.cuda.max_memory_allocated(),peak_reserved_bytes=torch.cuda.max_memory_reserved())
    def stream_scope(phase):
        if not gpu_admitted or threading.get_ident()!=submit_thread:raise RuntimeError('CUDA submission outside admitted application thread')
        current=torch.cuda.current_stream();default=torch.cuda.default_stream()
        if current.cuda_stream!=default.cuda_stream:raise RuntimeError('Application current stream is not default')
        return dict(phase=phase,application_thread=submit_thread,current_stream=int(current.cuda_stream),
            default_stream=int(default.cuda_stream),library_internal_stream_scope='UNPROVEN_REQUIRES_RAW_BACKEND_AUDIT')
    def bindings():
        class DlInfo(ctypes.Structure):
            _fields_=[('fname',ctypes.c_char_p),('fbase',ctypes.c_void_p),('sname',ctypes.c_char_p),('saddr',ctypes.c_void_p)]
        process=ctypes.CDLL(None);dladdr=process.dladdr;dladdr.argtypes=[ctypes.c_void_p,ctypes.POINTER(DlInfo)];dladdr.restype=ctypes.c_int
        records={};library_hashes={}
        for name in ['cudaMalloc','cudaFree','cudaMemcpy','cudaLaunchKernel','cudaDeviceSynchronize','cublasSgemm_v2','cublasGemmEx','cublasSetStream_v2']:
            try:
                pointer=ctypes.cast(getattr(process,name),ctypes.c_void_p);info=DlInfo()
                if not dladdr(pointer,ctypes.byref(info)):raise RuntimeError('dladdr failed')
                path=Path(info.fname.decode()).resolve()
                if path not in library_hashes:library_hashes[path]=sha(path)
                records[name]=dict(path=str(path),file_sha256=library_hashes[path])
            except (AttributeError,OSError,RuntimeError) as error:records[name]=dict(unresolved=str(error))
        return records
    def storage_manifest(phase,model,optimizer=None):
        records=[]
        def record(name,tensor):
            if torch.is_tensor(tensor) and tensor.is_cuda:
                storage=tensor.untyped_storage();records.append(dict(name=name,pointer=storage.data_ptr(),bytes=storage.nbytes(),shape=list(tensor.shape),dtype=str(tensor.dtype)))
        for name,tensor in model.named_parameters():record('parameter.'+name,tensor);record('gradient.'+name,tensor.grad)
        for name,tensor in model.named_buffers():record('buffer.'+name,tensor)
        if optimizer:
            for index,state in enumerate(optimizer.state.values()):
                for name,tensor in state.items():record(f'optimizer.{index}.{name}',tensor)
        value=emit('storage_manifest',phase=phase,storages=records,**memory());write(folder/(phase+'.storages.json'),value);return value
    def state_checkpoint(phase,model,optimizer,completed_steps):
        begin=time.monotonic_ns();stream_scope(phase);torch.cuda.synchronize();digest=hashlib.sha256();tensor_rows=[];scalar_rows=[]
        def visit(value,name,target):
            if torch.is_tensor(value):
                header=str((str(value.dtype),tuple(value.shape))).encode();target.update(header);individual=hashlib.sha256()
                flat=value.detach().reshape(-1);elements=max(1,chunk_mib*MIB//value.element_size());total=0
                for offset in range(0,flat.numel(),elements):
                    cancelled();raw=flat[offset:offset+elements].cpu().contiguous().numpy().tobytes();target.update(raw);individual.update(raw);total+=len(raw)
                tensor_rows.append(dict(name=name,shape=list(value.shape),dtype=str(value.dtype),bytes=total,sha256=individual.hexdigest(),device=str(value.device)))
            elif isinstance(value,dict):
                for key in sorted(value,key=str):target.update(str(key).encode());visit(value[key],name+'.'+str(key),target)
            elif isinstance(value,(tuple,list)):
                for index,item in enumerate(value):visit(item,name+'.'+str(index),target)
            else:
                target.update(repr(value).encode());scalar_rows.append(dict(name=name,type=type(value).__name__,value_repr=repr(value)))
        visit(model.state_dict(),'model',digest);visit(optimizer.state_dict(),'optimizer',digest)
        grad=hashlib.sha256()
        for name,param in model.named_parameters():grad.update(name.encode());visit(param.grad,'gradient.'+name,grad)
        rng_records={}
        for label,state in [('cpu',torch.get_rng_state()),('cuda',torch.cuda.get_rng_state(0))]:
            raw=state.cpu().contiguous().numpy().tobytes();path=folder/(phase+'.'+label+'-rng.bin');path.write_bytes(raw)
            rng_records[label]=dict(file=str(path.relative_to(root)),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        value=emit('state_checkpoint',phase=phase,completed_steps=completed_steps,verification_start_ns=begin,
            verification_end_ns=time.monotonic_ns(),model_optimizer_sha256=digest.hexdigest(),gradient_sha256=grad.hexdigest(),
            tensors=tensor_rows,scalar_state=scalar_rows,rng=rng_records,data_order_sha256=order_sha256,
            data_cursor=(completed_steps*batch)%len(x),full_model_optimizer_visited=True,**memory())
        write(folder/(phase+'.checkpoint.json'),value);return value
    def images(name):
        raw=gzip.decompress((args.assets/'data/mnist'/name).read_bytes());magic,count,rows,cols=struct.unpack('>IIII',raw[:16])
        if magic!=2051 or len(raw)!=16+count*rows*cols:raise ValueError('Malformed MNIST images')
        return torch.from_numpy(np.frombuffer(raw,offset=16,dtype=np.uint8).copy()).reshape(count,rows*cols)
    def labels(name):
        raw=gzip.decompress((args.assets/'data/mnist'/name).read_bytes());magic,count=struct.unpack('>II',raw[:8])
        if magic!=2049 or len(raw)!=8+count:raise ValueError('Malformed MNIST labels')
        return torch.from_numpy(np.frombuffer(raw,offset=8,dtype=np.uint8).copy()).long()
    emit('cpu_preload_begin',backend=args.backend,torch_version=torch.__version__,cuda_build_version=torch.version.cuda,
        deterministic=True,tf32=False,adam_foreach=False,autograd_multithreading=False,cohort=design['cohort'])
    if args.role=='A':
        from transformers import AutoTokenizer,GPTNeoXForCausalLM
        model_manifest=json.loads((args.assets/'model-manifest.json').read_text());model_dir=Path(model_manifest['model_dir'])
        tokenizer=AutoTokenizer.from_pretrained(model_dir,local_files_only=True)
        model=GPTNeoXForCausalLM.from_pretrained(model_dir,local_files_only=True,torch_dtype=torch.float32,attn_implementation='eager').eval()
        cpu_inputs=[tokenizer(prompt,return_tensors='pt').input_ids[:,:64] for prompt in PROMPTS]
        assets=dict(model_manifest_sha256=sha(args.assets/'model-manifest.json'),revision=model_manifest['revision'])
        optimizer=None
    else:
        x=images('train-images-idx3-ubyte.gz');y=labels('train-labels-idx1-ubyte.gz');tx=images('t10k-images-idx3-ubyte.gz');ty=labels('t10k-labels-idx1-ubyte.gz')
        order=torch.randperm(len(x),generator=torch.Generator().manual_seed(seed+1000))
        order_bytes=np.asarray(order.contiguous().numpy(),dtype='<i8').tobytes()
        (folder/'data-order.bin').write_bytes(order_bytes);order_sha256=hashlib.sha256(order_bytes).hexdigest()
        eval_target_bytes=np.asarray(ty[:evaluation].contiguous().numpy(),dtype='<i8').tobytes()
        (folder/'eval-targets.bin').write_bytes(eval_target_bytes);eval_targets_sha256=hashlib.sha256(eval_target_bytes).hexdigest()
        model=torch.nn.Sequential(torch.nn.Linear(784,width),torch.nn.ReLU(),torch.nn.Linear(width,width),torch.nn.ReLU(),torch.nn.Linear(width,10))
        optimizer=None;assets=dict(data_manifest_sha256=sha(args.assets/'data-manifest.json'))
    if getattr(torch.cuda,'_initialized',False) or any(p.is_cuda for p in model.parameters()):raise RuntimeError('CPU preload touched CUDA')
    numerical_profile=dict(schema='e5-numerical-profile-v1',role=args.role,seed=seed,cohort=design['cohort'],
        torch_version=torch.__version__,cuda_build_version=torch.version.cuda,numpy_version=np.__version__,
        dtype='torch.float32',deterministic_algorithms=True,tf32=False,assets=assets)
    if args.role=='A':numerical_profile.update(requests=48,tokens_per_request=16,prompts=PROMPTS,
        input_token_ids=[value.reshape(-1).tolist() for value in cpu_inputs],decode='greedy_argmax',use_cache=True,attention='eager',warmup='one forward on prompt0 before epoch')
    else:numerical_profile.update(width=width,batch=batch,total_optimizer_steps=64,
        pre_epoch_steps=warmup if args.role=='B' else 0,evaluation_samples=evaluation,data_order_seed=seed+1000,data_order_sha256=order_sha256,
        data_order_file='data-order.bin',data_order_bytes=len(order_bytes),eval_targets_file='eval-targets.bin',
        eval_targets_bytes=len(eval_target_bytes),eval_targets_sha256=eval_targets_sha256,integer_evidence_dtype='int64-little-endian',
        optimizer=dict(name='Adam',lr=.001,betas=[.9,.999],eps=1e-8,weight_decay=0,amsgrad=False,foreach=False),
        gradient_storage='zero_grad(set_to_none=False)',loss='cross_entropy')
    write(folder/'numerical-profile.json',numerical_profile);numerical_profile_sha256=sha(folder/'numerical-profile.json')
    cpu_ready=emit('cpu_ready',assets=assets,parameter_bytes=sum(p.numel()*p.element_size() for p in model.parameters()),cuda_initialized=False,
        numerical_profile_sha256=numerical_profile_sha256,application_cuda_api_calls=0,claim_scope='Application has not called CUDA; independently verify backend trace/registry for C')
    write(folder/'cpu-ready.json',cpu_ready)
    if args.role=='C':
        arrival=wait(root/'C-arrival.json');observed=time.monotonic_ns()
        if arrival.get('emitted_ns',-1)<arrival.get('scheduled_ns',0) or observed<arrival.get('emitted_ns',0):raise RuntimeError('C external arrival order invalid')
        write(folder/'arrival-observed.json',emit('arrival_observed',arrival=arrival,observed_ns=observed))
    gpu_permission=permit(args.role+'.gpu-allow.json')
    if args.role=='C' and gpu_permission['monotonic_ns']<arrival['emitted_ns']:raise RuntimeError('C GPU permission predates external arrival')
    cohort_config_hash=None
    if args.backend=='nixie':
        if os.environ.get('NIXIE_E5_COHORT')!='1' or os.environ.get('NIXIE_E5_ROLE')!=args.role or os.environ.get('NIXIE_BOUNDED_EVICTION'):
            raise RuntimeError('Expected new E5 cohort role; legacy bounded scope is not applicable')
        config_path=Path(os.environ['NIXIE_E5_MANIFEST'])
        if not config_path.is_absolute():raise RuntimeError('E5 manifest must be absolute')
        config=json.loads(config_path.read_text());role_config=config['roles'][args.role]
        if config.get('session_id')!=session or config.get('sealed_scope')!='torch-primary-single-submit-cooperative-v1' or role_config.get('pid')!=os.getpid() or role_config.get('starttime_ticks')!=starttime():
            raise RuntimeError('New E5 core manifest does not bind the actual worker identity')
        cohort_config_hash=sha(config_path)
    admission=time.monotonic_ns();gpu_admitted=True
    write(folder/'gpu-admission-observed.json',emit('gpu_admission_observed',permission=gpu_permission,admission_ns=admission))
    # The first application CUDA calls are deliberately below the admission barrier.
    first_cuda_begin=time.monotonic_ns();torch.cuda.set_device(0);first_cuda_end=time.monotonic_ns()
    write(folder/'first-cuda.json',emit('first_cuda_call',api='torch.cuda.set_device',call_start_ns=first_cuda_begin,call_end_ns=first_cuda_end))
    torch.cuda.manual_seed_all(seed)
    model=model.cuda();torch.cuda.synchronize()
    cuda_ready=emit('cuda_initialized',device=torch.cuda.get_device_name(),bindings=bindings(),cohort_config_sha256=cohort_config_hash,**stream_scope('gpu_init'),**memory())
    write(folder/'cuda-identity.json',cuda_ready)
    if args.role=='A':
        inputs=[value.cuda() for value in cpu_inputs]
        with torch.inference_mode():
            warm_output=model(inputs[0],use_cache=True)
        torch.cuda.synchronize();del warm_output
        storage_manifest('warm-ready',model)
        write(folder/'ready.json',emit('warm_ready',**stream_scope('A_warm_ready'),**memory()))
        go=wait(root/'measure-go.json');epoch=go['epoch_ns'];request_rows=[];(folder/'logits').mkdir()
        for request_id in range(48):
            arrival=wait(root/'arrivals'/f'{request_id:04d}.json');visible=time.monotonic_ns()
            if arrival.get('request_id')!=request_id or arrival.get('prompt_id')!=request_id%4 or arrival.get('scheduled_ns',0)<epoch or arrival.get('emitted_ns',0)<arrival['scheduled_ns']:
                raise RuntimeError('Foreground arrival identity/order differs')
            start=time.monotonic_ns();stream_scope('A_request');inp=inputs[request_id%4];past=None;tokens=[];token_rows=[]
            raw_path=folder/'logits'/f'request-{request_id:04d}.bin';offset=0
            with raw_path.open('xb') as raw_file,torch.inference_mode():
                for token_index in range(16):
                    begin=time.monotonic_ns();out=model(input_ids=inp,past_key_values=past,use_cache=True);forward_return=time.monotonic_ns()
                    inp=out.logits[:,-1,:].argmax(-1,keepdim=True);past=out.past_key_values;token=int(inp.item());token_end=time.monotonic_ns()
                    verify_begin=time.monotonic_ns();logits=out.logits[:,-1,:].detach().cpu().contiguous().numpy()
                    raw=logits.tobytes();raw_file.write(raw);raw_file.flush();digest=hashlib.sha256(raw).hexdigest();verify_end=time.monotonic_ns()
                    record=emit('token_complete',request_id=request_id,token_index=token_index,token_id=token,forward_start_ns=begin,
                        forward_return_ns=forward_return,token_end_ns=token_end,output_verify_start_ns=verify_begin,output_verify_end_ns=verify_end,
                        raw_file=str(raw_path.relative_to(root)),raw_offset=offset,raw_bytes=len(raw),dtype=str(logits.dtype),shape=list(logits.shape),full_logits_sha256=digest)
                    token_rows.append(record);tokens.append(token);offset+=len(raw)
            file_digest=sha(raw_path);done=time.monotonic_ns();row=emit('request_complete',request_id=request_id,prompt_id=request_id%4,
                scheduled_ns=arrival['scheduled_ns'],emitted_ns=arrival['emitted_ns'],visible_ns=visible,service_start_ns=start,done_ns=done,
                generated_token_ids=tokens,token_records=token_rows,input_token_ids=cpu_inputs[request_id%4].reshape(-1).tolist(),
                output_tokens=16,raw_logits_file=str(raw_path.relative_to(root)),raw_logits_bytes=offset,raw_logits_sha256=file_digest,
                ttft_verified_ms=(token_rows[0]['output_verify_end_ns']-arrival['scheduled_ns'])/1e6,
                tpot_verified_ms=(token_rows[-1]['output_verify_end_ns']-token_rows[0]['output_verify_end_ns'])/15e6,
                e2e_ms=(done-arrival['scheduled_ns'])/1e6,queue_ms=(start-arrival['scheduled_ns'])/1e6,**memory())
            request_rows.append(row);write(folder/f'request-{request_id:04d}.json',row)
            with (folder/'requests.jsonl').open('a') as log:log.write(json.dumps(row)+'\n')
            del out,past,inp,logits,raw
        compute_end=time.monotonic_ns();result=dict(status='PASS',role='A',seed=seed,completed_requests=48,tokens_per_request=16,
            request_log='A/requests.jsonl',model_revision=model_manifest['revision'],compute_end_ns=compute_end,
            output_validation_in_service=True,**memory())
    else:
        optimizer=torch.optim.Adam(model.parameters(),lr=.001,betas=(.9,.999),eps=1e-8,weight_decay=0,amsgrad=False,foreach=False)
        initial=state_checkpoint('initial',model,optimizer,0);losses=[];step_rows=[]
        def training_step(step):
            cancelled();scope=stream_scope('training_step');begin=time.monotonic_ns()
            index=order[(torch.arange(batch)+step*batch)%len(x)];cpu_x=x[index].float().div_(255);cpu_y=y[index]
            input_digest=hashlib.sha256(cpu_x.contiguous().numpy().tobytes()).hexdigest()
            target_digest=hashlib.sha256(cpu_y.contiguous().numpy().tobytes()).hexdigest()
            index_digest=hashlib.sha256(index.contiguous().numpy().tobytes()).hexdigest()
            batch_x=cpu_x.cuda();batch_y=cpu_y.cuda()
            logits=model(batch_x);loss=torch.nn.functional.cross_entropy(logits,batch_y);optimizer.zero_grad(set_to_none=False)
            loss.backward();optimizer.step();torch.cuda.synchronize();value=float(loss.item());done=time.monotonic_ns()
            if not np.isfinite(value):raise RuntimeError('Nonfinite training loss')
            losses.append(value);record=emit('optimizer_step',step=step+1,samples=(step+1)*batch,loss=value,step_start_ns=begin,step_end_ns=done,completed_ns=done,
                batch_input_sha256=input_digest,batch_target_sha256=target_digest,batch_indices_sha256=index_digest,**scope,**memory())
            step_rows.append(record)
            with (folder/'steps.jsonl').open('a') as log:log.write(json.dumps(record)+'\n')
            if step==0:
                storage_manifest('first-optimizer-state-ready',model,optimizer)
                write(folder/'first-step-ready.json',emit('first_optimizer_state_ready',completed_steps=1,optimizer_materialized=True,**memory()))
        if args.role=='B':
            for step in range(warmup):training_step(step)
            pre_epoch=state_checkpoint('pre-epoch',model,optimizer,warmup);storage_manifest('warm-ready',model,optimizer)
            host_hold_begin=time.monotonic_ns()
            write(folder/'host-hold-begin.json',emit('host_hold_begin',completed_steps=warmup,host_hold_begin_ns=host_hold_begin,
                reason='Constructed cooperative checkpoint; not natural in-flight background preemption'))
            write(folder/'ready.json',emit('warm_ready',completed_steps=warmup,optimizer_materialized=True,checkpoint_sha256=sha(folder/'pre-epoch.checkpoint.json'),**memory()))
            wait(root/'measure-go.json');permission=permit('B.work-allow.json')
            host_hold_end=time.monotonic_ns()
            write(folder/'host-hold-end.json',emit('host_hold_end',host_hold_begin_ns=host_hold_begin,host_hold_end_ns=host_hold_end,permission=permission))
            # Identical second full-state readback in wait/global/local modes.
            resumed=state_checkpoint('post-release-before-compute',model,optimizer,warmup)
            if any(pre_epoch[key]!=resumed[key] for key in ('model_optimizer_sha256','gradient_sha256','data_order_sha256','data_cursor')) or any(pre_epoch['rng'][key]['sha256']!=resumed['rng'][key]['sha256'] for key in ('cpu','cuda')):
                raise RuntimeError('Held/restored full training state, RNG or cursor changed')
            write(folder/'work-release-observed.json',emit('work_release_observed',permission=permission,completed_steps=warmup,
                checkpoint_model_optimizer_sha256=resumed['model_optimizer_sha256']))
            first_step=warmup
        else:
            storage_manifest('gpu-ready',model,optimizer)
            write(folder/'ready.json',emit('gpu_ready',completed_steps=0,optimizer_materialized=False,state_scope='Model ready; complete Adam state begins after first effective optimizer step',**memory()));first_step=0
        training_begin=time.monotonic_ns()
        for step in range(first_step,64):training_step(step)
        compute_end=time.monotonic_ns();write(folder/'compute-done.json',emit('compute_done',completed_steps=64,compute_end_ns=compute_end,**memory()))
        validation_begin=time.monotonic_ns();model.eval();predictions=[]
        with torch.inference_mode():
            for index in range(0,evaluation,batch):
                cancelled();end=min(index+batch,evaluation)
                predictions.extend(model(tx[index:end].float().div_(255).cuda()).argmax(-1).cpu().tolist())
        prediction_bytes=np.asarray(predictions,dtype='<i8').tobytes();(folder/'eval-predictions.bin').write_bytes(prediction_bytes)
        correct=sum(int(prediction==int(label)) for prediction,label in zip(predictions,ty[:evaluation]));final=state_checkpoint('final',model,optimizer,64)
        if final['model_optimizer_sha256']==initial['model_optimizer_sha256']:raise RuntimeError('Training full state did not change')
        write(folder/'losses.json',losses);validation_end=time.monotonic_ns()
        result=dict(status='PASS',role=args.role,seed=seed,width=width,batch=batch,steps=64,effective_samples=64*batch,
            pre_epoch_steps=warmup if args.role=='B' else 0,post_release_steps=64-first_step,training_begin_ns=training_begin,compute_end_ns=compute_end,
            validation_begin_ns=validation_begin,validation_end_ns=validation_end,initial_state_sha256=initial['model_optimizer_sha256'],
            final_state_sha256=final['model_optimizer_sha256'],final_gradient_sha256=final['gradient_sha256'],loss_sha256=hashlib.sha256(json.dumps(losses).encode()).hexdigest(),
            evaluation_samples=evaluation,test_accuracy=correct/evaluation,eval_predictions_sha256=hashlib.sha256(prediction_bytes).hexdigest(),
            eval_predictions_file=str((folder/'eval-predictions.bin').relative_to(root)),eval_predictions_bytes=len(prediction_bytes),
            eval_targets_file=str((folder/'eval-targets.bin').relative_to(root)),eval_targets_bytes=len(eval_target_bytes),eval_targets_sha256=eval_targets_sha256,
            data_order_file=str((folder/'data-order.bin').relative_to(root)),data_order_bytes=len(order_bytes),data_order_sha256=order_sha256,
            quality_gate='64 finite ordered updates; complete model/optimizer and gradient state versus fresh Native reference; accuracy reported without posthoc threshold',**memory())
        if args.role=='B':result.update(host_hold_begin_ns=host_hold_begin,host_hold_end_ns=host_hold_end)
    result['numerical_profile_sha256']=numerical_profile_sha256
    write(folder/'computation-result.json',result)
    finish=emit('finish_ready',status='PASS',result=result,application_thread=submit_thread,**memory());write(folder/'finish-ready.json',finish)
    exit_permission=permit(args.role+'.exit-allow.json');release_begin=time.monotonic_ns()
    emit('exit_release_observed',permission=exit_permission,release_begin_ns=release_begin)
    if args.role=='A':del inputs,cpu_inputs
    del model,optimizer
    gc.collect();torch.cuda.synchronize();torch.cuda.empty_cache();torch.cuda.synchronize()
    released=emit('gpu_release_candidate',release_begin_ns=release_begin,release_end_ns=time.monotonic_ns(),
        proof_scope='Allocator counters are diagnostics only; real exit0 plus daemon client/handle drain is required by controller',**memory())
    write(folder/'gpu-release-candidate.json',released)
    result.update(pid=os.getpid(),starttime_ticks=starttime(),session_id=session,release_candidate_ns=released['monotonic_ns'],
        result_written_ns=time.monotonic_ns(),real_exit_not_observable_by_worker=True)
    write(folder/'result.json',result);emit('worker_return',status='PASS')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True);parser.add_argument('--assets',type=Path,required=True)
    parser.add_argument('--role',choices=['A','B','C'],required=True);parser.add_argument('--backend',choices=['native','nixie'],required=True)
    parser.add_argument('--max-seconds',type=float,default=300)
    args=parser.parse_args()
    try:run(args)
    except BaseException:
        error=traceback.format_exc();folder=args.root/args.role
        if folder.is_dir():(folder/'failure.txt').write_text(error)
        traceback.print_exc();raise
