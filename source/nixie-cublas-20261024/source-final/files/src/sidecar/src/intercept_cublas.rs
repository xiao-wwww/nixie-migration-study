//! Review candidate: bounded cuBLAS 12.8 LP64 entry-point coverage.
//! Not a driver API interposer and not a claim of general CUDA coverage.
//! Only opt-in Hybrid uses a submission lease; ordinary mode forwards unchanged.
#![allow(non_snake_case)]

use std::{ffi::{c_void, CStr}, sync::{OnceLock, atomic::{AtomicU64, Ordering}}};
use nix::libc::{self, RTLD_NEXT};
use cudarc::driver::sys::{self as cuda, CUstream, cudaError_enum::CUDA_SUCCESS};
use crate::schedule::{hybrid_api_allowed, hybrid_enabled, LaunchType, SCHED_CTL, SubmissionPermit};

type Handle = *mut c_void;
type Status = i32;
const NOT_INITIALIZED: Status = 1;
const NOT_SUPPORTED: Status = 15;
static CALL_ID: AtomicU64 = AtomicU64::new(1);

struct Resolved {
    address: usize,
    path: String,
}

impl Resolved {
    unsafe fn from_address(address: usize) -> Self {
        let mut info: libc::Dl_info = unsafe { std::mem::zeroed() };
        let path = if unsafe { libc::dladdr(address as *const c_void, &mut info) } != 0
            && !info.dli_fname.is_null() {
            unsafe { CStr::from_ptr(info.dli_fname) }.to_string_lossy().into_owned()
        } else { "unresolved".to_string() };
        Self { address, path }
    }
}

fn json_string(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""), '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"), '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c.is_control() => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"'); out
}

fn event(api: &str, kind: &str, id: u64, status: Status, reason: &str) {
    event_full(api, kind, id, status, reason, None, 0);
}

fn event_full(api: &str, kind: &str, id: u64, status: Status, reason: &str,
    forward: Option<&Resolved>, verified_primary: usize) {
    if kind != "cublas_reject" && kind != "cublas_resolve"
        && !nixie_common::general::event_trace_enabled() { return; }
    let now = nixie_common::general::monotonic_timestamp_ns().unwrap_or(0);
    let tid = unsafe { libc::syscall(libc::SYS_gettid) };
    let mut current = std::ptr::null_mut();
    let context_read = unsafe { cuda::cuCtxGetCurrent(&mut current) } == CUDA_SUCCESS;
    let context = if context_read { current as usize } else { 0 };
    let primary_verified = verified_primary != 0 && context == verified_primary;
    let forward_path = forward.map(|r| r.path.as_str()).unwrap_or("unresolved");
    let forward_address = forward.map(|r| r.address).unwrap_or(0);
    crate::utils::trace_record(format!(
        "{{\"event_type\":{},\"source\":\"sidecar\",\"symbol\":{},\"api\":{},\"pid\":{},\"tid\":{},\"context\":\"0x{:x}\",\"primary_context\":\"0x{:x}\",\"primary_context_verified\":{},\"context_query_success\":{},\"forward_path\":{},\"forward_address\":\"0x{:x}\",\"monotonic_ns\":{},\"call_id\":{},\"status\":{},\"hybrid\":{},\"reason\":{}}}",
        json_string(kind), json_string(api), json_string(api), std::process::id(), tid,
        context, verified_primary, primary_verified, context_read,
        json_string(forward_path), forward_address, now, id, status, hybrid_enabled(), json_string(reason)));
}

