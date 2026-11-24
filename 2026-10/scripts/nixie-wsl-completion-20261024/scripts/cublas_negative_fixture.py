"""Bounded, one-case-per-process negative cuBLAS coverage checks.

Run only under the experiment's Hybrid daemon, through ``nixie run``.
The controller must set NIXIE_EVENT_TRACE=1, NIXIE_HYBRID_MAX_ACTIVE=1/2,
NIXIE_RESIDENCY_BUDGET_MIB, and NIXIE_CUBLAS_COVERAGE=1.
For missing_optin this program removes that last variable before CUDA setup.
Every emitted reason is explicitly an *expected* reason: the controller must
correlate it with the actual sidecar cublas_reject event.
"""
import argparse
import ctypes as C
import glob
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback


CASES = {
    "missing_optin": (15, "coverage_opt_in_required"),
    "device_scalar": (15, "device_scalar_pointer_mode_not_in_pilot"),
    "second_thread": (15, "non_owner_submission_thread"),
    "foreign_context": (15, "non_primary_context_or_release_failure"),
    "stream_capture": (15, "stream_capture_not_supported"),
    "graph_launch": (801, "hybrid_graph_launch_not_supported"),
}


def emit(event, **fields):
    value = dict(event_type=event, source="negative_fixture", pid=os.getpid(),
                 tid=threading.get_native_id(), monotonic_ns=time.monotonic_ns(), **fields)
    os.write(1, (json.dumps(value, sort_keys=True) + "\n").encode())


def fn(lib, name, args):
    value = getattr(lib, name)
    value.argtypes = args
    value.restype = C.c_int
    return value


def success(status, operation):
    emit("negative_setup_status", operation=operation, observed_status=int(status))
    if status != 0:
        raise RuntimeError(f"{operation}: unexpected setup/cleanup status {status}")


def shared_object(symbol):
    class DlInfo(C.Structure):
        _fields_ = [("filename", C.c_char_p), ("base", C.c_void_p),
                    ("symbol", C.c_char_p), ("symbol_address", C.c_void_p)]
    info = DlInfo()
    address = C.cast(symbol, C.c_void_p).value
    dladdr = fn(C.CDLL(None), "dladdr", [C.c_void_p, C.POINTER(DlInfo)])
    if dladdr(address, C.byref(info)) == 0 or info.filename is None:
        raise RuntimeError("dladdr did not identify the intended wrapper")
    return address, os.fsdecode(info.filename)


