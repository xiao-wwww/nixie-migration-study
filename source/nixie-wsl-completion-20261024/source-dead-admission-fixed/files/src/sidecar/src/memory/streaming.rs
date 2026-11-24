use std::sync::{Mutex, OnceLock};
use std::thread;

use cudarc::driver::sys::CUevent;
use cudarc::driver::sys::cudaError_enum;
use nixie_common::general::{CallParameter, CallReturnChannel};
use nixie_common::{MAX_GPUS, MigrationArgs, MigrationResponse};

use crate::init::{init_mapped_gpu_memory, should_have_initialized};
use crate::memory::{default_alloc_prop, unmap_and_release_mem_handle};
use crate::{CuStreamWrapper, GENERIC_DATA, check_cu_err, cu_api, set_device, warn_eprintln};
use crate::{debug_eprintln, global_shm_buffer};

use super::default_access_desc;

pub static MEMORY_MIGRATION_CTL: OnceLock<MemoryMigrationControl> = OnceLock::new();
static CUDA_CONTEXT_ENDED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

static MIGRATION_UNQUIESCED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
static MIGRATION_FAILED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

thread_local! {
    static LAST_MIGRATION_CONTEXT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    static CURRENT_MIGRATION: std::cell::RefCell<Option<MigrationArgs>> = const { std::cell::RefCell::new(None) };
}

/// Observation only: never issue another CUDA call to inspect a failed driver.
/// The context is the last selected handle on this thread, not a fresh query.
pub(super) fn trace_migration_cuda_failure(stage: &str, result: cudaError_enum) {
    if !nixie_common::general::event_trace_enabled() { return; }
    let mono = nixie_common::general::monotonic_timestamp_ns().unwrap_or(0);
    let tid = unsafe { nix::libc::syscall(nix::libc::SYS_gettid) };
    let context = LAST_MIGRATION_CONTEXT.with(|value| value.get());
    let (device,allocation,direction) = CURRENT_MIGRATION.with(|current| {
        current.borrow().as_ref().map(|args| (args.device.0,
            format!("\"{}<{}>\"",args.handle_idx.idx,args.handle_idx.alloc_generation),
            if args.host_to_device {"h2d"} else {"d2h"}))
            .unwrap_or((-1,"null".into(),"worker_init"))
    });
    crate::utils::trace_record(format!("{{\"event_type\":\"migration_cuda_failure\",\"source\":\"sidecar\",\"pid\":{},\"tid\":{},\"device\":{},\"allocation_id\":{},\"direction\":\"{}\",\"monotonic_ns\":{},\"stage\":{:?},\"cuda_result\":{},\"cuda_result_name\":\"{:?}\",\"last_selected_context\":\"0x{:x}\"}}",
        std::process::id(),tid,device,allocation,direction,mono,stage,result as u32,result,context));
}

#[derive(Clone, Copy)]
struct RestoreAllocation { handle: u64, address: u64, size: usize, mapped: bool }


fn select_migration_device(device: i32) -> Result<(), cudaError_enum> {
    let mut context = std::ptr::null_mut();
    checked_cuda(unsafe { cu_api::cuDevicePrimaryCtxRetain(&mut context, device) }, "retain migration context")?;
    if context.is_null() { return Err(cudaError_enum::CUDA_ERROR_INVALID_CONTEXT); }
    checked_cuda(unsafe { cu_api::cuCtxSetCurrent(context) }, "select migration context")?;
    LAST_MIGRATION_CONTEXT.with(|value| value.set(context as usize));
    Ok(())
}

fn checked_cuda(result: cudaError_enum, operation: &str) -> Result<(), cudaError_enum> {
    if result == cudaError_enum::CUDA_SUCCESS { Ok(()) }
    else { trace_migration_cuda_failure(operation,result); warn_eprintln!("Migration {} failed: {:?}", operation, result); Err(result) }
}

fn migration_failed(operation: &str, error: cudaError_enum) {
    MIGRATION_FAILED.store(true, std::sync::atomic::Ordering::SeqCst);
    warn_eprintln!("Migration {} failed; refusing further transfers: {:?}", operation, error);
}

fn rollback_restore(allocation: RestoreAllocation) {
    // Best-effort cleanup is not a successful copy. The process is fail-closed
    // after an error and must not resume if CUDA cannot confirm cleanup.
    if allocation.mapped {
        let _ = checked_cuda(unsafe { cu_api::cuMemUnmap(allocation.address, allocation.size) }, "rollback restore map");
    }
    let _ = checked_cuda(unsafe { cu_api::cuMemRelease(allocation.handle) }, "rollback restore allocation");
}

