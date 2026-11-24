"""Handle a destroyed CUDA runtime as cancelled data, never as a copied buffer."""
from pathlib import Path
import subprocess
repo=Path('/home/biubiu/Nixie')
out=Path('/home/biubiu/nixie-experiments/auto-residency-20261023/env')
subprocess.run(['git','diff','--no-ext-diff','HEAD'],cwd=repo,stdout=(out/'before-teardown-fix.patch').open('w'),check=True)
def change(name,old,new):
    p=repo/name;t=p.read_text()
    if t.count(old)!=1:raise RuntimeError(f'{name}: context count {t.count(old)}')
    p.write_text(t.replace(old,new))

change('src/sidecar/src/utils.rs','pub(crate) fn set_device(dev: i32) {',
'''pub(crate) fn set_device(dev: i32) {
    let result = try_set_device(dev);
    assert!(result.is_ok(), "Failed to select CUDA device: {:?}", result);
}

pub(crate) fn try_set_device(dev: i32) -> Result<(), cudaError_enum> {''')
change('src/sidecar/src/utils.rs',
'''    check_cu_err!(res, "cuCtxGetCurrent");
    assert!(!cu_ctx.is_null());
    let res = unsafe { cu_api::cuCtxSetCurrent(cu_ctx) };
    check_cu_err!(res, "cuCtxSetCurrent");''',
'''    if res != cudaError_enum::CUDA_SUCCESS { return Err(res); }
    if cu_ctx.is_null() { return Err(cudaError_enum::CUDA_ERROR_INVALID_CONTEXT); }
    let res = unsafe { cu_api::cuCtxSetCurrent(cu_ctx) };
    if res == cudaError_enum::CUDA_SUCCESS { Ok(()) } else { Err(res) }''')

path='src/sidecar/src/memory/streaming.rs'
change(path,'pub static MEMORY_MIGRATION_CTL: OnceLock<MemoryMigrationControl> = OnceLock::new();',
'''pub static MEMORY_MIGRATION_CTL: OnceLock<MemoryMigrationControl> = OnceLock::new();
static CUDA_CONTEXT_ENDED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

fn mark_context_ended(device: i32) {
    if !CUDA_CONTEXT_ENDED.swap(true, std::sync::atomic::Ordering::SeqCst) {
        let mut clock = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
        unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut clock); }
        let mono = clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64;
        eprintln!("{{\\\"event_type\\\":\\\"cuda_context_ended\\\",\\\"pid\\\":{},\\\"device\\\":{},\\\"monotonic_ns\\\":{}}}", std::process::id(), device, mono);
        // CUDA_ERROR_DEINITIALIZED means the driver has destroyed all contexts.
        // Clear stale residency metadata only; never call CUDA during teardown.
        if let Some(data) = GENERIC_DATA.get() {
            for index in 0..MAX_GPUS { data.lock(index).entry.reinit(); }
        }
    }
}

fn freed_response(args: &MigrationArgs) -> MigrationResponse {
    MigrationResponse::AlreadyFreed { handle_idx: args.handle_idx, device: args.device,
        size: args.size.iter().map(|size| *size as u64).sum() }
}''')
change(path,
'''        let (args, ret_chan) = args.into_parts();
        set_device(self.device_id);''',
'''        let (args, ret_chan) = args.into_parts();
        if CUDA_CONTEXT_ENDED.load(std::sync::atomic::Ordering::SeqCst) {
            let _ = ret_chan.ret(freed_response(&args)); return;
        }
        match crate::utils::try_set_device(self.device_id) {
            Ok(()) => {},
            Err(cudaError_enum::CUDA_ERROR_DEINITIALIZED) => {
                mark_context_ended(self.device_id);
                let _ = ret_chan.ret(freed_response(&args)); return;
            }
            Err(error) => { warn_eprintln!("Migration context selection failed: {:?}", error); return; }
        }''')
change(path,
'''            check_cu_err!(
                unsafe { cu_api::cuEventSynchronize(event.0) },
                "Failed to synchronize CUDA event"
            );''',
'''            let synchronized = unsafe { cu_api::cuEventSynchronize(event.0) };
            if synchronized == cudaError_enum::CUDA_ERROR_DEINITIALIZED {
                mark_context_ended(device_id);
                let _ = ret_chan.ret(freed_response(&args)); continue;
            }
            if synchronized != cudaError_enum::CUDA_SUCCESS {
                warn_eprintln!("Migration event synchronize failed: {:?}", synchronized); continue;
            }''')

# A cancellation is not a successful data-ready notification. Carry it to the
# backend planner so no uninitialized SHM can be copied or waited on forever.
path='src/daemon/src/runtime/migration/channel.rs'
change(path,'inner: mpsc::UnboundedSender<BufferId>,','inner: mpsc::UnboundedSender<(BufferId, bool)>,')
change(path,'inner: mpsc::UnboundedReceiver<BufferId>,','inner: mpsc::UnboundedReceiver<(BufferId, bool)>,')
change(path,
'''        self.inner.send(buffer_id)
    }
}

pub(super) struct OutDataReadyRx''',
'''        self.inner.send((buffer_id, true)).map_err(|error| mpsc::error::SendError(error.0.0))
    }

    pub fn cancel(&self, buffer_id: BufferId) {
        let _ = self.inner.send((buffer_id, false));
    }
}

pub(super) struct OutDataReadyRx''')
change(path,
'''    pub async fn recv(&mut self) -> Option<(BufferId, BufferLocation)> {
        while let Some(buf_id) = self.inner.recv().await {
            if let Some(location) = self.move_to.remove(&buf_id) {
                return Some((buf_id, location));''',
'''    pub async fn recv(&mut self) -> Option<(BufferId, BufferLocation, bool)> {
        while let Some((buf_id, valid)) = self.inner.recv().await {
            if let Some(location) = self.move_to.remove(&buf_id) {
                return Some((buf_id, location, valid));''')

path='src/daemon/src/runtime/migration/execution.rs'
change(path,
'''                Ok(resp) => {
                    let (bytes, success, error) = match resp {''',
'''                Ok(resp) => {
                    if matches!(resp, MigrationResponse::AlreadyFreed { .. }) {
                        migration_event("cancelled", &src_buffer_id, "gpu", "shm", event_start,
                            None, None, Some("AlreadyFreed: no copy performed"));
                        let _ = gpu_mem_token_tx.send(resp);
                        out_data_ready_tx.cancel(src_buffer_id.clone());
                        drop(guard);
                        let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                        continue;
                    }
                    let (bytes, success, error) = match resp {''')
change(path,
'''                    Some((buf_id, expected_location)) => {
                        handle_unfinished_shm_entry(''',
'''                    Some((buf_id, expected_location, valid)) => {
                        if !valid { next_shm_handling.remove(&buf_id); continue; }
                        handle_unfinished_shm_entry(''')
subprocess.run(['git','diff','--check'],cwd=repo,check=True)
print('CUDA_TEARDOWN_CANCELLATION_PATCH_APPLIED')
