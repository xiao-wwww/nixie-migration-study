use std::{
    cell::Cell,
    collections::BTreeMap,
    sync::{Condvar, Mutex, MutexGuard, OnceLock, atomic::AtomicBool},
    time::{Duration, SystemTime},
};

use colored::Colorize;
use nixie_common::{
    ActivityUpdate, ActivityUpdateContent, MemoryRequest, ProcessLocalDeviceId, SchedulingArgs,
    general::CallParameter,
};
use stats::LaunchStats;
use nixie_common::rpc::ScheduleAck;

use crate::{
    cu_api, debug_eprintln, env_config::sidecar_config,
    intercept::cuda_mem_get_info_impl, intercept_launch::is_during_capture, set_device,
    warn_eprintln,
};

mod stats;
pub(crate) use stats::LaunchType;

pub(crate) static SCHED_CTL: Scheduler = Scheduler::new();

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ProgramState {
    Running,
    Paused,
    Quiescing,
}

struct Context {
    program_state: ProgramState,
    stats: LaunchStats,
    last_state_to_running: SystemTime,
    next_update_counter: u64,
    in_flight_submissions: usize,
    quiesce_sequence: u64,
    quiesce_failure: Option<String>,
    next_submission_ticket: u64,
    submission_waiters: BTreeMap<u64, bool>,
}

impl Context {
    pub const fn new() -> Self {
        Self {
            program_state: ProgramState::Paused,
            stats: LaunchStats::new(),
            last_state_to_running: SystemTime::UNIX_EPOCH,
            next_update_counter: 1,
            in_flight_submissions: 0,
            quiesce_sequence: 0,
            quiesce_failure: None,
            next_submission_ticket: 1,
            submission_waiters: BTreeMap::new(),
        }
    }

    pub fn incr_counter(&mut self) -> u64 {
        let current = self.next_update_counter;
        self.next_update_counter = self.next_update_counter.wrapping_add(1);
        current
    }

    pub fn set_as_running(&mut self) {
        self.program_state = ProgramState::Running;
        self.last_state_to_running = SystemTime::now();
        // Reserve the lease BEFORE notifying a waiter. A subsequent Disable
        // must wait even if the granted thread has not resumed on the CPU yet.
        for granted in self.submission_waiters.values_mut() {
            if !*granted {
                *granted = true;
                self.in_flight_submissions += 1;
            }
        }
    }

    pub fn since_last_state_to_running(&self) -> Duration {
        SystemTime::now()
            .duration_since(self.last_state_to_running)
            .unwrap_or_default()
    }
}

pub(crate) struct Scheduler {
    allow_running: Mutex<Context>,
    cond_var: Condvar,
}

/// Both group-size controls use the same submission/quiescence protocol.
pub(crate) fn hybrid_enabled() -> bool {
    hybrid_max_active().is_some()
}

fn hybrid_max_active() -> Option<u32> {
    static CONFIG: OnceLock<Option<u32>> = OnceLock::new();
    *CONFIG.get_or_init(|| match std::env::var("NIXIE_HYBRID_MAX_ACTIVE").as_deref() {
        Ok("1") => Some(1), Ok("2") => Some(2), _ => None,
    })
}

struct HostThreadOwner {
    owner: Mutex<Option<std::thread::ThreadId>>,
}

impl HostThreadOwner {
    const fn new() -> Self { Self { owner: Mutex::new(None) } }

    fn check_or_bind(&self) -> bool {
        let current = std::thread::current().id();
        let mut owner = self.owner.lock().unwrap();
        match *owner {
            Some(bound) => bound == current,
            None => { *owner = Some(current); true }
        }
    }

    fn is_current(&self) -> bool {
        *self.owner.lock().unwrap() == Some(std::thread::current().id())
    }
}

static HYBRID_HOST_OWNER: HostThreadOwner = HostThreadOwner::new();

