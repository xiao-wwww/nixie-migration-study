"""Tiny typed CUDA 12.8 cuBLAS APIs not selected by the Torch smoke test.

Eight-by-eight FP32 SGEMMEx and LtMatmul, CPU exact-integer reference, no
explicit workspace, no epilogue, host scalar pointers, default CUDA stream.
The NVIDIA headers installed with the pinned Torch environment are the ABI
source. CUDA 12.8 docs permit LtMatmul algo=NULL (implicit default heuristic):
https://docs.nvidia.com/cuda/archive/12.8.0/cublas/index.html#cublasltmatmul
"""
import argparse
import ctypes as C
import glob
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

from cublas_negative_fixture import fn, shared_object


def emit(event, **fields):
    row = dict(event_type=event, source="direct_positive_fixture", pid=os.getpid(),
               tid=threading.get_native_id(), monotonic_ns=time.monotonic_ns(), **fields)
    os.write(1, (json.dumps(row, sort_keys=True) + "\n").encode())


def success(status, operation):
    emit("direct_api_status", operation=operation, observed_status=int(status))
    if status != 0:
        raise RuntimeError(f"{operation}: expected status0, observed {status}")


def loaded_library(name):
    paths = sorted({str(Path(p).resolve()) for prefix in sys.path for p in
                    glob.glob(str(Path(prefix) / "nvidia/cublas/lib" / name))})
    if len(paths) != 1:
        raise RuntimeError(f"expected one installed {name}; found {paths}")
    return C.CDLL(paths[0], mode=os.RTLD_NOLOAD | os.RTLD_LOCAL | os.RTLD_NOW)