// Cache only the original function address; never replace dlsym/cuGetProcAddress.
unsafe fn resolve(name: &'static CStr, cache: &'static OnceLock<usize>) -> Option<usize> {
    let ptr = *cache.get_or_init(|| {
        let mut ptr = unsafe { libc::dlsym(RTLD_NEXT, name.as_ptr()) };
        let mut method = "RTLD_NEXT";
        if ptr.is_null() {
            // PyTorch may load its dependencies in a local dlopen scope, which
            // RTLD_NEXT from the preloaded sidecar cannot see. Open only an
            // already loaded, versioned cuBLAS DSO; never load a new CUDA copy
            // or promote a local DSO to global scope. Pin the handle for the
            // lifetime of the cached function pointers.
            static BLAS: OnceLock<usize> = OnceLock::new();
            static LT: OnceLock<usize> = OnceLock::new();
            let (soname, handle_cache) = if name.to_bytes().starts_with(b"cublasLt") {
                (c"libcublasLt.so.12", &LT)
            } else { (c"libcublas.so.12", &BLAS) };
            let handle = *handle_cache.get_or_init(|| unsafe {
                libc::dlopen(soname.as_ptr(), libc::RTLD_NOW | libc::RTLD_NOLOAD) as usize
            });
            if handle != 0 {
                ptr = unsafe { libc::dlsym(handle as *mut c_void, name.as_ptr()) };
            }
            method = "versioned_DSO_RTLD_NOLOAD";
        }
        let mut info: libc::Dl_info = unsafe { std::mem::zeroed() };
        let path = if !ptr.is_null() && unsafe { libc::dladdr(ptr, &mut info) } != 0
            && !info.dli_fname.is_null() {
            unsafe { CStr::from_ptr(info.dli_fname) }.to_string_lossy().into_owned()
        } else { "unresolved".to_string() };
        // A dependency lookup must resolve into the expected NVIDIA DSO.
        let expected = if name.to_bytes().starts_with(b"cublasLt") { "libcublasLt.so.12" } else { "libcublas.so.12" };
        if !std::path::Path::new(&path).file_name().and_then(|s| s.to_str())
            .is_some_and(|s| s == expected || s.starts_with(&format!("{expected}."))) {
            ptr = std::ptr::null_mut();
        }
        let forward = Resolved { address: ptr as usize, path };
        event_full(&name.to_string_lossy(), "cublas_resolve", 0,
            if ptr.is_null() { NOT_INITIALIZED } else { 0 }, method,
            Some(&forward), 0);
        ptr as usize
    });
    if ptr == 0 { None } else { Some(ptr) }
}

unsafe fn primary_context_check() -> Result<usize, &'static str> {
    unsafe {
        let mut count = 0;
        if cuda::cuDeviceGetCount(&mut count) != CUDA_SUCCESS || count != 1 {
            return Err("requires_one_visible_device");
        }
        let mut current = std::ptr::null_mut();
        let mut device = -1;
        if cuda::cuCtxGetCurrent(&mut current) != CUDA_SUCCESS || current.is_null()
            || cuda::cuCtxGetDevice(&mut device) != CUDA_SUCCESS || device != 0 {
            return Err("requires_current_device0_context");
        }
        // Avoid creating a primary context just to validate an unsupported context.
        let mut flags = 0;
        let mut active = 0;
        if cuda::cuDevicePrimaryCtxGetState(0, &mut flags, &mut active) != CUDA_SUCCESS || active != 1 {
            return Err("requires_active_primary_context");
        }
        let mut primary = std::ptr::null_mut();
        if cuda::cuDevicePrimaryCtxRetain(&mut primary, 0) != CUDA_SUCCESS {
            return Err("primary_context_retain_failed");
        }
        let released = cuda::cuDevicePrimaryCtxRelease_v2(0);
        if current != primary || released != CUDA_SUCCESS { return Err("non_primary_context_or_release_failure"); }
        Ok(primary as usize)
    }
}

unsafe fn stream_check(stream: CUstream) -> Result<(), &'static str> {
    let mut state = cuda::CUstreamCaptureStatus::CU_STREAM_CAPTURE_STATUS_NONE;
    if unsafe { cuda::cuStreamIsCapturing(stream, &mut state) } != CUDA_SUCCESS {
        return Err("stream_capture_query_failed");
    }
    if state != cuda::CUstreamCaptureStatus::CU_STREAM_CAPTURE_STATUS_NONE {
        return Err("stream_capture_not_supported");
    }
    Ok(())
}