/// The bounded pilot has one user CUDA submission thread. Without this guard,
/// a second thread could register an unadmitted allocation waiter just before
/// an ordinary Enable grants this process's pending tickets.
pub(crate) fn hybrid_api_allowed() -> bool {
    if nixie_common::cohort::enabled() {
        static FIRST_E5_ENTRY:std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(true);
        if FIRST_E5_ENTRY.swap(false,std::sync::atomic::Ordering::Relaxed) {crate::init::e5_initialization_event("guarded_cuda_entry");}
        if cohort::check_allocator().is_err() {return false;}
        if let Err(error)=cohort::check_primary_context(false) {cohort::poison(&error);return false;}
        crate::init::init_all_entrypoint();
    }
    !hybrid_enabled() || HYBRID_HOST_OWNER.check_or_bind()
}

/// Pins an admitted host submission until both the CUDA call and its metadata
/// changes finish. No scheduler mutex is held across CUDA, IPC, or table locks.
pub(crate) struct SubmissionPermit<'a> {
    scheduler: &'a Scheduler,
    counted: bool,
    // Submission depth is thread local, so a lease must never move threads.
    _not_send: std::marker::PhantomData<std::rc::Rc<()>>,
}

thread_local! { static SUBMISSION_DEPTH: Cell<usize> = const { Cell::new(0) }; }

pub(crate) fn submission_active_on_thread() -> bool {
    SUBMISSION_DEPTH.with(|depth| depth.get() != 0)
}

impl<'a> SubmissionPermit<'a> {
    fn new(scheduler: &'a Scheduler, counted: bool) -> Self {
        SUBMISSION_DEPTH.with(|depth| depth.set(depth.get() + 1));
        Self { scheduler, counted, _not_send: std::marker::PhantomData }
    }
}

impl Drop for SubmissionPermit<'_> {
    fn drop(&mut self) {
        SUBMISSION_DEPTH.with(|depth| {
            assert!(depth.get() > 0);
            depth.set(depth.get() - 1);
        });
        if !self.counted { return; }
        let mut context = self.scheduler.allow_running.lock().unwrap();
        assert!(context.in_flight_submissions > 0);
        context.in_flight_submissions -= 1;
        self.scheduler.cond_var.notify_all();
    }
}

fn quiesce_event(event: &str, sequence: u64, in_flight: usize, sync_success: bool) {
    if !nixie_common::general::event_trace_enabled() { return; }
    if let Some(now) = nixie_common::general::monotonic_timestamp_ns() {
        crate::utils::trace_record(format!("{{\"event_type\":\"{}\",\"source\":\"sidecar\",\"pid\":{},\"monotonic_ns\":{},\"sequence\":{},\"in_flight\":{},\"sync_success\":{}}}",
            event, std::process::id(), now, sequence, in_flight, sync_success));
    }
}

fn quiesce_leases_drained_event(sequence: u64, active_leases: usize) {
    if !nixie_common::general::event_trace_enabled() { return; }
    if let Some(now) = nixie_common::general::monotonic_timestamp_ns() {
        let tid = unsafe { nix::libc::syscall(nix::libc::SYS_gettid) };
        // The daemon's active-set epoch is not transmitted in SchedulingArgs.
        // Preserve that absence instead of inventing it from a local sequence.
        crate::utils::trace_record(format!("{{\"event_type\":\"quiesce_leases_drained\",\"source\":\"sidecar\",\"pid\":{},\"tid\":{},\"monotonic_ns\":{},\"epoch\":null,\"sequence\":{},\"active_leases\":{}}}",
            std::process::id(), tid, now, sequence, active_leases));
    }
}

/// Unlike set_device, this path never asks the daemon for memory. In particular
/// it is safe on the controller thread while the daemon awaits Disable.
fn quiesce_cuda_stage(sequence: u64, stage: &str, result: cudarc::driver::sys::CUresult,
    context: cudarc::driver::sys::CUcontext) {
    if !nixie_common::general::event_trace_enabled() { return; }
    if let Some(now) = nixie_common::general::monotonic_timestamp_ns() {
        let tid = unsafe { nix::libc::syscall(nix::libc::SYS_gettid) };
        crate::utils::trace_record(format!("{{\"event_type\":\"quiesce_cuda_stage\",\"source\":\"sidecar\",\"pid\":{},\"tid\":{},\"monotonic_ns\":{},\"sequence\":{},\"stage\":\"{}\",\"cuda_result\":{},\"cuda_result_name\":\"{:?}\",\"context\":\"{:p}\"}}",
            std::process::id(), tid, now, sequence, stage, result as u32, result, context));
    }
}