fn reject_transfer(
    device: i32, stream: cudarc::driver::sys::CUstream, event: CUevent,
    restore: Option<RestoreAllocation>, args: MigrationArgs,
    ret_chan: CallReturnChannel<MigrationResponse>, error: cudaError_enum,
) {
    if error == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
        mark_context_ended(device); let _ = ret_chan.ret(shutdown_response()); return;
    }
    migration_failed("copy/event operation", error);
    // Complete any already submitted copies before their caller can release SHM.
    // A null stream here means the worker already attempted event completion;
    // synchronize the whole context rather than assuming partial work ended.
    let drained = if stream.is_null() { unsafe { cu_api::cuCtxSynchronize() } }
        else { unsafe { cu_api::cuStreamSynchronize(stream) } };
    if drained != cudaError_enum::CUDA_SUCCESS {
        trace_migration_cuda_failure(if stream.is_null() {"drain failed context"} else {"drain failed stream"},drained);
    }
    if drained == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
        mark_context_ended(device); let _ = ret_chan.ret(shutdown_response()); return;
    }
    if drained != cudaError_enum::CUDA_SUCCESS {
        MIGRATION_UNQUIESCED.store(true, std::sync::atomic::Ordering::SeqCst);
        let _ = checked_cuda(drained, "drain failed transfer; GPU resources quarantined");
        let _ = ret_chan.ret(MigrationResponse::Failure {
            reason: format!("CUDA drain unconfirmed: {:?}; transfer resources quarantined", drained), quiescent: false,
        });
        return;
    }
    if let Some(allocation) = restore { rollback_restore(allocation); }
    if !event.is_null() { let _ = checked_cuda(unsafe { cu_api::cuEventDestroy_v2(event) }, "clean failed transfer event"); }
    // Dropping the return channel makes the RPC fail. Never acknowledge Success
    // after an allocation, map, access, copy, event, or cleanup error.
    let _ = ret_chan.ret(MigrationResponse::Failure {
        reason: format!("CUDA transfer failed after confirmed drain: {:?}", error), quiescent: true,
    });
}

fn mark_context_ended(device: i32) {
    // CUDA_ERROR_DEINITIALIZED means the driver is shutting down. It does not
    // prove all DMA has stopped. Preserve allocation metadata and all transfer
    // resources; the daemon pins the SHM reservation until OS-confirmed exit.
    MIGRATION_FAILED.store(true, std::sync::atomic::Ordering::SeqCst);
    MIGRATION_UNQUIESCED.store(true, std::sync::atomic::Ordering::SeqCst);
    if !CUDA_CONTEXT_ENDED.swap(true, std::sync::atomic::Ordering::SeqCst) {
        let mut clock = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
        unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut clock); }
        let mono = clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64;
        crate::utils::trace_record(format!("{{\"event_type\":\"cuda_driver_shutdown_quarantined\",\"pid\":{},\"device\":{},\"monotonic_ns\":{},\"cuda_result\":4,\"quiescent\":false,\"metadata_preserved\":true}}", std::process::id(), device, mono));
    }
}

fn shutdown_response() -> MigrationResponse {
    MigrationResponse::Failure {
        reason: "CUDA_ERROR_DEINITIALIZED (code 4): driver shutting down; DMA unconfirmed, resources quarantined until OS-confirmed exit".into(),
        quiescent: false,
    }
}

fn freed_response(args: &MigrationArgs) -> MigrationResponse {
    MigrationResponse::AlreadyFreed { handle_idx: args.handle_idx, device: args.device,
        size: args.size.iter().map(|size| *size as u64).sum() }
}

pub fn init_memory_migration_ctl() -> MemoryMigrationControl {
    MemoryMigrationControl::new()
}

pub struct MemoryMigrationControl {
    migrators: Mutex<Vec<Option<StreamingMemoryMigrator>>>,
}

impl MemoryMigrationControl {
    pub fn new() -> Self {
        let device_cnt = unsafe {
            let mut count = 0;
            check_cu_err!(
                cu_api::cuDeviceGetCount(&mut count),
                "Failed to get device count"
            );
            count
        };
        let migrators = (0..device_cnt).map(|_| None).collect();
        Self {
            migrators: Mutex::new(migrators),
        }
    }

    pub fn init_device(&self, device_id: i32) {
        let mut migrators = self.migrators.lock().unwrap();
        migrators[device_id as usize]
            .get_or_insert_with(|| StreamingMemoryMigrator::new(device_id));
    }

