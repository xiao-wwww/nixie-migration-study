from pathlib import Path
repo=Path('/home/biubiu/Nixie')
p=repo/'src/common/src/lib.rs';t=p.read_text()
old='''#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub enum MigrationResponse {'''
assert t.count(old)==1 or '    Failure { reason: String },' in t
t=t.replace(old,'''#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum MigrationResponse {
    Failure { reason: String },''')
p.write_text(t)
p=repo/'src/sidecar/src/comm/communication.rs';t=p.read_text()
old='''        fut.await
            .unwrap_or_else(|| todo!("Handle migration request failure"))'''
assert t.count(old)==1 or 'migration controller closed without a successful copy acknowledgement' in t
t=t.replace(old,'''        fut.await.unwrap_or_else(|| MigrationResponse::Failure {
            reason: "migration controller closed without a successful copy acknowledgement".to_string(),
        })''')
p.write_text(t)
p=repo/'src/daemon/src/runtime/migration/execution.rs';t=p.read_text()
def change(old,new,count=1):
    global t
    assert t.count(old)==count,(t.count(old),old[:100])
    t=t.replace(old,new)
start=t.index('#[derive(Default)]\nstruct MigrationAudit')
end=t.index('\nfn response_matches',start)
audit=r'''#[derive(Default)]
struct MigrationAudit {
    errors: Mutex<Vec<String>>,
    cancellation: Mutex<Option<watch::Sender<bool>>>,
    workers: std::sync::atomic::AtomicUsize,
    worker_changed: tokio::sync::Notify,
}

impl MigrationAudit {
    fn fail(&self, error: String) {
        let mut errors = self.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let first = errors.is_empty();
        if errors.len() < 32 { errors.push(error); }
        drop(errors);
        if first {
            if let Some(cancel) = self.cancellation.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).as_ref() {
                let _ = cancel.send(false);
            }
        }
    }

    async fn drain(&self) {
        loop {
            let changed = self.worker_changed.notified();
            if self.workers.load(std::sync::atomic::Ordering::SeqCst) == 0 { return; }
            changed.await;
        }
    }
}

struct MigrationWorkerGuard(Option<Arc<MigrationAudit>>);
impl MigrationWorkerGuard {
    fn new() -> Self {
        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        if let Some(audit) = &audit { audit.workers.fetch_add(1, std::sync::atomic::Ordering::SeqCst); }
        Self(audit)
    }
}
impl Drop for MigrationWorkerGuard {
    fn drop(&mut self) {
        if let Some(audit) = &self.0 {
            audit.workers.fetch_sub(1, std::sync::atomic::Ordering::SeqCst);
            audit.worker_changed.notify_waiters();
        }
    }
}

tokio::task_local! { static MIGRATION_AUDIT: Arc<MigrationAudit>; }

fn migration_failure(error: impl Into<String>) {
    let error = error.into();
    let _ = MIGRATION_AUDIT.try_with(|audit| audit.fail(error));
}

async fn migration_scope<F: Future>(future: F) -> F::Output {
    let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
    let checked = async move {
        match AssertUnwindSafe(future).catch_unwind().await {
            Ok(value) => value,
            Err(payload) => {
                migration_failure("migration worker panicked");
                std::panic::resume_unwind(payload)
            }
        }
    };
    match audit {
        Some(audit) => MIGRATION_AUDIT.scope(audit, checked).await,
        None => checked.await,
    }
}

fn migration_spawn<F>(future: F) -> tokio::task::JoinHandle<F::Output>
where F: Future + Send + 'static, F::Output: Send + 'static {
    let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
    let guard = MigrationWorkerGuard::new();
    tokio::spawn(async move {
        let _guard = guard;
        match audit {
            Some(audit) => MIGRATION_AUDIT.scope(audit, migration_scope(future)).await,
            None => migration_scope(future).await,
        }
    })
}

fn migration_spawn_blocking<F, T>(function: F) -> tokio::task::JoinHandle<T>
where F: FnOnce() -> T + Send + 'static, T: Send + 'static {
    let guard = MigrationWorkerGuard::new();
    tokio::task::spawn_blocking(move || {
        let _guard = guard;
        match std::panic::catch_unwind(AssertUnwindSafe(function)) {
            Ok(value) => value,
            Err(payload) => {
                if let Some(audit) = &_guard.0 { audit.fail("blocking migration copy worker panicked".into()); }
                std::panic::resume_unwind(payload)
            }
        }
    })
}
'''
t=t[:start]+audit+t[end:]
change('''    match response {
        MigrationResponse::Success''','''    match response {
        MigrationResponse::Failure { .. } => false,
        MigrationResponse::Success''')