mod bounded;
pub(crate) mod cohort;

fn synchronize_hybrid_device(sequence: u64) -> Result<(), String> {
    if std::env::var("NIXIE_HYBRID_TEST_FAIL_SYNC").as_deref() == Ok("1") {
        return Err("INJECTED_TEST: Hybrid Disable synchronization failure requested".to_string());
    }
    use cudarc::driver::sys::cudaError_enum::CUDA_SUCCESS;
    unsafe {
        let mut count = 0;
        let result = cu_api::cuDeviceGetCount(&mut count);
        quiesce_cuda_stage(sequence, "device_enumeration", result, std::ptr::null_mut());
        if result != CUDA_SUCCESS { return Err(format!("Disable device enumeration failed: {:?} (code {})", result, result as u32)); }
        if count != 1 { return Err(format!("Hybrid requires exactly one visible GPU, observed {}", count)); }
        let mut context = std::ptr::null_mut();
        let result = cu_api::cuDevicePrimaryCtxRetain(&mut context, 0);
        quiesce_cuda_stage(sequence, "primary_context_retain", result, context);
        if result != CUDA_SUCCESS { return Err(format!("Disable context retain failed: {:?} (code {})", result, result as u32)); }
        let result = cu_api::cuCtxSetCurrent(context);
        quiesce_cuda_stage(sequence, "context_select", result, context);
        let synchronized = if result == CUDA_SUCCESS {
            let result = cu_api::cuCtxSynchronize();
            quiesce_cuda_stage(sequence, "context_synchronize", result, context);
            result
        } else { result };
        if synchronized == cudarc::driver::sys::cudaError_enum::CUDA_ERROR_DEINITIALIZED {
            // The driver is closing, so even releasing our temporary retain
            // is no longer a valid CUDA cleanup path. Leave it to process
            // teardown, keep the failed gate shut, and wait for OS death.
            return Err(format!("Disable {} failed: {:?} (code {})",
                if result == CUDA_SUCCESS { "context synchronization" } else { "context selection" }, synchronized, synchronized as u32));
        }
        let released = cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);
        quiesce_cuda_stage(sequence, "primary_context_release", released, context);
        if synchronized != CUDA_SUCCESS { return Err(format!("Disable {} failed: {:?} (code {})",
            if result == CUDA_SUCCESS { "context synchronization" } else { "context selection" }, synchronized, synchronized as u32)); }
        if released != CUDA_SUCCESS { return Err(format!("Disable context release failed: {:?} (code {})", released, released as u32)); }
        Ok(())
    }
}

impl Scheduler {
    pub const fn new() -> Self {
        Self {
            allow_running: Mutex::new(Context::new()),
            cond_var: Condvar::new(),
        }
    }