unsafe fn classic_preflight(handle: Handle) -> Result<(), &'static str> {
    type GetMode = unsafe extern "C" fn(Handle, *mut i32) -> Status;
    type GetStream = unsafe extern "C" fn(Handle, *mut CUstream) -> Status;
    static MODE: OnceLock<usize> = OnceLock::new();
    static STREAM: OnceLock<usize> = OnceLock::new();
    unsafe {
        let mode_fn: GetMode = std::mem::transmute(resolve(c"cublasGetPointerMode_v2", &MODE)
            .ok_or("pointer_mode_symbol_missing")?);
        let stream_fn: GetStream = std::mem::transmute(resolve(c"cublasGetStream_v2", &STREAM)
            .ok_or("stream_query_symbol_missing")?);
        let mut mode = -1;
        if mode_fn(handle, &mut mode) != 0 { return Err("pointer_mode_query_failed"); }
        if mode != 0 { return Err("device_scalar_pointer_mode_not_in_pilot"); }
        let mut stream = std::ptr::null_mut();
        if stream_fn(handle, &mut stream) != 0 { return Err("stream_query_failed"); }
        stream_check(stream)
    }
}

fn pilot_dtype(dtype: i32) -> bool { matches!(dtype, 0 | 2 | 14) } // FP32, FP16, BF16
fn pilot_compute(dtype: i32) -> bool { matches!(dtype, 68 | 69 | 74 | 75 | 77) }

unsafe fn lt_preflight(desc: Handle, layouts: [Handle; 4], stream: CUstream,
    workspace: *mut c_void, workspace_size: usize) -> Result<(), &'static str> {
    type Attr = unsafe extern "C" fn(Handle, i32, *mut c_void, usize, *mut usize) -> Status;
    static DESC: OnceLock<usize> = OnceLock::new();
    static LAYOUT: OnceLock<usize> = OnceLock::new();
    unsafe {
        let get: Attr = std::mem::transmute(resolve(c"cublasLtMatmulDescGetAttribute", &DESC)
            .ok_or("lt_desc_query_symbol_missing")?);
        let layout_get: Attr = std::mem::transmute(resolve(c"cublasLtMatrixLayoutGetAttribute", &LAYOUT)
            .ok_or("lt_layout_query_symbol_missing")?);
        let read_i32 = |attr| -> Result<i32, &'static str> {
            let mut value = 0i32;
            let mut size = 0usize;
            if get(desc, attr, (&mut value as *mut i32).cast(), 4, &mut size) != 0 || size != 4 {
                return Err("lt_descriptor_query_failed");
            }
            Ok(value)
        };
        if read_i32(2)? != 0 { return Err("lt_device_scalar_pointer_mode_not_in_pilot"); }
        if read_i32(1)? != 0 || !pilot_compute(read_i32(0)?) {
            return Err("lt_scale_or_compute_type_not_in_pilot");
        }
        // Default, RELU, BIAS, RELU+BIAS, GELU, GELU+BIAS only. No AUX / gradient epilogues.
        if !matches!(read_i32(7)?, 1 | 2 | 4 | 6 | 32 | 36) { return Err("lt_epilogue_not_in_pilot"); }
        // Extra device pointer dependencies are excluded in this pilot. BIAS is
        // intentionally allowed and protected by whole-process residency + sync.
        // Verified against local cublasLt.h 12.8.4.1; audit records the header hash.
        const EXCLUDED_POINTER_ATTRS: [i32; 10] = [
            11, // CUBLASLT_MATMUL_DESC_EPILOGUE_AUX_POINTER
            17, // CUBLASLT_MATMUL_DESC_A_SCALE_POINTER
            18, // CUBLASLT_MATMUL_DESC_B_SCALE_POINTER
            19, // CUBLASLT_MATMUL_DESC_C_SCALE_POINTER
            20, // CUBLASLT_MATMUL_DESC_D_SCALE_POINTER
            21, // CUBLASLT_MATMUL_DESC_AMAX_D_POINTER
            23, // CUBLASLT_MATMUL_DESC_EPILOGUE_AUX_SCALE_POINTER
            24, // CUBLASLT_MATMUL_DESC_EPILOGUE_AUX_AMAX_POINTER
            29, // CUBLASLT_MATMUL_DESC_ATOMIC_SYNC_IN_COUNTERS_POINTER
            30, // CUBLASLT_MATMUL_DESC_ATOMIC_SYNC_OUT_COUNTERS_POINTER
        ];
        for attr in EXCLUDED_POINTER_ATTRS {
            let mut ptr: *mut c_void = std::ptr::null_mut();
            let mut size = 0usize;
            if get(desc, attr, (&mut ptr as *mut *mut c_void).cast(), std::mem::size_of::<usize>(), &mut size) != 0
                || size != std::mem::size_of::<usize>() { return Err("lt_optional_pointer_query_failed"); }
            if !ptr.is_null() { return Err("lt_aux_scale_or_atomic_sync_not_in_pilot"); }
        }
        for layout in layouts {
            let mut dtype = -1i32;
            let mut size = 0usize;
            if layout_get(layout, 0, (&mut dtype as *mut i32).cast(), 4, &mut size) != 0 || size != 4 {
                return Err("lt_layout_type_query_failed");
            }
            if !pilot_dtype(dtype) { return Err("lt_matrix_type_not_in_pilot"); }
        }
        if workspace_size != 0 && workspace.is_null() { return Err("lt_null_workspace"); }
        stream_check(stream)
    }
}

