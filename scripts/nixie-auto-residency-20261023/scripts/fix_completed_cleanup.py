"""Treat driver teardown during migration cleanup as cancellation, never successful copying."""
from pathlib import Path
repo=Path('/home/biubiu/Nixie')
def change(name,old,new):
    path=repo/name;text=path.read_text()
    assert text.count(old)==1,(name,text.count(old))
    path.write_text(text.replace(old,new))

change('src/daemon/src/runtime/schedule/policy.rs',
'''        if !nixie_common::general::event_trace_enabled() {return;}
        let candidates=self.research_candidates()''',
'''        if !nixie_common::general::event_trace_enabled() || self.sched_req.is_empty() {return;}
        let candidates=self.research_candidates()''')
change('src/sidecar/src/memory/mod.rs',
'''pub(super) fn unmap_and_release_mem_handle(handle: &PhysicalMemoryHandle) {
    // unmap first, where the access will be invalidated automatically
    check_cu_err!(
        unsafe { cu_api::cuMemUnmap(handle.addr, handle.size) },
        "Failed to unmap memory"
    );

    // then release physical allocation
    check_cu_err!(
        unsafe { cu_api::cuMemRelease(handle.cu_handle.unwrap()) },
        "Failed to release memory"
    );
}''',
'''pub(super) fn unmap_and_release_mem_handle(handle: &PhysicalMemoryHandle) -> Result<(), cudaError_enum> {
    // Stop on the first failed operation, including driver teardown.
    let unmapped = unsafe { cu_api::cuMemUnmap(handle.addr, handle.size) };
    if unmapped != cudaError_enum::CUDA_SUCCESS { return Err(unmapped); }
    let released = unsafe { cu_api::cuMemRelease(handle.cu_handle.unwrap()) };
    if released != cudaError_enum::CUDA_SUCCESS { return Err(released); }
    Ok(())
}''')
change('src/sidecar/src/memory/streaming.rs',
'''        check_cu_err!(
            unsafe {
                cu_api::cuEventCreate(
                    &mut event,
                    cudarc::driver::sys::CUevent_flags_enum::CU_EVENT_DISABLE_TIMING as u32,
                )
            },
            "Failed to create CUDA event"
        );''',
'''        let created = unsafe { cu_api::cuEventCreate(
            &mut event, cudarc::driver::sys::CUevent_flags_enum::CU_EVENT_DISABLE_TIMING as u32,
        ) };
        if created == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
            mark_context_ended(self.device_id);
            let _ = ret_chan.ret(freed_response(&args)); return;
        }
        if created != cudaError_enum::CUDA_SUCCESS {
            warn_eprintln!("Migration event creation failed: {:?}", created); return;
        }''')
change('src/sidecar/src/memory/streaming.rs',
'''            // wait for the event to complete
            let synchronized''',
'''            if CUDA_CONTEXT_ENDED.load(std::sync::atomic::Ordering::SeqCst) {
                let _ = ret_chan.ret(freed_response(&args)); continue;
            }
            // wait for the event to complete
            let synchronized''')
change('src/sidecar/src/memory/streaming.rs',
'''            check_cu_err!(
                unsafe { cu_api::cuEventDestroy_v2(event.0) },
                "Failed to destroy CUDA event"
            );''',
'''            let destroyed = unsafe { cu_api::cuEventDestroy_v2(event.0) };
            if destroyed == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
                mark_context_ended(device_id);
                let _ = ret_chan.ret(freed_response(&args)); continue;
            }
            if destroyed != cudaError_enum::CUDA_SUCCESS {
                warn_eprintln!("Migration event cleanup failed: {:?}", destroyed); continue;
            }''')
change('src/sidecar/src/memory/streaming.rs',
'''                        unmap_and_release_mem_handle(handle);
                        handle.on_gpu = false;''',
'''                        if let Err(error) = unmap_and_release_mem_handle(handle) {
                            // Release the allocation-table mutex before clearing stale metadata.
                            drop(table);
                            if error == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
                                mark_context_ended(device_id);
                                let _ = ret_chan.ret(freed_response(&args));
                            } else {
                                warn_eprintln!("Migration memory cleanup failed: {:?}", error);
                            }
                            continue;
                        }
                        handle.on_gpu = false;''')
print('COMPLETED_CONTEXT_CLEANUP_GUARDED')