old='''        MIGRATION_AUDIT.scope(audit.clone(), migration_scope(self.run_inner())).await;
        let errors = audit.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());'''
new='''        let timer_audit = audit.clone();
        let deadline = tokio::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_secs(30)).await;
            timer_audit.fail("migration exceeded the 30 second deadline; cancelling and draining workers".into());
        });
        let outcome = MIGRATION_AUDIT.scope(audit.clone(), AssertUnwindSafe(self.run_inner()).catch_unwind()).await;
        if outcome.is_err() { audit.fail("migration coordinator panicked".into()); }
        deadline.abort();
        let _ = deadline.await;
        // Do not release the scheduler to another migration while a detached
        // child or an uncancellable blocking copy can still touch its SHM.
        audit.drain().await;
        let errors = audit.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());'''
change(old,new)
change('''        if let Err(_) = $res {''','''        if let Err(_) = $res {''') # assert existing macro retained
change('''        tokio::select! {
            _ = $cancel_rx.changed()''','''        if !*$cancel_rx.borrow() {
            migration_failure("migration cancelled before operation started");
            return;
        }
        tokio::select! {
            _ = $cancel_rx.changed()''')
change('''        if $cancel_rx.has_changed().is_ok_and(|v| v) {''','''        if !*$cancel_rx.borrow() || $cancel_rx.has_changed().is_ok_and(|v| v) {''')
change('''format!("D2H response identity/size mismatch for {:?}", src_buffer_id)''','''format!("Invalid or failed D2H response for {:?}: {:?}", src_buffer_id, resp)''')
change('''format!("H2D response identity/size mismatch for {:?}", buffer_id)''','''format!("Invalid or failed H2D response for {:?}: {:?}", buffer_id, response)''')
change('''                        MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),''','''                        MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
                        MigrationResponse::Failure { .. } => (None, Some(false), Some("Failure")),''')
change('''                MigrationResponse::Success { size, .. } => size,''','''                MigrationResponse::Success { size, .. } => size,
                MigrationResponse::Failure { reason } => {
                    migration_failure(format!("GPU space token reported failure: {}", reason)); return;
                },''')
change('''
                MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),''','''
                MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
                MigrationResponse::Failure { .. } => (None, Some(false), Some("Failure")),''',count=1)
# Above match includes indentation-aware source; make sure each enum match is exhaustive.
start=t.index('    async fn run_inner')
t=t[:start]+t[start:].replace('tokio::task::spawn_blocking(', 'migration_spawn_blocking(')
change('''    while !(next_shm_handling.is_empty() && req_for_shm_rx.is_closed()) {
        if next_shm_handling''','''    while !(next_shm_handling.is_empty() && req_for_shm_rx.is_closed()) {
        if !*cancel_rx.borrow() {
            migration_failure("SHM backend cancelled before next operation"); break;
        }
        if next_shm_handling''')
change('''        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        pending_copies.spawn(async move {''','''        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        let guard = MigrationWorkerGuard::new();
        pending_copies.spawn(async move {
            let _guard = guard;''')
p.write_text(t)
print('CHECKED_MIGRATION_PROTOCOL_AND_DRAIN_APPLIED')