struct CallScope {
    api: &'static str,
    id: u64,
    status: Status,
    forward: &'static Resolved,
    verified_primary: usize,
    // This field drops after our Drop body, so the exit event remains protected.
    _permit: Option<SubmissionPermit<'static>>,
}
impl Drop for CallScope {
    fn drop(&mut self) {
        event_full(self.api, "cublas_exit", self.id, self.status, "returned",
            Some(self.forward), self.verified_primary);
    }
}

fn begin(api: &'static str, forward: &'static Resolved,
    preflight: impl FnOnce() -> Result<(), &'static str>) -> Result<CallScope, Status> {
    let id = CALL_ID.fetch_add(1, Ordering::Relaxed);
    let reject = |reason: &'static str, primary: usize| {
        event_full(api, "cublas_reject", id, NOT_SUPPORTED, reason, Some(forward), primary);
        NOT_SUPPORTED
    };
    let mut verified_primary = 0;
    let permit = if hybrid_enabled() {
        if std::env::var("NIXIE_CUBLAS_COVERAGE").as_deref() != Ok("1") { return Err(reject("coverage_opt_in_required", 0)); }
        if !hybrid_api_allowed() { return Err(reject("non_owner_submission_thread", 0)); }
        verified_primary = unsafe { primary_context_check() }.map_err(|why| reject(why, 0))?;
        let permit = SCHED_CTL.launch_permit(LaunchType::Kernel);
        preflight().map_err(|why| reject(why, verified_primary))?;
        permit
    } else { None };
    event_full(api, "cublas_enter", id, 0, if hybrid_enabled() { "lease_held" } else { "ordinary_passthrough" },
        Some(forward), verified_primary);
    Ok(CallScope { api, id, status: 14, forward, verified_primary, _permit: permit })
}

macro_rules! wrap {
    ($name:ident($($arg:ident: $ty:ty),*) => $check:expr) => {
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $name($($arg: $ty),*) -> Status {
            type Original = unsafe extern "C" fn($($ty),*) -> Status;
            static ORIGINAL: OnceLock<usize> = OnceLock::new();
            static FORWARD: OnceLock<Resolved> = OnceLock::new();
            let name = unsafe { CStr::from_bytes_with_nul_unchecked(concat!(stringify!($name), "\0").as_bytes()) };
            let Some(addr) = (unsafe { resolve(name, &ORIGINAL) }) else {
                event(stringify!($name), "cublas_reject", 0, NOT_INITIALIZED, "original_symbol_missing");
                return NOT_INITIALIZED;
            };
            if addr == $name as *const () as usize {
                event(stringify!($name), "cublas_reject", 0, NOT_INITIALIZED, "recursive_symbol_resolution");
                return NOT_INITIALIZED;
            }
            let forward = FORWARD.get_or_init(|| unsafe { Resolved::from_address(addr) });
            let original: Original = unsafe { std::mem::transmute(addr) };
            let mut scope = match begin(stringify!($name), forward, || unsafe { $check }) {
                Ok(scope) => scope, Err(status) => return status,
            };
            let status = unsafe { original($($arg),*) };
            scope.status = status;
            status
        }
    };
}

