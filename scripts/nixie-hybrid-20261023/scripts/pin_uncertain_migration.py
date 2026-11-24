from pathlib import Path
repo=Path('/home/biubiu/Nixie')
p=repo/'src/common/src/lib.rs';t=p.read_text();assert t.count('Failure { reason: String },')==1
p.write_text(t.replace('Failure { reason: String },','Failure { reason: String, quiescent: bool },'))
p=repo/'src/sidecar/src/comm/communication.rs';t=p.read_text();old='''            reason: "migration controller closed without a successful copy acknowledgement".to_string(),'''
assert t.count(old)==1;p.write_text(t.replace(old,old+'\n            quiescent: false,'))
p=repo/'src/daemon/src/runtime/migration/execution.rs';t=p.read_text()
def change(old,new):
    global t
    assert t.count(old)==1,(t.count(old),old[:100])
    t=t.replace(old,new)
helper='''
/// An RPC deadline or an unsuccessful CUDA drain does not establish that DMA
/// stopped. Keep the reservation and this worker alive until process death;
/// cancellation/deadline must not release these bytes for another transfer.
async fn wait_for_uncertain_transfer_exit(pid: i32, reason: &str) {
    migration_failure(format!("unconfirmed DMA quiescence for pid {}: {}", pid, reason));
    tracing::error!("Migration keeps SHM pinned until OS confirms pid {} exited: {}", pid, reason);
    while nixie_common::general::process_is_alive(pid) {
        tokio::time::sleep(std::time::Duration::from_millis(25)).await;
    }
}

fn response_is_quiescent_failure(response: &MigrationResponse) -> bool {
    matches!(response, MigrationResponse::Failure { quiescent: true, .. })
}
'''
change('fn response_matches(',helper+'\nfn response_matches(')
change('''                        migration_failure(format!("Invalid or failed D2H response for {:?}: {:?}", src_buffer_id, resp));
                        out_data_ready_tx.cancel''','''                        migration_failure(format!("Invalid or failed D2H response for {:?}: {:?}", src_buffer_id, resp));
                        if !response_is_quiescent_failure(&resp) {
                            wait_for_uncertain_transfer_exit(out_from_gpu_pid, "failed or invalid D2H acknowledgement").await;
                        }
                        out_data_ready_tx.cancel''')
change('''                    tracing::warn!("Failed to complete D2H migration RPC to live source process");
                    out_data_ready_tx.cancel''','''                    tracing::warn!("Failed to complete D2H migration RPC to live source process");
                    wait_for_uncertain_transfer_exit(out_from_gpu_pid, "D2H transport failure").await;
                    out_data_ready_tx.cancel''')
change('''                migration_failure(format!("Invalid or failed H2D response for {:?}: {:?}", buffer_id, response));
                return Err(buffer_id);''','''                migration_failure(format!("Invalid or failed H2D response for {:?}: {:?}", buffer_id, response));
                if !response_is_quiescent_failure(&response) {
                    wait_for_uncertain_transfer_exit(buffer_id.pid, "failed or invalid H2D acknowledgement").await;
                }
                return Err(buffer_id);''')
change('MigrationResponse::Failure { reason } => {','MigrationResponse::Failure { reason, .. } => {')
change('''            tracing::warn!("Failed to complete H2D migration RPC to destination process");
            return Err(buffer_id);''','''            tracing::warn!("Failed to complete H2D migration RPC to destination process");
            wait_for_uncertain_transfer_exit(buffer_id.pid, "H2D transport failure").await;
            return Err(buffer_id);''')
p.write_text(t)
p=repo/'src/sidecar/src/memory/streaming.rs';t=p.read_text()
def change(old,new):
    global t
    assert t.count(old)==1,(t.count(old),old[:100])
    t=t.replace(old,new)
change('''static MIGRATION_FAILED:''','''static MIGRATION_UNQUIESCED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
static MIGRATION_FAILED:''')
change('''    let _ = checked_cuda(drained, "drain failed transfer");
    if let Some(allocation)''','''    if drained != cudaError_enum::CUDA_SUCCESS {
        MIGRATION_UNQUIESCED.store(true, std::sync::atomic::Ordering::SeqCst);
        let _ = checked_cuda(drained, "drain failed transfer; GPU resources quarantined");
        let _ = ret_chan.ret(MigrationResponse::Failure {
            reason: format!("CUDA drain unconfirmed: {:?}; transfer resources quarantined", drained), quiescent: false,
        });
        return;
    }
    if let Some(allocation)''')
change('''    drop(ret_chan);
}''','''    let _ = ret_chan.ret(MigrationResponse::Failure {
        reason: format!("CUDA transfer failed after confirmed drain: {:?}", error), quiescent: true,
    });
}''')
change('''            warn_eprintln!("Migration refused after an earlier failed transfer"); return;''','''            warn_eprintln!("Migration refused after an earlier failed transfer");
            let _ = ret_chan.ret(MigrationResponse::Failure {
                reason: "earlier migration failed".into(),
                quiescent: !MIGRATION_UNQUIESCED.load(std::sync::atomic::Ordering::SeqCst),
            }); return;''')
# No admission request is permitted from the migration controller: it is the
# controller which would have to receive the resulting Enable acknowledgement.
helper='''
fn select_migration_device(device: i32) -> Result<(), cudaError_enum> {
    let mut context = std::ptr::null_mut();
    checked_cuda(unsafe { cu_api::cuDevicePrimaryCtxRetain(&mut context, device) }, "retain migration context")?;
    if context.is_null() { return Err(cudaError_enum::CUDA_ERROR_INVALID_CONTEXT); }
    checked_cuda(unsafe { cu_api::cuCtxSetCurrent(context) }, "select migration context")
}
'''
change('fn checked_cuda(',helper+'\nfn checked_cuda(')
t=t.replace('crate::utils::try_set_device(', 'select_migration_device(')
# Pre-submission validation failures are quiescent and can fail immediately.
replacements=[
('Err(error) => { migration_failed("context selection", error); return; }','Err(error) => { migration_failed("context selection", error); let _ = ret_chan.ret(MigrationResponse::Failure { reason: format!("context selection failed: {:?}", error), quiescent: true }); return; }'),
('migration_failed("invalid migration scatter list", cudaError_enum::CUDA_ERROR_INVALID_VALUE); return;','migration_failed("invalid migration scatter list", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid scatter list".into(), quiescent: true }); return;'),
('migration_failed("invalid migration byte count", cudaError_enum::CUDA_ERROR_INVALID_VALUE); return;','migration_failed("invalid migration byte count", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid byte count".into(), quiescent: true }); return;'),
('migration_failed("invalid migration SHM range", cudaError_enum::CUDA_ERROR_INVALID_VALUE); return;','migration_failed("invalid migration SHM range", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "invalid SHM range".into(), quiescent: true }); return;'),
('migration_failed("missing migration handle", cudaError_enum::CUDA_ERROR_INVALID_VALUE); return;','migration_failed("missing migration handle", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "missing migration handle".into(), quiescent: true }); return;'),
('migration_failed("migration handle residency/size mismatch", cudaError_enum::CUDA_ERROR_INVALID_VALUE); return;','migration_failed("migration handle residency/size mismatch", cudaError_enum::CUDA_ERROR_INVALID_VALUE); let _ = ret_chan.ret(MigrationResponse::Failure { reason: "handle residency/size mismatch".into(), quiescent: true }); return;'),
]
for old,new in replacements:change(old,new)
p.write_text(t)
print('UNCERTAIN_DMA_PINNING_APPLIED')
