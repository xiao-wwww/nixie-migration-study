use futures::StreamExt;
use hashlink::LinkedHashMap;
use nixie_common::general::pretty_size;
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::Arc,
};
use tarpc::{
    context::Context,
    server::{BaseChannel, Channel},
    tokio_util::codec::LengthDelimitedCodec,
};
use tokio::{
    net::UnixListener,
    sync::{RwLock, mpsc},
};

use crate::{
    config::{Config, ConfigurableArgs, load_config, update_config},
    control::{
        self, Controllable, DataManagerMetadata, GetHistoryArgs, GetHistoryResult, PrefetchArgs,
        PrefetchResponse, SetPriorityArgs, SetPriorityResponse,
    },
    error::{DaemonError, NixieError},
    runtime::{
        ProcCtlReq,
        daemon_server::DaemonServer,
        migration::{
            AllocationCapacity, BufferId, DataManagerHandle, HostMemBufferManager,
            ShmBufferManager, StorageBufferManager,
        },
        schedule::{ScheduleRpcMessage, control::ScheduleControlReq},
    },
};
use nixie_common::general::{CallFuture, CallParameter};

use super::{
    ProcessMetadata, daemon_server::DaemonServerHandle, schedule::Scheduler, socket_chown,
};

#[derive(Clone)]
struct DaemonData {
    processes: Arc<RwLock<LinkedHashMap<i32, DaemonServerHandle>>>,
}

impl DaemonData {
    pub fn new() -> Self {
        Self {
            processes: Arc::new(RwLock::new(LinkedHashMap::new())),
        }
    }
}

pub struct Daemon {
    daemon_path: PathBuf,
    control_path: PathBuf,
    buffer_path: PathBuf,
    shm_buffer_size: usize,
    ram_buffer_size: usize,
    shm_buffer_path: String,
    data: Arc<DaemonData>,
}

// Keep the historical 1 GiB allowance unless a study explicitly overrides it.
// Reject malformed budgets before creating any daemon-owned shared resources.
fn parse_hostmem_burst_bytes(value: Option<&str>) -> std::io::Result<usize> {
    let value = value.unwrap_or("1024");
    let invalid = || std::io::Error::new(
        std::io::ErrorKind::InvalidInput,
        "NIXIE_HOSTMEM_BURST_MIB must be an even decimal integer from 0 through 4096",
    );
    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return Err(invalid());
    }
    let mib = value.parse::<usize>().map_err(|_| invalid())?;
    if mib > 4096 || mib % 2 != 0 {
        return Err(invalid());
    }
    Ok(mib * 1024 * 1024)
}

impl Daemon {
    pub fn new(shm_buffer_size: usize, ram_buffer_size: usize) -> Self {
        Self {
            daemon_path: PathBuf::from("/tmp/nixie.sock"),
            control_path: PathBuf::from(control::CONTROL_PATH),
            buffer_path: PathBuf::from("/tmp/nixie.pagebuffer"),
            shm_buffer_size,
            ram_buffer_size,
            shm_buffer_path: String::from("/nixie_shm_buffer"),
            data: Arc::new(DaemonData::new()),
        }
    }

    pub fn run(self) {
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(4)
            .enable_all()
            .build()
            .unwrap();
        let r: Result<(), NixieError> = rt.block_on(async move {
            tokio::select! {
                r = self.run_body() => r,
                _ = tokio::signal::ctrl_c() => Ok(())
            }
        });

        if let Err(e) = r {
            tracing::error!("Error: {}", e);
        }
    }