wrap!(cublasSgemm_v2(handle: Handle, transa: i32, transb: i32, m: i32, n: i32, k: i32,
    alpha: *const f32, A: *const f32, lda: i32, B: *const f32, ldb: i32,
    beta: *const f32, C: *mut f32, ldc: i32) => classic_preflight(handle));

wrap!(cublasSgemmEx(handle: Handle, transa: i32, transb: i32, m: i32, n: i32, k: i32,
    alpha: *const f32, A: *const c_void, Atype: i32, lda: i32,
    B: *const c_void, Btype: i32, ldb: i32, beta: *const f32,
    C: *mut c_void, Ctype: i32, ldc: i32) => {
        if ![Atype, Btype, Ctype].into_iter().all(pilot_dtype) { Err("matrix_type_not_in_pilot") }
        else { classic_preflight(handle) }
    });

wrap!(cublasSgemmStridedBatched(handle: Handle, transa: i32, transb: i32, m: i32, n: i32, k: i32,
    alpha: *const f32, A: *const f32, lda: i32, strideA: i64,
    B: *const f32, ldb: i32, strideB: i64, beta: *const f32,
    C: *mut f32, ldc: i32, strideC: i64, batchCount: i32) => classic_preflight(handle));

wrap!(cublasGemmEx(handle: Handle, transa: i32, transb: i32, m: i32, n: i32, k: i32,
    alpha: *const c_void, A: *const c_void, Atype: i32, lda: i32,
    B: *const c_void, Btype: i32, ldb: i32, beta: *const c_void,
    C: *mut c_void, Ctype: i32, ldc: i32, computeType: i32, algo: i32) => {
        if ![Atype, Btype, Ctype].into_iter().all(pilot_dtype) || !pilot_compute(computeType) {
            Err("matrix_or_compute_type_not_in_pilot")
        } else { classic_preflight(handle) }
    });

// cublas_api.h:4882, all matrix strides are signed long long; batchCount is int.
wrap!(cublasGemmStridedBatchedEx(handle: Handle, transa: i32, transb: i32, m: i32, n: i32, k: i32,
    alpha: *const c_void, A: *const c_void, Atype: i32, lda: i32, strideA: i64,
    B: *const c_void, Btype: i32, ldb: i32, strideB: i64, beta: *const c_void,
    C: *mut c_void, Ctype: i32, ldc: i32, strideC: i64, batchCount: i32,
    computeType: i32, algo: i32) => {
        if ![Atype, Btype, Ctype].into_iter().all(pilot_dtype) || !pilot_compute(computeType) {
            Err("matrix_or_compute_type_not_in_pilot")
        } else { classic_preflight(handle) }
    });

wrap!(cublasLtMatmul(lightHandle: Handle, computeDesc: Handle, alpha: *const c_void,
    A: *const c_void, Adesc: Handle, B: *const c_void, Bdesc: Handle,
    beta: *const c_void, C: *const c_void, Cdesc: Handle, D: *mut c_void, Ddesc: Handle,
    algo: *const c_void, workspace: *mut c_void, workspaceSizeInBytes: usize, stream: CUstream)
    => lt_preflight(computeDesc, [Adesc, Bdesc, Cdesc, Ddesc], stream, workspace, workspaceSizeInBytes));

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn diagnostic_strings_are_valid_json_fragments() {
        assert_eq!(json_string("a\"b\\c\n"), "\"a\\\"b\\\\c\\n\"");
    }
    #[test]
    fn pilot_types_exclude_fp8_double_complex_and_integer() {
        for v in [0, 2, 14] { assert!(pilot_dtype(v)); }
        for v in [1, 3, 4, 6, 10, 28, 29, 99] { assert!(!pilot_dtype(v)); }
        assert!(!pilot_compute(64));
        assert!(!pilot_compute(70));
    }
}