def run(case):
    if os.environ.get("NIXIE_HYBRID_MAX_ACTIVE") not in ("1", "2"):
        raise RuntimeError("fixture requires explicit Hybrid environment")
    if case == "missing_optin":
        os.environ.pop("NIXIE_CUBLAS_COVERAGE", None)
    elif os.environ.get("NIXIE_CUBLAS_COVERAGE") != "1":
        raise RuntimeError("this case requires NIXIE_CUBLAS_COVERAGE=1")

    import torch
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.backends.cuda.matmul.allow_tf32 = False
    # These are pointwise allocations, not GEMM. CUDA initialization and the
    # allocator establish the main host thread as the owner before the test.
    a = torch.ones((8, 8), device="cuda", dtype=torch.float32)
    b = torch.ones_like(a)
    c = torch.zeros_like(a)
    scalar_alpha = torch.ones((), device="cuda", dtype=torch.float32)
    scalar_beta = torch.zeros((), device="cuda", dtype=torch.float32)
    torch.cuda.synchronize()

    library_paths = sorted({str(Path(p).resolve()) for prefix in sys.path for p in
                            glob.glob(str(Path(prefix) / "nvidia/cublas/lib/libcublas.so.12"))})
    if len(library_paths) != 1:
        raise RuntimeError(f"expected one installed libcublas.so.12, found {library_paths}")
    # Reopen only the existing local vendor mapping; preserve Torch's binding
    # scope so the fixture also exercises the sidecar's local-library fallback.
    vendor = C.CDLL(library_paths[0], mode=os.RTLD_NOLOAD | os.RTLD_LOCAL | os.RTLD_NOW)
    process = C.CDLL(None)
    driver = C.CDLL("libcuda.so.1", mode=os.RTLD_LOCAL | os.RTLD_NOW)
    pointer = C.c_void_p
    pointer_out = C.POINTER(pointer)
    create = fn(vendor, "cublasCreate_v2", [pointer_out])
    destroy = fn(vendor, "cublasDestroy_v2", [pointer])
    set_mode = fn(vendor, "cublasSetPointerMode_v2", [pointer, C.c_int])
    set_stream = fn(vendor, "cublasSetStream_v2", [pointer, pointer])
    gemm = fn(process, "cublasSgemm_v2", [pointer, C.c_int, C.c_int,
              C.c_int, C.c_int, C.c_int, pointer, pointer, C.c_int,
              pointer, C.c_int, pointer, pointer, C.c_int])
    target_symbol = "cudaGraphLaunch" if case == "graph_launch" else "cublasSgemm_v2"
    target = (fn(process, target_symbol, [pointer, pointer])
              if case == "graph_launch" else gemm)
    address, target_path = shared_object(target)
    if Path(target_path).name != "libnixiesidecar.so":
        raise RuntimeError(f"test would bypass sidecar: {target_symbol} resolves to {target_path}")
    emit("negative_begin", case=case, expected_status=CASES[case][0],
         expected_reason=CASES[case][1], symbol=target_symbol,
         resolved_address=hex(address), resolved_path=target_path,
         torch_version=torch.__version__, matrix_shape=[8, 8],
         cuda_allocated_bytes=torch.cuda.memory_allocated(),
         main_thread=threading.get_native_id(), preload=os.environ.get("LD_PRELOAD"),
         coverage_opt_in=os.environ.get("NIXIE_CUBLAS_COVERAGE"))
    handle = pointer()
    stream = pointer()
    primary_context = pointer()
    secondary_context = pointer()
    capture_started = False
    mode_changed = False
    alpha, beta = C.c_float(1.0), C.c_float(0.0)

    def call_gemm(device_scalars=False):
        ap = scalar_alpha.data_ptr() if device_scalars else C.cast(C.byref(alpha), pointer)
        bp = scalar_beta.data_ptr() if device_scalars else C.cast(C.byref(beta), pointer)
        return int(gemm(handle, 0, 0, 8, 8, 8, ap, a.data_ptr(), 8,
                        b.data_ptr(), 8, bp, c.data_ptr(), 8))

    try:
        if case == "graph_launch":
            observed = int(target(None, None))
        else:
            success(create(C.byref(handle)), "cublasCreate_v2")
            if case == "device_scalar":
                success(set_mode(handle, 1), "cublasSetPointerMode_v2(device)")
                mode_changed = True
                observed = call_gemm(device_scalars=True)
            elif case == "second_thread":
                result = {}

                def foreign_thread():
                    try:
                        result.update(status=call_gemm(), tid=threading.get_native_id())
                    except BaseException as error:
                        result["error"] = repr(error)

                thread = threading.Thread(target=foreign_thread, daemon=True)
                thread.start()
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("foreign-thread wrapper did not reject within 10 seconds")
                if "error" in result:
                    raise RuntimeError(result["error"])
                observed = result["status"]
                emit("negative_foreign_thread", case=case, foreign_tid=result["tid"])
            elif case == "foreign_context":
                # CUDA 12.8 cuda.h maps cuCtxCreate to cuCtxCreate_v2 with
                # (CUcontext*, unsigned int, CUdevice); no allocations or
                # kernels are submitted into this secondary context.
                get_current = fn(driver, "cuCtxGetCurrent", [pointer_out])
                context_create = fn(driver, "cuCtxCreate_v2", [pointer_out, C.c_uint, C.c_int])
                success(get_current(C.byref(primary_context)), "cuCtxGetCurrent(primary)")
                if not primary_context.value:
                    raise RuntimeError("primary context unexpectedly absent before foreign-context test")
                success(context_create(C.byref(secondary_context), 0, 0), "cuCtxCreate_v2(secondary)")
                current = pointer()
                success(get_current(C.byref(current)), "cuCtxGetCurrent(secondary)")
                if current.value != secondary_context.value or current.value == primary_context.value:
                    raise RuntimeError("secondary context was not made current as expected")
                emit("negative_foreign_context", case=case,
                     primary_context=hex(primary_context.value), secondary_context=hex(secondary_context.value),
                     matrix_allocation_context="primary", secondary_gpu_allocations=0)
                # A/B/C are valid primary-context pointers. The wrapper must
                # reject before cuBLAS sees either those pointers or handle.
                observed = call_gemm()
            elif case == "stream_capture":
                stream_create = fn(driver, "cuStreamCreate", [pointer_out, C.c_uint])
                # The legacy non-v2 symbol has a one-argument ABI in cuda.h.
                # This pinned CUDA 12.8 fixture requires the two-argument v2.
                stream_begin = fn(driver, "cuStreamBeginCapture_v2", [pointer, C.c_int])
                success(stream_create(C.byref(stream), 1), "cuStreamCreate(nonblocking)")
                success(set_stream(handle, stream), "cublasSetStream_v2(nondefault)")
                success(stream_begin(stream, 2), "cuStreamBeginCapture(relaxed)")
                capture_started = True
                observed = call_gemm()
            else:
                observed = call_gemm()
        emit("negative_observed", case=case, symbol=target_symbol,
             expected_status=CASES[case][0], expected_reason=CASES[case][1],
             observed_status=observed, matched_expected_status=observed == CASES[case][0])
        if observed != CASES[case][0]:
            raise RuntimeError(f"{case}: expected {CASES[case][0]}, observed {observed}")
    finally:
        if secondary_context.value:
            # Context creation pushes the new context. Pop that exact entry,
            # restore the original current context, then destroy only the
            # secondary context before destroying the primary cuBLAS handle.
            current = pointer()
            get_current = fn(driver, "cuCtxGetCurrent", [pointer_out])
            success(get_current(C.byref(current)), "cuCtxGetCurrent(before_restore)")
            if current.value == secondary_context.value:
                popped = pointer()
                context_pop = fn(driver, "cuCtxPopCurrent_v2", [pointer_out])
                success(context_pop(C.byref(popped)), "cuCtxPopCurrent_v2(secondary)")
                if popped.value != secondary_context.value:
                    raise RuntimeError("context cleanup popped an unexpected context")
            context_set = fn(driver, "cuCtxSetCurrent", [pointer])
            context_destroy = fn(driver, "cuCtxDestroy_v2", [pointer])
            success(context_set(primary_context), "cuCtxSetCurrent(restore_primary)")
            success(context_destroy(secondary_context), "cuCtxDestroy_v2(secondary)")
            success(get_current(C.byref(current)), "cuCtxGetCurrent(restored_primary)")
            if current.value != primary_context.value:
                raise RuntimeError("primary context restoration failed")
        # No captured graph is instantiated or launched. Always close capture
        # before querying/synchronizing/destroying any resources.
        if capture_started:
            graph = pointer()
            capture_end = fn(driver, "cuStreamEndCapture", [pointer, pointer_out])
            end_status = capture_end(stream, C.byref(graph))
            emit("negative_setup_status", operation="cuStreamEndCapture", observed_status=end_status)
            if graph.value:
                success(fn(driver, "cuGraphDestroy", [pointer])(graph), "cuGraphDestroy(unlaunched)")
            if end_status != 0:
                raise RuntimeError(f"capture cleanup failed: {end_status}")
        if handle.value:
            if mode_changed:
                success(set_mode(handle, 0), "cublasSetPointerMode_v2(host)")
            if stream.value:
                success(set_stream(handle, None), "cublasSetStream_v2(default)")
            success(destroy(handle), "cublasDestroy_v2")
        if stream.value:
            stream_destroy = fn(driver, "cuStreamDestroy_v2" if hasattr(driver, "cuStreamDestroy_v2")
                                else "cuStreamDestroy", [pointer])
            success(stream_destroy(stream), "cuStreamDestroy")
    torch.cuda.synchronize()
    emit("negative_result", case=case, status="PASS", observed_status=observed,
         expected_status=CASES[case][0], expected_reason=CASES[case][1],
         scope="status assertion; actual reject event/reason must be checked independently")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=sorted(CASES), required=True)
    args = parser.parse_args()
    try:
        run(args.case)
    except BaseException as error:
        emit("negative_result", case=args.case, status="FAIL", error=repr(error))
        traceback.print_exc()
        sys.exit(1)
