use cudarc::driver::sys::{CUdevice, cudaError_enum};
use nixie_common::{CUDA_PROCESS_RESERVATION_SIZE, MemoryRequest, ProcessLocalDeviceId};

use crate::{
    cu_api,
    env_config::sidecar_config,
    schedule::{LaunchType, SCHED_CTL},
};

#[inline(always)]
pub(crate) fn should_log(level: u8) -> bool {
    sidecar_config().log_level >= level
}

#[macro_export]
macro_rules! debug_eprintln {
    ($($arg:tt)*) => {
        if $crate::utils::should_log(3) {
            eprintln!("{} {}", colored::Colorize::blue("NIXIE-DEBUG"), format!($($arg)*));
        }
    };
}

#[macro_export]
macro_rules! info_eprintln {
    ($($arg:tt)*) => {
        if $crate::utils::should_log(2) {
            eprintln!("{} {}", colored::Colorize::green("NIXIE-INFO"), format!($($arg)*));
        }
    };
}

#[macro_export]
macro_rules! warn_eprintln {
    ($($arg:tt)*) => {
        if $crate::utils::should_log(1) {
            eprintln!("{} {}", colored::Colorize::yellow("NIXIE-WARN"), format!($($arg)*));
        }
    };
}

#[macro_export]
macro_rules! check_cu_err {
    ($res:expr, $msg:literal) => {{
        let result = $res;
        if result != cudarc::driver::sys::cudaError_enum::CUDA_SUCCESS {
            $crate::warn_eprintln!("CUDA error from {}: {:?}", $msg, result);
        }
    }};
}

pub(crate) fn set_device(dev: i32) {
    let result = try_set_device(dev);
    assert!(result.is_ok(), "Failed to select CUDA device: {:?}", result);
}

pub(crate) fn try_set_device(dev: i32) -> Result<(), cudaError_enum> {
    let mut cu_ctx = std::ptr::null_mut();
    let mut res = unsafe { cu_api::cuDevicePrimaryCtxRetain(&mut cu_ctx, dev) };
    if res == cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY {
        crate::debug_eprintln!("Allocating memory for CUDA context");
        SCHED_CTL.pause_then_require_memory(
            LaunchType::Malloc,
            Box::new(MemoryRequest {
                mem_req: std::array::from_fn(|ith_dev| {
                    if ith_dev == dev as usize {
                        (
                            ProcessLocalDeviceId(dev),
                            vec![CUDA_PROCESS_RESERVATION_SIZE as u64],
                        )
                    } else {
                        (ProcessLocalDeviceId(0), Vec::new())
                    }
                }),
            }),
        );
        res = unsafe { cu_api::cuDevicePrimaryCtxRetain(&mut cu_ctx, dev) };
    }
    if res != cudaError_enum::CUDA_SUCCESS { return Err(res); }
    if cu_ctx.is_null() { return Err(cudaError_enum::CUDA_ERROR_INVALID_CONTEXT); }
    let res = unsafe { cu_api::cuCtxSetCurrent(cu_ctx) };
    if res == cudaError_enum::CUDA_SUCCESS { Ok(()) } else { Err(res) }
}

pub(crate) fn get_device() -> i32 {
    let mut device_id = CUdevice::default();
    let res = unsafe { cu_api::cuCtxGetDevice(&mut device_id as *mut _) };
    if res != cudaError_enum::CUDA_SUCCESS {
        panic!("Failed to get device id: {:?}", res);
    }
    device_id
}

// restore the context when dropped
pub(crate) struct CudaContextGuard {
    ctx_ptr: cudarc::driver::sys::CUcontext,
    // mark as !Send
    _marker: std::marker::PhantomData<std::cell::Cell<()>>,
}

impl CudaContextGuard {
    pub fn new() -> Self {
        let mut cu_ctx = std::ptr::null_mut();
        let res = unsafe { cu_api::cuCtxGetCurrent(&mut cu_ctx) };
        check_cu_err!(res, "cuCtxGetCurrent");
        assert!(!cu_ctx.is_null());
        Self {
            ctx_ptr: cu_ctx,
            _marker: std::marker::PhantomData,
        }
    }
}

impl Drop for CudaContextGuard {
    fn drop(&mut self) {
        let res = unsafe { cu_api::cuCtxSetCurrent(self.ctx_ptr) };
        check_cu_err!(res, "cuCtxSetCurrent");
    }
}


// Build a complete record before writing. Formatting directly into stderr can
// interleave individual fragments with the Python workload's shared log fd.
pub(crate) fn trace_record(record: String) {
    use std::io::Write;
    let line = record + "\n";
    let _ = std::io::stderr().lock().write_all(line.as_bytes());
}

pub(crate) fn trace_launch_event(event: &str, kind: &str, started: Option<u64>) -> Option<u64> {
    if !nixie_common::general::event_trace_enabled() { return None; }
    let now = nixie_common::general::monotonic_timestamp_ns()?;
    let wall = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos();
    let duration = started.map(|start| now.saturating_sub(start).to_string()).unwrap_or("null".to_string());
    trace_record(format!("{{\"event_type\":\"{}\",\"source\":\"sidecar\",\"kind\":\"{}\",\"pid\":{},\"device\":null,\"timestamp_ns\":{},\"monotonic_ns\":{},\"duration_ns\":{}}}", event, kind, std::process::id(), wall, now, duration));
    Some(now)
}
