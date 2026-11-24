"""Instrumented artificial residency-pressure fixture, not an application benchmark.

Exactly one 100 MiB wrapped cudaMalloc allocation; no PyTorch CUDA tensors.
Waits for go.json, holds pressure until release-pressure[.json], validates the
entire allocation, and frees it. The controller must also enforce its timeout
because an in-progress foreign CUDA call cannot be interrupted by Python.
"""
import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import traceback

from cublas_negative_fixture import fn, shared_object


MIB = 1024 * 1024
ALLOCATION_BYTES = 100 * MIB
BYTE_VALUE = 0xA5
DEADLINE_SECONDS = 150.0


def emit(event, **fields):
    row = dict(event=event, source="raw_pressure_fixture", kind="pressure",
               pid=os.getpid(), tid=threading.get_native_id(),
               monotonic_ns=time.monotonic_ns(), wall_ns=time.time_ns(), **fields)
    os.write(1, (json.dumps(row, sort_keys=True) + "\n").encode())
    return row


def write_json(folder, name, row):
    path = folder / name
    temporary = folder / (name + ".tmp")
    temporary.write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, path)


def run(folder):
    begun = time.monotonic()
    deadline = begun + DEADLINE_SECONDS
    if os.environ.get("NIXIE_HYBRID_MAX_ACTIVE") not in ("1", "2"):
        raise RuntimeError("raw pressure fixture requires Hybrid maxactive1/2")
    import torch
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.cuda.init()
    if torch.cuda.memory_allocated() != 0 or torch.cuda.memory_reserved() != 0:
        raise RuntimeError("unexpected PyTorch allocator residency before raw pressure allocation")
    emit("initialize", backend="nixie", torch_version=torch.__version__,
         ld_preload=os.environ.get("LD_PRELOAD"), managed_bytes=ALLOCATION_BYTES,
         torch_allocated_bytes=torch.cuda.memory_allocated(),
         torch_reserved_bytes=torch.cuda.memory_reserved(),
         deadline_s=DEADLINE_SECONDS, sleep_ms=5, byte_value=BYTE_VALUE,
         cohort="ARTIFICIAL_FULL_STATE_MIGRATION_PRESSURE_NOT_PERFORMANCE")
    process = C.CDLL(None)
    pointer = C.c_void_p
    specifications = {
        "cudaMalloc": [C.POINTER(pointer), C.c_size_t],
        "cudaMemset": [pointer, C.c_int, C.c_size_t],
        "cudaMemcpy": [pointer, pointer, C.c_size_t, C.c_int],
        "cudaDeviceSynchronize": [],
        "cudaFree": [pointer],
    }
    apis = {}
    calls = {name: 0 for name in specifications}
    for name, types in specifications.items():
        call = fn(process, name, types)
        address, path = shared_object(call)
        if Path(path).name != "libnixiesidecar.so":
            raise RuntimeError(f"{name} bypasses sidecar: {path}")
        apis[name] = call
        emit("api_binding", symbol=name, resolved_path=path, resolved_address=hex(address))

    def checked(name, *args, record=False):
        status = int(apis[name](*args))
        calls[name] += 1
        if record or status != 0:
            emit("api_status", symbol=name, observed_status=status, call_index=calls[name])
        if status != 0:
            raise RuntimeError(f"{name} call{calls[name]}: status{status}")

    allocation = pointer()
    complete = None
    try:
        checked("cudaMalloc", C.byref(allocation), ALLOCATION_BYTES, record=True)
        if not allocation.value:
            raise RuntimeError("cudaMalloc returned success with a null pointer")
        checked("cudaMemset", allocation, BYTE_VALUE, ALLOCATION_BYTES, record=True)
        checked("cudaDeviceSynchronize", record=True)
        ready = emit("ready", allocated_bytes=ALLOCATION_BYTES, allocation_ptr=allocation.value,
                     torch_allocated_bytes=torch.cuda.memory_allocated(),
                     torch_reserved_bytes=torch.cuda.memory_reserved(), api_calls=dict(calls))
        write_json(folder, "pressure.ready.json", ready)
        go_path = folder / "go.json"
        go_deadline = min(deadline, time.monotonic() + 90.0)
        while not go_path.exists():
            if time.monotonic() >= go_deadline:
                raise TimeoutError("pressure GO timeout")
            time.sleep(0.01)
        go = json.loads(go_path.read_text())
        start_ns = time.monotonic_ns()
        emit("started", go=go, start_ns=start_ns)
        iterations = 0
        last_progress = time.monotonic()
        release_markers = [folder / "release-pressure", folder / "release-pressure.json"]
        while not any(path.exists() for path in release_markers):
            if time.monotonic() >= deadline:
                raise TimeoutError("pressure release marker missing at 150-second deadline")
            checked("cudaMemset", allocation, BYTE_VALUE, ALLOCATION_BYTES)
            checked("cudaDeviceSynchronize")
            iterations += 1
            now = time.monotonic()
            if now - last_progress >= 1.0:
                emit("progress", iterations=iterations, elapsed_s=(time.monotonic_ns() - start_ns) / 1e9,
                     allocated_bytes=ALLOCATION_BYTES, api_calls=dict(calls), all_api_statuses_zero=True)
                last_progress = now
            time.sleep(0.005)
        release_ns = time.monotonic_ns()
        emit("release_observed", iterations=iterations,
             marker=[p.name for p in release_markers if p.exists()], release_ns=release_ns)
        # One host buffer avoids a second 100 MiB copy; hashlib consumes its
        # buffer directly. cudaMemcpyKind::DeviceToHost is the C enum value 2.
        host = bytearray(ALLOCATION_BYTES)
        host_view = (C.c_ubyte * ALLOCATION_BYTES).from_buffer(host)
        checked("cudaMemcpy", C.cast(host_view, pointer), allocation, ALLOCATION_BYTES, 2, record=True)
        checked("cudaDeviceSynchronize", record=True)
        actual_sha = hashlib.sha256(host).hexdigest()
        reference = hashlib.sha256()
        reference_chunk = bytes([BYTE_VALUE]) * MIB
        for _ in range(100):
            reference.update(reference_chunk)
        expected_sha = reference.hexdigest()
        matched_bytes = host.count(bytes([BYTE_VALUE]))
        exact = matched_bytes == ALLOCATION_BYTES and actual_sha == expected_sha
        emit("integrity", exact=exact, verified_bytes=ALLOCATION_BYTES,
             matched_bytes=matched_bytes, byte_value=BYTE_VALUE,
             actual_sha256=actual_sha, expected_sha256=expected_sha)
        if not exact:
            raise RuntimeError(f"pressure integrity mismatch: {matched_bytes}/{ALLOCATION_BYTES} bytes matched")
        if torch.cuda.memory_allocated() != 0 or torch.cuda.memory_reserved() != 0:
            raise RuntimeError("PyTorch allocated CUDA tensor storage during raw pressure test")
        complete = dict(success=True, iterations=iterations, allocated_bytes=ALLOCATION_BYTES,
                        verified_bytes=ALLOCATION_BYTES, all_bytes_match=True, byte_value=BYTE_VALUE,
                        actual_sha256=actual_sha, expected_sha256=expected_sha,
                        torch_allocated_bytes=0, torch_reserved_bytes=0,
                        start_ns=start_ns, release_ns=release_ns, end_ns=time.monotonic_ns(),
                        elapsed_s=(release_ns - start_ns) / 1e9)
    finally:
        if allocation.value:
            checked("cudaFree", allocation, record=True)
    # Successful completion is emitted only after checked cudaFree succeeds.
    row = emit("complete", **complete, api_calls=dict(calls), all_api_statuses_zero=True,
               cuda_allocation_freed=True)
    write_json(folder, "pressure.result.json", row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    args.run_dir.mkdir(parents=True, exist_ok=True)
    try:
        run(args.run_dir)
    except BaseException as error:
        failure = emit("failure", success=False, error=repr(error))
        write_json(args.run_dir, "pressure.failure.json", failure)
        write_json(args.run_dir, "pressure.result.json", failure)
        traceback.print_exc()
        raise