def run(api, backend):
    if backend == "nixie" and (os.environ.get("NIXIE_HYBRID_MAX_ACTIVE") not in ("1", "2")
                              or os.environ.get("NIXIE_CUBLAS_COVERAGE") != "1"):
        raise RuntimeError("Nixie fixture requires Hybrid maxactive1/2 and cuBLAS coverage opt-in")
    import torch
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.backends.cuda.matmul.allow_tf32 = False
    ha = ((torch.arange(64, dtype=torch.float32).reshape(8, 8) % 7) - 2).contiguous()
    hb = ((torch.arange(64, dtype=torch.float32).reshape(8, 8) % 5) - 1).contiguous()
    hc = torch.full((8, 8), 3.0, dtype=torch.float32)
    # Transposed contiguous storage is column-major for each logical matrix.
    a = ha.t().contiguous().cuda()
    b = hb.t().contiguous().cuda()
    c = hc.t().contiguous().cuda()
    d = torch.empty_like(c)
    expected = ha @ hb + hc
    torch.cuda.synchronize()
    vendor, lt = loaded_library("libcublas.so.12"), loaded_library("libcublasLt.so.12")
    process = C.CDLL(None)
    p = C.c_void_p
    po = C.POINTER(p)
    alpha, beta = C.c_float(1.0), C.c_float(1.0)
    outputs = []

    def target(name, types, native):
        value = fn(process if backend == "nixie" else native, name, types)
        address, path = shared_object(value)
        is_sidecar = Path(path).name == "libnixiesidecar.so"
        if is_sidecar != (backend == "nixie"):
            raise RuntimeError(f"unexpected binding {name}: {path}")
        emit("direct_api_binding", symbol=name, backend=backend,
             resolved_path=path, resolved_address=hex(address))
        return value

    def verify(name, output):
        torch.cuda.synchronize()
        actual = output.t().contiguous().cpu()
        matched = bool(torch.equal(actual, expected))
        actual_hash = hashlib.sha256(bytes(actual.untyped_storage())).hexdigest()
        expected_hash = hashlib.sha256(bytes(expected.contiguous().untyped_storage())).hexdigest()
        emit("direct_api_correctness", symbol=name, exact_equal=matched, shape=[8, 8],
             dtype="float32", actual_values=actual.tolist(), expected_values=expected.tolist(),
             actual_sha256=actual_hash, expected_sha256=expected_hash,
             max_abs_error=float((actual - expected).abs().max().item()))
        if not matched:
            raise RuntimeError(f"{name}: incorrect output")
        outputs.append(name)

    emit("direct_positive_begin", api=api, backend=backend, torch_version=torch.__version__,
         allocated_bytes=torch.cuda.memory_allocated(), matrix_shape=[8, 8],
         layout="column_major", scalar_pointer_mode="host", workspace_bytes=0,
         compute_type=68, matrix_type=0, explicit_epilogue=False)
    if api in ("sgemmex", "all"):
        handle = p()
        create = fn(vendor, "cublasCreate_v2", [po])
        destroy = fn(vendor, "cublasDestroy_v2", [p])
        sgemmex = target("cublasSgemmEx", [p, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int,
                         p, p, C.c_int, C.c_int, p, C.c_int, C.c_int,
                         p, p, C.c_int, C.c_int], vendor)
        try:
            success(create(C.byref(handle)), "cublasCreate_v2")
            success(sgemmex(handle, 0, 0, 8, 8, 8, C.byref(alpha), a.data_ptr(), 0, 8,
                           b.data_ptr(), 0, 8, C.byref(beta), c.data_ptr(), 0, 8), "cublasSgemmEx")
            verify("cublasSgemmEx", c)
        finally:
            if handle.value:
                success(destroy(handle), "cublasDestroy_v2")

    if api in ("ltmatmul", "all"):
        c.copy_(hc.t().contiguous())
        torch.cuda.synchronize()
        handle, desc = p(), p()
        layouts = [p() for _ in range(4)]
        create = fn(lt, "cublasLtCreate", [po])
        destroy = fn(lt, "cublasLtDestroy", [p])
        desc_create = fn(lt, "cublasLtMatmulDescCreate", [po, C.c_int, C.c_int])
        desc_destroy = fn(lt, "cublasLtMatmulDescDestroy", [p])
        layout_create = fn(lt, "cublasLtMatrixLayoutCreate", [po, C.c_int, C.c_uint64, C.c_uint64, C.c_int64])
        layout_destroy = fn(lt, "cublasLtMatrixLayoutDestroy", [p])
        # Fourteen pointer parameters, size_t workspace size, then cudaStream_t.
        matmul = target("cublasLtMatmul", [p] * 14 + [C.c_size_t, p], lt)
        try:
            success(create(C.byref(handle)), "cublasLtCreate")
            success(desc_create(C.byref(desc), 68, 0), "cublasLtMatmulDescCreate(FP32,FP32)")
            for i, layout in enumerate(layouts):
                success(layout_create(C.byref(layout), 0, 8, 8, 8), f"cublasLtMatrixLayoutCreate({i})")
            success(matmul(handle, desc, C.byref(alpha), a.data_ptr(), layouts[0],
                           b.data_ptr(), layouts[1], C.byref(beta), c.data_ptr(), layouts[2],
                           d.data_ptr(), layouts[3], None, None, 0, None), "cublasLtMatmul")
            verify("cublasLtMatmul", d)
        finally:
            for i, layout in reversed(list(enumerate(layouts))):
                if layout.value:
                    success(layout_destroy(layout), f"cublasLtMatrixLayoutDestroy({i})")
            if desc.value:
                success(desc_destroy(desc), "cublasLtMatmulDescDestroy")
            if handle.value:
                success(destroy(handle), "cublasLtDestroy")
    emit("direct_positive_result", status="PASS", backend=backend, verified_symbols=outputs,
         allocated_bytes=torch.cuda.memory_allocated(), reserved_bytes=torch.cuda.memory_reserved())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", choices=["sgemmex", "ltmatmul", "all"], default="all")
    parser.add_argument("--backend", choices=["native", "nixie"], default="nixie")
    args = parser.parse_args()
    try:
        run(args.api, args.backend)
    except BaseException as error:
        emit("direct_positive_result", status="FAIL", api=args.api, backend=args.backend, error=repr(error))
        traceback.print_exc()
        sys.exit(1)