    pub fn with_device_reset(&self, reset: impl FnOnce() -> cudaError_enum) -> cudaError_enum {
        // Exclude new submissions and finish queued transfers before a reset can
        // remove the shared host registration, including copies on other GPUs.
        let migrators = self.migrators.lock().unwrap();
        let mut context = std::ptr::null_mut();
        check_cu_err!(
            unsafe { cu_api::cuCtxGetCurrent(&mut context) },
            "get context before device reset"
        );
        for migrator in migrators.iter().flatten() {
            set_device(migrator.device_id);
            check_cu_err!(
                unsafe { cu_api::cuStreamSynchronize(migrator.d2h_stream.0) },
                "finish d2h copies before device reset"
            );
            check_cu_err!(
                unsafe { cu_api::cuStreamSynchronize(migrator.h2d_stream.0) },
                "finish h2d copies before device reset"
            );
        }
        check_cu_err!(
            unsafe { cu_api::cuCtxSetCurrent(context) },
            "restore context before device reset"
        );
        reset()
    }

    pub fn migrate(&self, task: CallParameter<MigrationArgs, MigrationResponse>) {
        let mut migrators = self.migrators.lock().unwrap();
        let device_id = task.param.device.0;
        if device_id < 0 || device_id >= MAX_GPUS as i32 {
            warn_eprintln!("Invalid device ID: {}", device_id);
            return;
        }
        let Some(migrator) = migrators.get_mut(device_id as usize).and_then(Option::as_mut) else {
            warn_eprintln!("Migration streams are not initialized for device {}", device_id);
            return;
        };
        migrator.migrate(task);
    }
}

struct CUeventWrapper(CUevent);
unsafe impl Send for CUeventWrapper {}

struct TaskItem {
    event: CUeventWrapper,
    args: MigrationArgs,
    restore: Option<RestoreAllocation>,
    ret_chan: CallReturnChannel<MigrationResponse>,
}

struct StreamingMemoryMigrator {
    device_id: i32,
    d2h_stream: CuStreamWrapper,
    h2d_stream: CuStreamWrapper,
    d2h_sender: flume::Sender<TaskItem>,
    h2d_sender: flume::Sender<TaskItem>,
}

impl StreamingMemoryMigrator {
    pub fn new(device_id: i32) -> Self {
        let (d2h_tx, d2h_rx) = flume::unbounded();
        let (h2d_tx, h2d_rx) = flume::unbounded();
        thread::spawn(move || {
            Self::worker_thread(device_id, d2h_rx);
        });
        thread::spawn(move || {
            Self::worker_thread(device_id, h2d_rx);
        });
        Self {
            device_id,
            d2h_stream: CuStreamWrapper::new(device_id),
            h2d_stream: CuStreamWrapper::new(device_id),
            d2h_sender: d2h_tx,
            h2d_sender: h2d_tx,
        }
    }