    pub fn set_allow_running(&'static self, params: CallParameter<SchedulingArgs, Result<ScheduleAck, String>>) {
        self.spawn_idle_monitor_once();
        if hybrid_enabled() {
            let result = match params.param {
                SchedulingArgs::Enable => {
                    self.enable_hybrid()
                }
                SchedulingArgs::Disable => {
                    match self.begin_quiescence_timeout(Duration::from_secs(5)) {
                        Ok(sequence) => {
                            let result = synchronize_hybrid_device(sequence);
                            let mut context = self.allow_running.lock().unwrap();
                            // Failed synchronization must never be interpreted
                            // as migration-safe, nor undone by a later Enable.
                            context.program_state = ProgramState::Paused;
                            if let Err(error) = &result { context.quiesce_failure = Some(error.clone()); }
                            quiesce_event("quiesce_end", sequence, context.in_flight_submissions, result.is_ok());
                            result
                        }
                        Err(error) => Err(error),
                    }
                }
            };
            let synchronized = matches!(params.param, SchedulingArgs::Disable);
            let result = result.map(|()| ScheduleAck {
                protocol_version: 1,
                hybrid_max_active: hybrid_max_active(),
                single_host_thread: true,
                in_flight: self.allow_running.lock().unwrap().in_flight_submissions,
                synchronized,
            });
            params.ret(result);
            return;
        }
        // TODO: unsound implementation, need condvar for sound implementation
        while is_during_capture() {
            std::thread::yield_now();
        }
        let mut allow_running = self.allow_running.lock().unwrap();
        debug_eprintln!(
            "{} set_allow_running(): changing scheduling to {:?}",
            chrono::Local::now()
                .format("%H:%M:%S%.3f")
                .to_string()
                .dimmed(),
            params.param
        );
        let mut result = Ok(());
        match params.param {
            SchedulingArgs::Enable => {
                if !matches!(allow_running.program_state, ProgramState::Paused) {
                    warn_eprintln!(
                        "set_allow_running(): Scheduler is already running when enabling"
                    );
                }
                allow_running.set_as_running();
            }
            SchedulingArgs::Disable => {
                if !matches!(allow_running.program_state, ProgramState::Running) {
                    warn_eprintln!(
                        "set_allow_running(): Scheduler is already paused when disabling"
                    );
                }
                allow_running.program_state = ProgramState::Paused;
                let mut dev_count = 0;
                unsafe {
                    let error = cu_api::cuDeviceGetCount(&mut dev_count);
                    if error != cudarc::driver::sys::cudaError_enum::CUDA_SUCCESS {
                        result = Err(format!("Disable device enumeration failed: {:?}", error));
                    }
                };
                for i in 0..dev_count {
                    set_device(i);
                    unsafe {
                        let error = cu_api::cuCtxSynchronize();
                        if error != cudarc::driver::sys::cudaError_enum::CUDA_SUCCESS {
                            result = Err(format!("Disable context synchronization failed: {:?}", error));
                        }
                    };
                }
            }
        }
        let synchronized = matches!(params.param, SchedulingArgs::Disable);
        params.ret(result.map(|()| ScheduleAck {
            protocol_version: 0, hybrid_max_active: None, single_host_thread: false,
            in_flight: 0, synchronized,
        }));
        self.cond_var.notify_all();
    }

