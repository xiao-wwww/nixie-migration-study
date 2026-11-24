"""Real MNIST FP32/Adam capacity characterization; no dummy allocations.

Writes JOB.ready.json then waits for go.json. Optional --staged requires the
launcher to create JOB.stage-N.allow.json for each announced allocation phase.
Every approval must contain {"allow": true}; it is not a measurement itself.
The controller owns physical GPU/RAM monitoring and admission. CUDA meminfo is
deliberately not used as physical evidence because Nixie can virtualize it.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import time
import traceback

from capacity_math import mlp_sizes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--job', default='train')
    parser.add_argument('--width', type=int, required=True)
    parser.add_argument('--batch', type=int, default=128)
    parser.add_argument('--steps', type=int, default=64)
    parser.add_argument('--seed', type=int, default=20)
    parser.add_argument('--backend', choices=['native', 'nixie'], default='native')
    parser.add_argument('--staged', action='store_true')
    parser.add_argument('--hold-after-first-step', action='store_true',
                        help='retain trained model/Adam after first update until JOB.continue.json')
    parser.add_argument('--trim-after-first-step', action='store_true',
                        help='native only: prove unchanged live state around releasing inactive CUDA allocator cache')
    parser.add_argument('--wait-seconds', type=float, default=180)
    parser.add_argument('--hash-chunk-mib', type=int, default=8)
    parser.add_argument('--evaluation-samples', type=int, default=2048)
    a = parser.parse_args()
    if a.backend != 'native' or a.width != 10240 or a.steps != 32:
        parser.error('this independently reviewed pilot requires native, width 10240, exactly 32 steps')
    if not a.job.replace('-', '').replace('_', '').isalnum():
        parser.error('job must be alphanumeric with dash/underscore')
    if a.steps < 1 or not 1 <= a.hash_chunk_mib <= 32 or not 1 <= a.evaluation_samples <= 10000:
        parser.error('invalid steps/hash chunk/evaluation sample count')
    sizes = mlp_sizes(a.width, a.batch)
    # Scope guard prevents an accidental very large single model, not capacity evidence.
    if sizes['parameter_bytes'] > 1024 * 1024 * 1024:
        parser.error('model exceeds 1GiB parameter guard; use a separately reviewed design')
    d = a.run_dir
    d.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import torch
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(a.seed)
    torch.cuda.manual_seed_all(a.seed)
    torch.autograd.set_multithreading_enabled(False)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.use_deterministic_algorithms(True)

    def emit(event, **kw):
        row = dict(event=event, monotonic_ns=time.monotonic_ns(), wall_ns=time.time_ns(),
                   pid=os.getpid(), job=a.job, kind='train', seed=a.seed, **kw)
        os.write(1, (json.dumps(row) + '\n').encode())
        return row

    def write(name, value):
        target = d / (a.job + '.' + name + '.json')
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, indent=2) + '\n')
        temporary.replace(target)

    def memory():
        return dict(allocated_bytes=torch.cuda.memory_allocated(), reserved_bytes=torch.cuda.memory_reserved(),
                    peak_allocated_bytes=torch.cuda.max_memory_allocated(), peak_reserved_bytes=torch.cuda.max_memory_reserved())

    def cancelled():
        if (d / 'stop').exists() or (d / (a.job + '.stop')).exists():
            raise RuntimeError('controller cancellation requested')

    def wait(path):
        deadline = time.monotonic() + a.wait_seconds
        while not path.exists():
            cancelled()
            if time.monotonic() > deadline:
                raise TimeoutError('waiting for ' + path.name)
            time.sleep(.01)
        return json.loads(path.read_text())

    stage_number = 0

    def stage(name, estimated_increment_bytes, **kw):
        nonlocal stage_number
        stage_number += 1
        row = emit('allocation_stage_requested', stage=stage_number, name=name,
                   estimated_increment_bytes=estimated_increment_bytes, estimate_only=True,
                   external_approval_required=a.staged, **memory(), **kw)
        write('stage-' + str(stage_number) + '.request', row)
        if a.staged:
            approval = wait(d / (a.job + '.stage-' + str(stage_number) + '.allow.json'))
            if approval.get('allow') is not True:
                raise RuntimeError('controller declined allocation stage ' + name)
            emit('allocation_stage_approved', stage=stage_number, name=name, approval=approval)
        cancelled()

    def storages(phase, model, optimizer=None):
        rows = []
        for name, tensor in model.named_parameters():
            rows.append(dict(name='parameter.' + name, ptr=tensor.untyped_storage().data_ptr(),
                             bytes=tensor.untyped_storage().nbytes()))
            if tensor.grad is not None:
                rows.append(dict(name='gradient.' + name, ptr=tensor.grad.untyped_storage().data_ptr(),
                                 bytes=tensor.grad.untyped_storage().nbytes()))
        if optimizer is not None:
            for index, state in enumerate(optimizer.state.values()):
                for name, tensor in state.items():
                    if torch.is_tensor(tensor) and tensor.is_cuda:
                        rows.append(dict(name=f'optimizer.{index}.{name}', ptr=tensor.untyped_storage().data_ptr(),
                                         bytes=tensor.untyped_storage().nbytes()))
        emit('storage_manifest', phase=phase, storages=rows)

    def state_hash(model, optimizer):
        digest = hashlib.sha256()
        chunk = a.hash_chunk_mib * 1024 * 1024
        def visit(value):
            if torch.is_tensor(value):
                digest.update(str((str(value.dtype), tuple(value.shape))).encode())
                flat = value.detach().view(-1)
                elements = max(1, chunk // value.element_size())
                for offset in range(0, flat.numel(), elements):
                    cancelled()
                    digest.update(flat[offset:offset+elements].cpu().contiguous().numpy().tobytes())
            elif isinstance(value, dict):
                for key in sorted(value, key=str):
                    digest.update(str(key).encode())
                    visit(value[key])
            elif isinstance(value, (tuple, list)):
                for item in value:
                    visit(item)
            else:
                digest.update(repr(value).encode())
        visit(model.state_dict())
        visit(optimizer.state_dict())
        return digest.hexdigest()

    def trim_cache(model, optimizer):
        # This instrumentation does not alter tensors, optimizer state, RNG or updates.
        # Hash gradients separately because the original full-state hash excludes them.
        def gradient_hash():
            digest = hashlib.sha256()
            for name, parameter in model.named_parameters():
                digest.update(name.encode())
                if parameter.grad is None:
                    digest.update(b'None')
                    continue
                flat = parameter.grad.detach().view(-1)
                elements = a.hash_chunk_mib * 1024 * 1024 // flat.element_size()
                for offset in range(0, flat.numel(), elements):
                    cancelled()
                    digest.update(flat[offset:offset+elements].cpu().contiguous().numpy().tobytes())
            return digest.hexdigest()
        def physical():
            begin = time.monotonic_ns()
            query = subprocess.run(['/usr/lib/wsl/lib/nvidia-smi', '--query-gpu=memory.total,memory.used,memory.free',
                                    '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=3)
            if query.returncode != 0:
                raise RuntimeError('NVML cache-trim snapshot failed: ' + query.stderr)
            columns = query.stdout.strip().splitlines()[0].split(',')
            if len(columns) != 3:
                raise RuntimeError('invalid NVML cache-trim snapshot')
            return dict(begin_ns=begin, end_ns=time.monotonic_ns(), raw=query.stdout,
                        **dict(zip(['total_bytes','used_bytes','free_bytes'], [int(float(x.strip())*1024*1024) for x in columns])))
        def snapshot(phase):
            full = state_hash(model, optimizer)
            gradients = gradient_hash()
            storages(phase, model, optimizer)
            return dict(state_sha256=full, gradient_sha256=gradients, memory=memory(), physical=physical())
        torch.cuda.synchronize()
        before = snapshot('cache_trim_before')
        emit('cache_trim_begin', **before)
        torch.cuda.empty_cache()
        torch.cuda.synchronize()
        after = snapshot('cache_trim_after')
        if before['state_sha256'] != after['state_sha256'] or before['gradient_sha256'] != after['gradient_sha256']:
            raise AssertionError('cache trim changed live numerical state')
        if before['memory']['allocated_bytes'] != after['memory']['allocated_bytes']:
            raise AssertionError('cache trim changed live allocated bytes')
        write('cache-trim', emit('cache_trim_complete', before=before, after=after,
                                scope='inactive allocator cache only; all live model/gradient/Adam state retained'))

    def images(name):
        raw = gzip.decompress((a.assets / 'data/mnist' / name).read_bytes())
        magic, count, rows, cols = struct.unpack('>IIII', raw[:16])
        assert magic == 2051
        # Keep CPU data uint8; float conversion is per batch to limit host RAM.
        return torch.from_numpy(np.frombuffer(raw, offset=16, dtype=np.uint8).copy()).reshape(count, rows*cols)

    def labels(name):
        raw = gzip.decompress((a.assets / 'data/mnist' / name).read_bytes())
        magic, count = struct.unpack('>II', raw[:8])
        assert magic == 2049
        return torch.from_numpy(np.frombuffer(raw, offset=8, dtype=np.uint8).copy()).long()

    try:
        emit('initialize', width=a.width, batch=a.batch, steps=a.steps, backend=a.backend,
             torch_version=torch.__version__, cuda_version=torch.version.cuda,
             deterministic=True, tf32=False, autograd_multithreading=False, adam_foreach=False,
             hash_chunk_bytes=a.hash_chunk_mib*1024*1024,
             cohort='NATIVE_CACHE_AWARE_REAL_MNIST_SERIAL_COMPUTE', estimates=sizes,
             cpu_dataset_dtype='uint8', init_mode='layerwise_cpu_to_cuda', no_dummy_state=True)
        x = images('train-images-idx3-ubyte.gz')
        y = labels('train-labels-idx1-ubyte.gz')
        tx = images('t10k-images-idx3-ubyte.gz')
        ty = labels('t10k-labels-idx1-ubyte.gz')
        order = torch.randperm(len(x), generator=torch.Generator().manual_seed(a.seed+1000))
        layers = []
        for index, (inputs, outputs) in enumerate([(784, a.width), (a.width, a.width), (a.width, 10)]):
            stage('initialize_linear_' + str(index), sizes['layer_parameter_bytes'][index],
                  estimated_host_transient_bytes=sizes['layer_parameter_bytes'][index])
            layer = torch.nn.Linear(inputs, outputs)
            layer = layer.cuda()
            layers.append(layer)
            if index < 2:
                layers.append(torch.nn.ReLU())
            torch.cuda.synchronize()
            emit('allocation_stage_complete', stage=stage_number, name='initialize_linear_'+str(index), **memory())
        model = torch.nn.Sequential(*layers)
        optimizer = torch.optim.Adam(model.parameters(), lr=.001, foreach=False)
        initial = state_hash(model, optimizer)
        storages('ready', model, optimizer)
        write('ready', emit('ready', width=a.width, batch=a.batch, initial_state_sha256=initial, **memory()))
        wait(d / 'go.json')
        stage('first_training_step', sizes['estimated_first_step_increment_bytes'])
        start = time.monotonic_ns()
        step_times, losses = [], []
        for step in range(a.steps):
            cancelled()
            begin = time.monotonic_ns()
            index = order[(torch.arange(a.batch)+step*a.batch) % len(x)]
            inputs = x[index].float().div_(255).cuda()
            targets = y[index].cuda()
            logits = model(inputs)
            loss = torch.nn.functional.cross_entropy(logits, targets)
            # Keeping gradient storage stable simplifies complete lifetime attribution.
            optimizer.zero_grad(set_to_none=False)
            loss.backward()
            optimizer.step()
            torch.cuda.synchronize()
            value = float(loss.item())
            if not np.isfinite(value):
                raise AssertionError('nonfinite training loss')
            done = time.monotonic_ns()
            step_times.append(done)
            losses.append(value)
            emit('optimizer_step', step=step+1, samples=(step+1)*a.batch, loss=value,
                 step_ns=done-begin, **memory())
            if step == 0:
                storages('after_first_optimizer_step', model, optimizer)
                emit('allocation_stage_complete', stage=stage_number, name='first_training_step', **memory())
                if a.trim_after_first_step:
                    trim_cache(model, optimizer)
                if a.hold_after_first_step:
                    write('first-step-ready', emit('first_step_ready', **memory()))
                    wait(d / (a.job + '.continue.json'))
                    emit('first_step_released', **memory())
        finish = time.monotonic_ns()
        model.eval()
        correct = 0
        with torch.inference_mode():
            for index in range(0, a.evaluation_samples, a.batch):
                cancelled()
                end = min(index+a.batch, a.evaluation_samples)
                prediction = model(tx[index:end].float().div_(255).cuda()).argmax(-1).cpu()
                correct += int((prediction == ty[index:end]).sum())
        final = state_hash(model, optimizer)
        if final == initial:
            raise AssertionError('training state did not change')
        write('losses', losses)
        write('result', emit('complete', success=True, steps=a.steps, width=a.width, batch=a.batch,
              effective_samples=a.steps*a.batch, elapsed_s=(finish-start)/1e9,
              samples_per_s=a.steps*a.batch/((finish-start)/1e9),
              max_no_progress_ms=max(b-c for c,b in zip([start]+step_times[:-1],step_times))/1e6,
              initial_loss=losses[0], last_loss=losses[-1], test_accuracy=correct/a.evaluation_samples,
              evaluation_samples=a.evaluation_samples, quality_gate='finite updates and changed full state; accuracy reported, no posthoc threshold',
              initial_state_sha256=initial, final_state_sha256=final, loss_sha256=hashlib.sha256(json.dumps(losses).encode()).hexdigest(),
              start_ns=start, end_ns=finish, **memory()))
    except BaseException as error:
        write('failure', emit('failure', error=repr(error)))
        traceback.print_exc()
        raise


if __name__ == '__main__':
    main()