    pub fn migrate(&mut self, args: CallParameter<MigrationArgs, MigrationResponse>) {
        let (args, ret_chan) = args.into_parts();
        if nixie_common::general::event_trace_enabled() {
            CURRENT_MIGRATION.with(|current| *current.borrow_mut() = Some(args.clone()));
        }
        if CUDA_CONTEXT_ENDED.load(std::sync::atomic::Ordering::SeqCst) {
            let _ = ret_chan.ret(shutdown_response()); return;
        }
        if MIGRATION_FAILED.load(std::sync::atomic::Ordering::SeqCst) {
            warn_eprintln!("Migration refused after an earlier failed transfer");
            let _ = ret_chan.ret(MigrationResponse::Failure {
                reason: "earlier migration failed".into(),
                quiescent: !MIGRATION_UNQUIESCED.load(std::sync::atomic::Ordering::SeqCst),
            }); return;
        }
        match select_migration_device(self.device_id) {
            Ok(()) => {},
            Err(cudaError_enum::CUDA_ERROR_DEINITIALIZED) => {
                mark_context_ended(self.device_id);
                let _ = ret_chan.ret(shutdown_response()); return;
            }
            Err(error) => { migration_failed("context selection", error); let _ = ret_chan.ret(MigrationResponse::Failure { reason: format!("context selection failed: {:?}", error), quiescent: true }); return; }
        }
        init_mapped_gpu_memory();
        if args.host_buffer_offset.len() != args.size.len() || args.size.is_empty() {
            migration_failed("invalid migration scatter list", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid scatter list".into(), quiescent: true }); return;
        }
        let total_size = match args.size.iter().try_fold(0usize, |sum, size| sum.checked_add(*size as usize)) {
            Some(size) if size > 0 => size,
            _ => { migration_failed("invalid migration byte count", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid byte count".into(), quiescent: true }); return; }
        };
        // Validate every SHM range before submitting any asynchronous copy.
        let mut host_ptrs = Vec::with_capacity(args.size.len());
        for (base, size) in args.host_buffer_offset.iter().zip(&args.size) {
            match get_host_buffer_ptr(*base, *size) {
                Some(pointer) => host_ptrs.push(pointer),
                None => { migration_failed("invalid migration SHM range", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid SHM range".into(), quiescent: true }); return; }
            }
        }
        let table = GENERIC_DATA.get_or_init(should_have_initialized).lock(self.device_id as usize);
        let handle = match table.handle_list.get_handle(args.handle_idx) {
            Some(handle) => handle,
            None => { drop(table); migration_failed("missing migration handle", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "missing migration handle".into(), quiescent: true }); return; }
        };
        if !handle.valid || handle.alloc_generation != args.handle_idx.alloc_generation {
            drop(table);
            let _ = ret_chan.ret(freed_response(&args)); return;
        }
        if handle.size != total_size || handle.on_gpu == args.host_to_device {
            drop(table);
            migration_failed("migration handle residency/size mismatch", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "handle residency/size mismatch".into(), quiescent: true }); return;
        }
        let address = handle.addr;
        let stream = if args.host_to_device { self.h2d_stream.0 } else { self.d2h_stream.0 };
        let mut event = std::ptr::null_mut();
        let mut restore = None;
        let submitted = (|| -> Result<(), cudaError_enum> {
            checked_cuda(unsafe { cu_api::cuEventCreate(&mut event,
                cudarc::driver::sys::CUevent_flags_enum::CU_EVENT_DISABLE_TIMING as u32) }, "create migration event")?;
            if args.host_to_device {
                let mut physical = 0u64;
                checked_cuda(unsafe { cu_api::cuMemCreate(&mut physical, total_size,
                    &default_alloc_prop(self.device_id), 0) }, "create restore allocation")?;
                restore = Some(RestoreAllocation { handle: physical, address, size: total_size, mapped: false });
                checked_cuda(unsafe { cu_api::cuMemMap(address, total_size, 0, physical, 0) }, "map restore allocation")?;
                restore.as_mut().unwrap().mapped = true;
                checked_cuda(unsafe { cu_api::cuMemSetAccess(address, total_size,
                    &default_access_desc(args.device.0), 1) }, "set restore access")?;
            }
            let mut offset = 0u64;
            for ((pointer, size), _) in host_ptrs.iter().zip(&args.size).zip(&args.host_buffer_offset) {
                let result = if args.host_to_device {
                    unsafe { cu_api::cuMemcpyHtoDAsync_v2(address + offset, *pointer as *const _, *size as usize, stream) }
                } else {
                    unsafe { cu_api::cuMemcpyDtoHAsync_v2(*pointer, address + offset, *size as usize, stream) }
                };
                checked_cuda(result, "submit migration copy")?;
                offset += *size as u64;
            }
            checked_cuda(unsafe { cu_api::cuEventRecord(event, stream) }, "record migration event")?;
            Ok(())
        })();
        // No on_gpu=true update is published until the worker confirms that
        // every copy and event completed successfully.
        drop(table);
        if let Err(error) = submitted {
            reject_transfer(self.device_id, stream, event, restore, args, ret_chan, error); return;
        }
        let item = TaskItem { event: CUeventWrapper(event), args, restore, ret_chan };
        let sent = if item.args.host_to_device { self.h2d_sender.send(item) } else { self.d2h_sender.send(item) };
        if let Err(error) = sent {
            let item = error.0;
            reject_transfer(self.device_id, stream, item.event.0, item.restore, item.args,
                item.ret_chan, cudaError_enum::CUDA_ERROR_UNKNOWN);
        }
    }

    fn worker_thread(device_id: i32, req_queue: flume::Receiver<TaskItem>) {
        if let Err(error) = select_migration_device(device_id) {
            if error == cudaError_enum::CUDA_ERROR_DEINITIALIZED { mark_context_ended(device_id); }
            else { migration_failed("worker context selection", error); return; }
        }
        while let Ok(TaskItem { event, args, restore, ret_chan }) = req_queue.recv() {
            if nixie_common::general::event_trace_enabled() {
                CURRENT_MIGRATION.with(|current| *current.borrow_mut() = Some(args.clone()));
            }
            if CUDA_CONTEXT_ENDED.load(std::sync::atomic::Ordering::SeqCst) {
                let _ = ret_chan.ret(shutdown_response()); continue;
            }
            let synchronized = unsafe { cu_api::cuEventSynchronize(event.0) };
            if synchronized != cudaError_enum::CUDA_SUCCESS {
                trace_migration_cuda_failure("synchronize migration event",synchronized);
                // Event failure cannot produce a successful migration response.
                reject_transfer(device_id, std::ptr::null_mut(), event.0, restore, args, ret_chan, synchronized);
                continue;
            }
            let destroyed = unsafe { cu_api::cuEventDestroy_v2(event.0) };
            if destroyed != cudaError_enum::CUDA_SUCCESS {
                trace_migration_cuda_failure("destroy migration event",destroyed);
                reject_transfer(device_id, std::ptr::null_mut(), event.0, restore, args, ret_chan, destroyed);
                continue;
            }
            let mut table = GENERIC_DATA.get_or_init(should_have_initialized).lock(device_id as usize);
            let handle = match table.handle_list.get_handle_mut(args.handle_idx) {
                Some(handle) => handle,
                None => {
                    drop(table);
                    if let Some(allocation) = restore { rollback_restore(allocation); }
                    migration_failed("completion handle missing", cudaError_enum::CUDA_ERROR_INVALID_VALUE); continue;
                }
            };
            if !handle.valid || handle.alloc_generation != args.handle_idx.alloc_generation {
                drop(table);
                if let Some(allocation) = restore { rollback_restore(allocation); }
                let _ = ret_chan.ret(freed_response(&args)); continue;
            }
            if args.host_to_device {
                let Some(allocation) = restore else {
                    drop(table); migration_failed("restore allocation missing at completion", cudaError_enum::CUDA_ERROR_INVALID_VALUE); continue;
                };
                if handle.on_gpu {
                    drop(table); rollback_restore(allocation);
                    migration_failed("restore completion was already resident", cudaError_enum::CUDA_ERROR_INVALID_VALUE); continue;
                }
                handle.cu_handle = Some(allocation.handle);
                handle.on_gpu = true;
            } else {
                if !handle.on_gpu {
                    drop(table); migration_failed("eviction completion lost its source", cudaError_enum::CUDA_ERROR_INVALID_VALUE); continue;
                }
                if let Err(error) = unmap_and_release_mem_handle(handle) {
                    drop(table);
                    if error == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
                        mark_context_ended(device_id); let _ = ret_chan.ret(shutdown_response());
                    } else { migration_failed("eviction unmap/release", error); }
                    continue;
                }
                handle.on_gpu = false;
                handle.cu_handle = None;
            }
            drop(table);
            let response = MigrationResponse::Success {
                handle_idx: args.handle_idx, device: args.device,
                size: args.size.iter().map(|size| *size as u64).sum(),
            };
            if ret_chan.ret(response).is_err() { debug_eprintln!("Failed to send migration response"); }
        }
    }

}

fn get_host_buffer_ptr(host_buffer_offset: u64, size: u32) -> Option<*mut std::ffi::c_void> {
    let ptr = unsafe { global_shm_buffer().at_offset(host_buffer_offset, size as usize) };
    if ptr.is_none() {
        warn_eprintln!(
            "Invalid host buffer: offset={} size={}",
            host_buffer_offset,
            size
        );
        return None;
    };
    Some(ptr.unwrap() as *mut std::ffi::c_void)
}


#[cfg(test)]
mod checked_migration_tests {
    use super::*;
    #[test]
    fn driver_shutdown_never_proves_freed_or_quiescent_memory() {
        assert!(matches!(shutdown_response(), MigrationResponse::Failure { quiescent: false, .. }));
    }
    #[test]
    fn cuda_failures_are_not_successful_copy_completions() {
        assert!(checked_cuda(cudaError_enum::CUDA_SUCCESS, "test").is_ok());
        assert_eq!(checked_cuda(cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY, "test"), Err(cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY));
        assert_eq!(checked_cuda(cudaError_enum::CUDA_ERROR_DEINITIALIZED, "test"), Err(cudaError_enum::CUDA_ERROR_DEINITIALIZED));
        assert!(checked_cuda(cudaError_enum::CUDA_ERROR_INVALID_VALUE, "test").is_err());
    }
}