    async fn run_body(self) -> Result<(), NixieError> {
        let burst_env = match std::env::var("NIXIE_HOSTMEM_BURST_MIB") {
            Ok(value) => Some(value),
            Err(std::env::VarError::NotPresent) => None,
            Err(error) => return Err(DaemonError::Io(
                "parse NIXIE_HOSTMEM_BURST_MIB",
                std::io::Error::new(std::io::ErrorKind::InvalidInput, error),
            ).into()),
        };
        let burst_bytes = parse_hostmem_burst_bytes(burst_env.as_deref())
            .map_err(|error| DaemonError::Io("parse NIXIE_HOSTMEM_BURST_MIB", error))?;
        let shm_buffer = Arc::new(
            ShmBufferManager::new(&self.shm_buffer_path, self.shm_buffer_size)
                .map_err(|e| DaemonError::Io("create shared memory buffer", e))?,
        );
        let hostmem_buffer = Arc::new(HostMemBufferManager::new(
            self.ram_buffer_size,
            burst_bytes,
            load_config().preallocate_hostmem,
        ));
        tracing::info!(
            "Host memory budget: base = {}, burst = {}, effective = {}",
            pretty_size(hostmem_buffer.capacity() as u64),
            pretty_size(hostmem_buffer.burst_capacity() as u64),
            pretty_size(hostmem_buffer.effective_capacity() as u64),
        );
        if nixie_common::general::event_trace_enabled() {
            tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
                "event_type":"hostmem_budget", "source":"daemon",
                "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
                "base_capacity_bytes":hostmem_buffer.capacity(),
                "burst_capacity_bytes":hostmem_buffer.burst_capacity(),
                "effective_capacity_bytes":hostmem_buffer.effective_capacity(),
                "burst_override":burst_env,
                "preallocate":load_config().preallocate_hostmem
            }));
        }
        let storage_buffer = Arc::new(
            StorageBufferManager::new(&self.buffer_path).map_err(DaemonError::HybridBuffer)?,
        );
        let data_manager = DataManagerHandle {
            shm: shm_buffer,
            hostmem: hostmem_buffer,
            storage: storage_buffer,
        };
        tracing::info!(
            "Shared memory buffer created at {}, size = {}",
            self.shm_buffer_path,
            pretty_size(self.shm_buffer_size as u64),
        );
        let (tx, mut rx) = mpsc::unbounded_channel();
        let (exit_tx, mut exit_rx) = mpsc::unbounded_channel();
        let (rpc_data_tx, rpc_data_rx) = mpsc::unbounded_channel();
        let (sched_ctl_tx, sched_ctl_rx) = mpsc::unbounded_channel();
        let shm_buffer_path = self.shm_buffer_path.clone();
        // accept app connections
        tokio::spawn(Self::handle_processes(
            self.daemon_path,
            tx,
            exit_tx,
            sched_ctl_tx.clone(),
            rpc_data_tx,
            shm_buffer_path,
            self.shm_buffer_size,
        ));
        let list_handle = self.data.processes.clone();
        {
            let shm_buffer = data_manager.shm.clone();
            let hostmem_buffer = data_manager.hostmem.clone();
            let storage_buffer = data_manager.storage.clone();
            tokio::spawn(async move {
                // maintain app list
                loop {
                    tokio::select! {
                        Some(handle) = rx.recv() => {
                            list_handle.write().await.insert(handle.pid(), handle);
                        }
                        Some(pid) = exit_rx.recv() => {
                            list_handle.write().await.remove(&pid);
                            // release used buffer by the exited process
                            shm_buffer.release_process_residual(pid);
                            hostmem_buffer.release_process_residual(pid);
                            storage_buffer.release_process_residual(pid);
                        }
                    }
                }
            });
        }
        {
            let list_handle = self.data.processes.clone();
            let data_manager = data_manager.clone();
            tokio::spawn(async move {
                Scheduler::new(list_handle, rpc_data_rx, sched_ctl_rx, data_manager)
                    .run()
                    .await;
            });
        }

        let listener_guard = UnixListenerGuard::new(&self.control_path)?;

        // listen for client
        while let Ok((stream, _)) = listener_guard.get_listener().accept().await {
            let conn = tarpc::serde_transport::new(
                LengthDelimitedCodec::builder().new_framed(stream),
                tarpc::tokio_serde::formats::Cbor::default(),
            );
            let server = ControllableDaemon {
                data: self.data.clone(),
                control_tx: sched_ctl_tx.clone(),
                data_mgr_handle: data_manager.clone(),
            };
            tokio::spawn(
                BaseChannel::with_defaults(conn)
                    .execute(server.serve())
                    .for_each(|response| async move {
                        tokio::spawn(response);
                    }),
            );
        }

        Ok(())
    }

    async fn handle_processes(
        daemon_path: PathBuf,
        ret_tx: mpsc::UnboundedSender<DaemonServerHandle>,
        exit_tx: mpsc::UnboundedSender<i32>,
        sched_ctl_tx: mpsc::UnboundedSender<ScheduleControlReq>,
        rpc_data_tx: mpsc::UnboundedSender<(i32, ScheduleRpcMessage)>,
        shm_buffer_path: String,
        shm_buffer_size: usize,
    ) -> Result<(), DaemonError> {
        let controller = UnixListenerGuard::new(daemon_path.as_path())?;
        tracing::info!("Daemon started at {:?}", daemon_path);
        loop {
            let (stream, _) = controller
                .get_listener()
                .accept()
                .await
                .map_err(|e| DaemonError::Io("accept connection", e))?;
            let future = DaemonServer::launch(
                stream,
                exit_tx.clone(),
                rpc_data_tx.clone(),
                sched_ctl_tx.clone(),
                shm_buffer_path.clone(),
                shm_buffer_size,
            );
            let tx = ret_tx.clone();
            tokio::spawn(async move {
                let val = future.await;
                if let Some(val) = val {
                    let _ = tx.send(val);
                }
            });
        }
    }
}