    pub fn pause_then_require_memory(
        &'static self,
        launch_type: LaunchType,
        mem_req: Box<MemoryRequest>,
    ) -> Option<SubmissionPermit<'static>> {
        // Known allocation entry points reject this before reaching here. An
        // unanticipated reservation path must fail closed instead of waiting
        // for Disable while still holding the lease Disable is draining.
        assert!(!hybrid_enabled() || !submission_active_on_thread(),
            "Hybrid rejected memory admission from an active submission");
        assert!(!hybrid_enabled() || HYBRID_HOST_OWNER.is_current(),
            "Hybrid rejected memory admission from an unbound or non-owner host thread");
        let mut sched_ctx = self.allow_running.lock().unwrap();
        if !matches!(sched_ctx.program_state, ProgramState::Running) {
            debug_eprintln!(
                "pause_then_require_memory(): Scheduler is already paused when pausing"
            );
        }
        sched_ctx.program_state = ProgramState::Paused;
        if hybrid_enabled() {
            return Some(self.acquire_submission_with(sched_ctx, launch_type, Some(mem_req)));
        }
        let context = Self::launch_allowed_with(sched_ctx, &self.cond_var, launch_type, Some(mem_req));
        drop(context);
        None
    }

    fn enable_hybrid(&self) -> Result<(), String> {
        let mut context = self.allow_running.lock().unwrap();
        if let Some(error) = &context.quiesce_failure {
            return Err(format!("Enable refused after failed quiescence: {}", error));
        }
        context.set_as_running();
        self.cond_var.notify_all();
        Ok(())
    }

    fn begin_quiescence_timeout(&self, timeout: Duration) -> Result<u64, String> {
        let mut context = self.allow_running.lock().unwrap();
        // A previous failure permanently closes this pilot process's gate.
        // In particular, do not call back into a shutting-down driver merely
        // because another Disable arrives before the OS observes its exit.
        if let Some(error) = &context.quiesce_failure {
            return Err(format!("Disable refused after failed quiescence: {}", error));
        }
        context.program_state = ProgramState::Quiescing;
        context.quiesce_sequence = context.quiesce_sequence.wrapping_add(1);
        let sequence = context.quiesce_sequence;
        quiesce_event("quiesce_begin", sequence, context.in_flight_submissions, false);
        let deadline = std::time::Instant::now() + timeout;
        while context.in_flight_submissions != 0 {
            let remaining = deadline.saturating_duration_since(std::time::Instant::now());
            if remaining.is_zero() {
                let error = format!("Disable timed out draining {} admitted submissions", context.in_flight_submissions);
                context.quiesce_failure = Some(error.clone());
                quiesce_event("quiesce_end", sequence, context.in_flight_submissions, false);
                return Err(error);
            }
            context = self.cond_var.wait_timeout(context, remaining).unwrap().0;
        }
        quiesce_leases_drained_event(sequence, context.in_flight_submissions);
        Ok(sequence)
    }

    fn launch_allowed_with<'a>(
        mut sched_ctx: MutexGuard<'a, Context>,
        cond_var: &Condvar,
        launch_type: LaunchType,
        mem_req: Option<Box<MemoryRequest>>,
    ) -> MutexGuard<'a, Context> {
        let trace_kind = if sched_ctx.program_state != ProgramState::Running && nixie_common::general::event_trace_enabled() {
            Some(format!("{:?}", launch_type))
        } else { None };
        let blocked_at = trace_kind.as_ref().and_then(|kind| crate::utils::trace_launch_event("launch_block", kind, None));
        if sched_ctx.program_state != ProgramState::Running {
            debug_eprintln!(
                "{} try to request scheduling {:?} with mem_req={:?}",
                chrono::Local::now()
                    .format("%H:%M:%S%.3f")
                    .to_string()
                    .dimmed(),
                launch_type,
                mem_req
            );
            crate::comm::update_activity(ActivityUpdate {
                message_id: sched_ctx.incr_counter(),
                content: match mem_req {
                    Some(req) => ActivityUpdateContent::YieldThenRequestSchedulingAndMem {
                        memory_request: req,
                    },
                    None => ActivityUpdateContent::RequestScheduling,
                },
            });
        }
        /*
         * We had a potential A-B-A deadlock here when:
         * 1. program_state is set to Running, and the condvar is notified
         * 2. the idle checker get the lock first, and then set program_state to Paused
         * 3. we wake up here, and we see program_state is Paused as if the request has not finished; then pause forever
         *
         * Now the mitigation is to set a cooldown time after switching to Running state, so that the idle checker will not set it back to Paused too quickly.
         */
        while sched_ctx.program_state != ProgramState::Running {
            sched_ctx = cond_var.wait(sched_ctx).unwrap();
        }
        if let (Some(start), Some(kind)) = (blocked_at, trace_kind.as_ref()) {
            crate::utils::trace_launch_event("launch_resume", kind, Some(start));
        }
        match launch_type {
            LaunchType::Kernel => sched_ctx.stats.record_launch_kernel(),
            LaunchType::Graph => sched_ctx.stats.record_launch_graph(),
            LaunchType::Malloc => sched_ctx.stats.record_launch_malloc(),
            LaunchType::Transfer(sz) => sched_ctx.stats.record_launch_transfer(sz),
        }
        sched_ctx
    }

    pub fn launch_allowed(&'static self, launch_type: LaunchType) {
        drop(Self::launch_allowed_with(
            self.allow_running.lock().unwrap(),
            &self.cond_var,
            launch_type,
            None,
        ));
    }

    fn acquire_submission_with<'a>(
        &'a self, mut context: MutexGuard<'a, Context>,
        launch_type: LaunchType, mem_req: Option<Box<MemoryRequest>>,
    ) -> SubmissionPermit<'a> {
        if context.program_state == ProgramState::Running {
            context.in_flight_submissions += 1;
        } else {
            let ticket = context.next_submission_ticket;
            context.next_submission_ticket = context.next_submission_ticket.checked_add(1)
                .expect("submission ticket counter exhausted");
            context.submission_waiters.insert(ticket, false);
            let kind = format!("{:?}", launch_type);
            let blocked_at = crate::utils::trace_launch_event("launch_block", &kind, None);
            crate::comm::update_activity(ActivityUpdate {
                message_id: context.incr_counter(),
                content: match mem_req {
                    Some(req) => ActivityUpdateContent::YieldThenRequestSchedulingAndMem { memory_request: req },
                    None => ActivityUpdateContent::RequestScheduling,
                },
            });
            // Check the ticket, rather than ProgramState, to avoid Enable →
            // Disable ABA before the granted waiter can reacquire this mutex.
            while !context.submission_waiters.get(&ticket).copied().unwrap_or(false) {
                context = self.cond_var.wait(context).unwrap();
            }
            context.submission_waiters.remove(&ticket);
            if let Some(start) = blocked_at {
                crate::utils::trace_launch_event("launch_resume", &kind, Some(start));
            }
        }
        match launch_type {
            LaunchType::Kernel => context.stats.record_launch_kernel(),
            LaunchType::Graph => context.stats.record_launch_graph(),
            LaunchType::Malloc => context.stats.record_launch_malloc(),
            LaunchType::Transfer(sz) => context.stats.record_launch_transfer(sz),
        }
        SubmissionPermit::new(self, true)
    }

    fn acquire_submission(&self, launch_type: LaunchType) -> SubmissionPermit<'_> {
        self.acquire_submission_with(self.allow_running.lock().unwrap(), launch_type, None)
    }

    pub fn launch_permit(&'static self, launch_type: LaunchType) -> Option<SubmissionPermit<'static>> {
        if hybrid_enabled() {
            if submission_active_on_thread() {
                // A nested runtime submission belongs to the already admitted
                // outer call, even if Disable has since closed the gate.
                Some(SubmissionPermit::new(self, false))
            } else { Some(self.acquire_submission(launch_type)) }
        }
        else { self.launch_allowed(launch_type); None }
    }

    pub fn get_running_is_allowed(&'static self) -> bool {
        let sched_ctx = self.allow_running.lock().unwrap();
        sched_ctx.program_state == ProgramState::Running
    }

    pub fn record_sync_start(&'static self) {
        let mut sched_ctx = self.allow_running.lock().unwrap();
        sched_ctx.stats.record_sync_start();
    }

    pub fn record_sync_end(&'static self) {
        let mut sched_ctx = self.allow_running.lock().unwrap();
        sched_ctx.stats.record_sync_end();
    }

    pub fn record_blocking_transfer_start(&'static self) {
        let mut sched_ctx = self.allow_running.lock().unwrap();
        sched_ctx.stats.record_blocking_transfer_start();
    }

    pub fn record_blocking_transfer_end(&'static self) {
        let mut sched_ctx = self.allow_running.lock().unwrap();
        sched_ctx.stats.record_blocking_transfer_end();
    }

    fn spawn_idle_monitor_once(&'static self) {
        // Idle heuristics are not a quiescence proof. Hybrid scheduling uses
        // explicit Disable acknowledgements instead of implicit idle pauses.
        if hybrid_enabled() { return; }
        static SPAWNED: AtomicBool = AtomicBool::new(false);
        if SPAWNED
            .compare_exchange(
                false,
                true,
                std::sync::atomic::Ordering::Relaxed,
                std::sync::atomic::Ordering::Relaxed,
            )
            .is_ok()
        {
            const MALLOC_INTERVAL: Duration = Duration::from_millis(300);
            const KERNEL_INTERVAL: Duration = Duration::from_millis(100);
            const GRAPH_INTERVAL: Duration = Duration::from_millis(200);
            const TRANSFER_INTERVAL: Duration = Duration::from_millis(300);
            const BLOCKING_TRANSFER_INTERVAL: Duration = Duration::from_millis(100);
            const SYNC_INTERVAL: Duration = Duration::from_millis(100);

            const CHECK_INTERVAL: Duration = Duration::from_millis(20);
            const NOT_SLEEP_COOLDOWN: Duration = Duration::from_millis(100);

            assert!(KERNEL_INTERVAL <= GRAPH_INTERVAL);
            if sidecar_config().auto_idle {
                tokio::spawn(async {
                    tokio::time::sleep(GRAPH_INTERVAL).await;
                    loop {
                        {
                            let mut context = self.allow_running.lock().unwrap();
                            if context.program_state == ProgramState::Running
                                // here is the mitigation of the A-B-A deadlock mentioned above, since the idle conditions below are stale
                                // and will trigger immediately just before no new activity happens
                                && context.since_last_state_to_running() > NOT_SLEEP_COOLDOWN
                            {
                                // check if we are pending on sync or blocking transfer
                                if context.stats.pending_sync_elapsed().is_none()
                                    && context.stats.pending_blocking_transfer_elapsed().is_none()
                                {
                                    let (transfer_interval, transfer_size) =
                                        context.stats.transfer_elapsed();
                                    // no pending sync
                                    if context.stats.graph_elapsed() > GRAPH_INTERVAL
                                        && context.stats.kernel_elapsed() > KERNEL_INTERVAL
                                        && context.stats.malloc_elapsed() > MALLOC_INTERVAL
                                        && (transfer_interval > TRANSFER_INTERVAL
                                            || transfer_interval.as_millis() as usize
                                                * (4 * 1024 * 1024 * 1024)
                                                > transfer_size)
                                        && context.stats.blocking_transfer_elapsed()
                                            > BLOCKING_TRANSFER_INTERVAL
                                        && context.stats.sync_elapsed() > SYNC_INTERVAL
                                    {
                                        // should not use disable() here since we don't need prefetch
                                        context.program_state = ProgramState::Paused;
                                        crate::comm::update_activity(ActivityUpdate {
                                            message_id: context.incr_counter(),
                                            content: ActivityUpdateContent::Idle,
                                        });
                                    }
                                }
                            }
                        }
                        tokio::time::sleep(CHECK_INTERVAL).await;
                    }
                });
            }
        }
    }
}