#[derive(Clone)]
struct ControllableDaemon {
    data: Arc<DaemonData>,
    data_mgr_handle: DataManagerHandle,
    control_tx: mpsc::UnboundedSender<ScheduleControlReq>,
}

impl Controllable for ControllableDaemon {
    async fn list_pid(self, _context: Context) -> Vec<i32> {
        self.data.processes.read().await.keys().copied().collect()
    }

    async fn list_processes(self, _context: Context) -> Vec<ProcessMetadata> {
        let guard = self.data.processes.read().await;
        let handles: Vec<mpsc::UnboundedSender<ProcCtlReq>> =
            guard.values().map(|h| h.inst_tx()).collect();
        drop(guard);
        let futs: Vec<CallFuture<ProcessMetadata>> = handles
            .into_iter()
            .map(|tx| {
                let (para, fut) = CallParameter::new(());
                let _ = tx.send(ProcCtlReq::List(para));
                fut
            })
            .collect();
        let results = futures::future::join_all(futs).await;
        results.into_iter().flatten().collect()
    }

    async fn set_priority(
        self,
        _context: Context,
        args: SetPriorityArgs,
    ) -> Result<SetPriorityResponse, ()> {
        let guard = self.data.processes.read().await;
        if !guard.contains_key(&args.pid) {
            tracing::warn!("Process with pid {} not found", args.pid);
            return Err(());
        }
        drop(guard);
        let (para, ret_rx) = CallParameter::new(args);
        self.control_tx
            .send(ScheduleControlReq::SetPriority(para))
            .map_err(|_| ())?;
        ret_rx.await.ok_or(())
    }

    async fn get_history(
        self,
        _context: Context,
        args: GetHistoryArgs,
    ) -> Result<GetHistoryResult, ()> {
        let guard = self.data.processes.read().await;
        if !guard.contains_key(&args.pid) {
            tracing::warn!("Process with pid {} not found", args.pid);
            return Err(());
        }
        drop(guard);
        let (para, ret_rx) = CallParameter::new(args);
        self.control_tx
            .send(ScheduleControlReq::GetHistory(para))
            .map_err(|_| ())?;
        ret_rx.await.ok_or(())
    }

    async fn prefetch(self, _context: Context, args: PrefetchArgs) -> Result<PrefetchResponse, ()> {
        let guard = self.data.processes.read().await;
        for msg in &args.list {
            if !guard.contains_key(&msg.pid) {
                tracing::warn!("Process with pid {} not found", msg.pid);
                return Err(());
            }
        }
        drop(guard);
        let (para, ret_rx) = CallParameter::new(args);
        self.control_tx
            .send(ScheduleControlReq::Prefetch(para))
            .map_err(|_| ())?;
        ret_rx.await.ok_or(())
    }

    async fn experiment_transfer(self, _context: Context, args: crate::control::ExperimentTransferArgs) -> Result<crate::control::ExperimentTransferResponse,String> {
        let (parameter,response)=CallParameter::new(args);
        self.control_tx.send(ScheduleControlReq::ExperimentTransfer(parameter))
            .map_err(|_|"experiment scheduler channel closed".to_string())?;
        response.await.ok_or_else(||"experiment scheduler closed without response".to_string())?
    }

    async fn experiment_cohort(self, _context:Context,args:nixie_common::cohort::Request)->Result<nixie_common::cohort::Response,String> {
        let (parameter,response)=CallParameter::new(args);
        self.control_tx.send(ScheduleControlReq::ExperimentCohort(parameter)).map_err(|_|"E5 scheduler channel closed".to_string())?;
        response.await.ok_or_else(||"E5 scheduler closed without response".to_string())?
    }
    async fn experiment_cohort_inventory(self,_context:Context,session_id:String)->Result<nixie_common::cohort::InventoryResponse,String> {
        let (parameter,response)=CallParameter::new(session_id);
        self.control_tx.send(ScheduleControlReq::CohortInventory(parameter)).map_err(|_|"E5 inventory scheduler channel closed".to_string())?;
        response.await.ok_or_else(||"E5 inventory scheduler closed without response".to_string())?
    }

    async fn update_config(self, _context: Context, config: ConfigurableArgs) {
        if nixie_common::cohort::enabled() {
            crate::runtime::schedule::cohort_registry::fail("ordinary config update attempted during E5".into());
            return;
        }
        update_config(config);
    }

    async fn get_config(self, _context: Context) -> Config {
        crate::config::load_config().as_ref().clone()
    }

    async fn data_details(self, _context: Context) -> DataManagerMetadata {
        fn to_meta(
            buffers: HashMap<BufferId, AllocationCapacity>,
        ) -> Vec<control::ProcessDataMeta> {
            let mut procs = HashMap::<i32, Vec<control::DataBlockMeta>>::new();
            for (buf_id, size) in buffers {
                let entry = procs.entry(buf_id.pid).or_default();
                entry.push(control::DataBlockMeta {
                    device_id: buf_id.device_id,
                    size: size.0 as u64,
                });
            }
            procs
                .into_iter()
                .map(|(pid, blocks)| control::ProcessDataMeta {
                    pid,
                    data_blocks: blocks,
                })
                .collect()
        }
        let shm_size = self.data_mgr_handle.shm.capacity() as u64;
        let hostmem_size = self.data_mgr_handle.hostmem.effective_capacity() as u64;
        DataManagerMetadata {
            shm: to_meta(self.data_mgr_handle.shm.dump_buffers()),
            hostmem: to_meta(self.data_mgr_handle.hostmem.dump_buffers()),
            storage: to_meta(self.data_mgr_handle.storage.dump_buffers()),
            shm_capacity: shm_size,
            hostmem_capacity: hostmem_size,
        }
    }
}
// Utils

struct UnixListenerGuard {
    path: PathBuf,
    listener: Option<UnixListener>,
}

impl UnixListenerGuard {
    pub fn new<P: AsRef<Path>>(path: P) -> Result<Self, DaemonError> {
        let path = path.as_ref().to_path_buf();
        let listener =
            UnixListener::bind(&path).map_err(|e| DaemonError::Io("bind listener", e))?;
        socket_chown(&path)?;
        Ok(Self {
            path,
            listener: Some(listener),
        })
    }
    pub fn get_listener(&self) -> &UnixListener {
        self.listener.as_ref().unwrap()
    }
}

impl Drop for UnixListenerGuard {
    fn drop(&mut self) {
        self.listener = None;
        if let Err(e) = std::fs::remove_file(&self.path) {
            tracing::error!("Error when removing unix domain socket: {}", e)
        }
    }
}

#[cfg(test)]
mod hostmem_budget_tests {
    use super::parse_hostmem_burst_bytes;

    #[test]
    fn default_and_explicit_hostmem_burst_budgets() {
        assert_eq!(parse_hostmem_burst_bytes(None).unwrap(), 1024 * 1024 * 1024);
        for mib in [0, 2, 256, 1024, 4096] {
            assert_eq!(parse_hostmem_burst_bytes(Some(&mib.to_string())).unwrap(), mib * 1024 * 1024);
        }
    }

    #[test]
    fn invalid_hostmem_budgets_fail_instead_of_silently_falling_back() {
        for invalid in ["", "-2", "+2", "1", "257", "4098", " 256", "256 ", "256m", "NaN", "99999999999999999999999999"] {
            let error = parse_hostmem_burst_bytes(Some(invalid)).unwrap_err();
            assert_eq!(error.kind(), std::io::ErrorKind::InvalidInput, "{invalid}");
        }
    }
}