pub(crate) fn require_reserved_memory(size: usize, device_id: i32) {
    if cuda_mem_get_info_impl().0 < size {
        SCHED_CTL.pause_then_require_memory(
            LaunchType::Malloc,
            Box::new(MemoryRequest {
                mem_req: std::array::from_fn(|ith_dev| {
                    if ith_dev == device_id as usize {
                        (ProcessLocalDeviceId(device_id), vec![size as u64])
                    } else {
                        (ProcessLocalDeviceId(0), Vec::new())
                    }
                }),
            }),
        );
    }
}

#[cfg(test)]
mod submission_tests {
    use super::*;
    use std::sync::{Arc, mpsc};
    use std::time::Instant;

    #[test]
    fn second_host_submission_thread_is_rejected_without_changing_owner() {
        let owner = Arc::new(HostThreadOwner::new());
        assert!(!owner.is_current());
        assert!(owner.check_or_bind());
        assert!(owner.is_current());
        let other = owner.clone();
        let accepted = std::thread::spawn(move || (other.check_or_bind(), other.is_current())).join().unwrap();
        assert_eq!(accepted, (false, false));
        assert!(owner.check_or_bind());
        assert!(owner.is_current());
    }

    fn wait_until_closed(scheduler: &Scheduler) {
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            if scheduler.allow_running.lock().unwrap().program_state == ProgramState::Quiescing {
                return;
            }
            assert!(Instant::now() < deadline, "quiescence thread did not close gate");
            std::thread::yield_now();
        }
    }

    #[test]
    fn disable_drains_admitted_submission_without_holding_state_mutex() {
        let scheduler = Arc::new(Scheduler::new());
        scheduler.enable_hybrid().unwrap();
        let permit = scheduler.acquire_submission(LaunchType::Kernel);
        let worker = scheduler.clone();
        let (done_tx, done_rx) = mpsc::channel();
        let drain = std::thread::spawn(move || {
            done_tx.send(worker.begin_quiescence_timeout(Duration::from_secs(2))).unwrap();
        });
        wait_until_closed(&scheduler);
        assert!(matches!(done_rx.try_recv(), Err(mpsc::TryRecvError::Empty)));
        // Taking this mutex also proves that the drain releases it while
        // waiting; a CUDA wrapper can record stats and return its permit.
        assert_eq!(scheduler.allow_running.lock().unwrap().in_flight_submissions, 1);
        drop(permit);
        assert!(done_rx.recv_timeout(Duration::from_secs(2)).unwrap().is_ok());
        drain.join().unwrap();
        assert_eq!(scheduler.allow_running.lock().unwrap().in_flight_submissions, 0);
    }

    #[test]
    fn enable_reserves_unclaimed_ticket_before_disable_can_acknowledge() {
        let scheduler = Arc::new(Scheduler::new());
        // A budget waiter is sleeping before Enable. Deliberately do not let
        // that CPU thread resume until AFTER Disable has closed the gate.
        scheduler.allow_running.lock().unwrap().submission_waiters.insert(7, false);
        scheduler.enable_hybrid().unwrap();
        assert_eq!(scheduler.allow_running.lock().unwrap().in_flight_submissions, 1);
        let worker = scheduler.clone();
        let (done_tx, done_rx) = mpsc::channel();
        let drain = std::thread::spawn(move || {
            done_tx.send(worker.begin_quiescence_timeout(Duration::from_secs(2))).unwrap();
        });
        wait_until_closed(&scheduler);
        assert!(matches!(done_rx.try_recv(), Err(mpsc::TryRecvError::Empty)));
        {
            let mut context = scheduler.allow_running.lock().unwrap();
            assert_eq!(context.submission_waiters.remove(&7), Some(true));
            assert_eq!(context.program_state, ProgramState::Quiescing);
        }
        // Claiming the pre-reserved lease does not increment it a second time.
        let permit = SubmissionPermit::new(&scheduler, true);
        drop(permit);
        assert!(done_rx.recv_timeout(Duration::from_secs(2)).unwrap().is_ok());
        drain.join().unwrap();
    }

    #[test]
    fn unreturned_grant_times_out_and_cannot_be_reenabled() {
        let scheduler = Scheduler::new();
        scheduler.allow_running.lock().unwrap().submission_waiters.insert(9, false);
        scheduler.enable_hybrid().unwrap();
        let result = scheduler.begin_quiescence_timeout(Duration::from_millis(10));
        assert!(result.is_err());
        assert!(scheduler.enable_hybrid().is_err());
        let context = scheduler.allow_running.lock().unwrap();
        assert_eq!(context.program_state, ProgramState::Quiescing);
        assert_eq!(context.in_flight_submissions, 1);
    }

    #[test]
    fn failed_sync_cannot_be_retried_or_reenabled_before_os_exit() {
        let scheduler = Scheduler::new();
        scheduler.enable_hybrid().unwrap();
        {
            let mut context = scheduler.allow_running.lock().unwrap();
            context.program_state = ProgramState::Paused;
            context.quiesce_failure = Some("CUDA_ERROR_DEINITIALIZED (code 4)".into());
        }
        assert!(scheduler.begin_quiescence_timeout(Duration::from_millis(10)).is_err());
        assert!(scheduler.enable_hybrid().is_err());
        let context = scheduler.allow_running.lock().unwrap();
        assert_eq!(context.program_state, ProgramState::Paused);
        assert_eq!(context.quiesce_sequence, 0);
        assert_eq!(context.in_flight_submissions, 0);
    }

    #[test]
    fn nested_submission_uses_outer_lease_without_reentering_closed_gate() {
        let scheduler = Scheduler::new();
        scheduler.enable_hybrid().unwrap();
        let outer = scheduler.acquire_submission(LaunchType::Kernel);
        scheduler.allow_running.lock().unwrap().program_state = ProgramState::Quiescing;
        let nested = SubmissionPermit::new(&scheduler, false);
        assert!(submission_active_on_thread());
        drop(nested);
        assert_eq!(scheduler.allow_running.lock().unwrap().in_flight_submissions, 1);
        assert!(submission_active_on_thread());
        drop(outer);
        assert_eq!(scheduler.allow_running.lock().unwrap().in_flight_submissions, 0);
        assert!(!submission_active_on_thread());
    }
}
