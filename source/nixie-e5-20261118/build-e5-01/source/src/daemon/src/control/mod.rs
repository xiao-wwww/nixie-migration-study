pub mod client;
pub(crate) mod parse;

use std::{collections::HashMap, time::SystemTime};

use nixie_common::{GlobalDeviceId, shm::PhysicalMemoryHandleId};
use serde::{Deserialize, Serialize};

use crate::{
    config::{Config, ConfigurableArgs},
    runtime::{ClientState, Priority, PriorityLevel, migration::BufferLocation},
};

pub static CONTROL_PATH: &str = "/tmp/nixie-ctl.sock";

#[tarpc::service]
pub(crate) trait Controllable {
    async fn list_pid() -> Vec<i32>;

    async fn list_processes() -> Vec<ProcessMetadata>;

    async fn data_details() -> DataManagerMetadata;

    async fn set_priority(args: SetPriorityArgs) -> Result<SetPriorityResponse, ()>;

    async fn prefetch(args: PrefetchArgs) -> Result<PrefetchResponse, ()>;

    async fn experiment_transfer(args: ExperimentTransferArgs) -> Result<ExperimentTransferResponse, String>;
    async fn experiment_cohort(args: nixie_common::cohort::Request) -> Result<nixie_common::cohort::Response, String>;
    async fn experiment_cohort_inventory(session_id:String) -> Result<nixie_common::cohort::InventoryResponse,String>;

    async fn get_history(args: GetHistoryArgs) -> Result<GetHistoryResult, ()>;

    async fn update_config(config: ConfigurableArgs);

    async fn get_config() -> Config;
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct PrefetchArgs {
    pub list: Vec<PrefetchMsg>,
    pub rx_used: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct PrefetchResponse;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct PrefetchMsg {
    pub pid: i32,
    pub from: BufferLocation,
    pub to: BufferLocation,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) enum SetPriorityLevel {
    Set(Priority),
    FixToDynamic,
    UnsetToDefault,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct SetPriorityArgs {
    pub pid: i32,
    pub level: SetPriorityLevel,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) enum SetPriorityResponse {
    Success,
    FailureProcessNotExist,
    FailurePriorityNotFixed,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct GetHistoryArgs {
    pub pid: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct GetHistoryResponse {
    pub entries: Vec<HistoryEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) enum GetHistoryResult {
    Success(GetHistoryResponse),
    FailureProcessNotExist,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct HistoryEntry {
    pub start: SystemTime,
    pub duration_ms: u128,
    pub start_priority: PriorityLevel,
    pub end_priority: PriorityLevel,
    pub stop_reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ProcessMetadata {
    pub pid: i32,
    pub state: Option<ClientState>,
    pub priority: Option<Priority>,
    pub allocations: Vec<(GlobalDeviceId, Vec<AllocationData>)>, // Global device ID
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ProcessResidualRequest {
    pub pid: i32,
    pub on_gpu: bool,
    pub gpu_list: Vec<GlobalDeviceId>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ProcessResidualData {
    pub pid: i32,
    pub allocations: HashMap<GlobalDeviceId, Vec<PhysicalMemoryData>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct AllocationData {
    pub on_gpu_bytes: u64,
    pub off_gpu_bytes: u64,
    pub physical: Vec<PhysicalMemoryData>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct PhysicalMemoryData {
    pub on_gpu: bool,
    pub handle_idx: PhysicalMemoryHandleId,
    pub size: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct DataManagerMetadata {
    pub shm: Vec<ProcessDataMeta>,
    pub hostmem: Vec<ProcessDataMeta>,
    pub storage: Vec<ProcessDataMeta>,
    pub shm_capacity: u64,
    pub hostmem_capacity: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ProcessDataMeta {
    pub pid: i32,
    pub data_blocks: Vec<DataBlockMeta>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct DataBlockMeta {
    pub device_id: GlobalDeviceId,
    pub size: u64,
}

// Deliberately separate from prefetch: errors must reach the experiment controller.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum ExperimentAction { Evict, Restore }
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum ExperimentPauseMode { Global, Local, Control }
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct ExperimentIdentity { pub pid: i32, pub starttime_ticks: u64 }
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub(crate) struct ExperimentHandle { pub idx: u32, pub generation: u32, pub bytes: u64 }
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ExperimentTransferArgs {
    pub session_id: String, pub operation_id: String, pub sequence: u64,
    pub action: ExperimentAction, pub pause_mode: ExperimentPauseMode, pub device: i32,
    pub victim: ExperimentIdentity, pub observer: ExperimentIdentity,
    pub expected_bytes: u64, pub expected_handles: Vec<ExperimentHandle>,
    pub observer_handles: Vec<ExperimentHandle>, pub sealed_scope: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ExperimentTransferResponse {
    pub status: String, pub session_id: String, pub operation_id: String, pub sequence: u64,
    pub action: ExperimentAction, pub pause_mode: ExperimentPauseMode,
    pub victim_pid: i32, pub observer_pid: i32, pub held: bool,
    pub expected_handles: Vec<ExperimentHandle>,
    pub stop_acks: Vec<nixie_common::rpc::BoundedScheduleAck>,
    pub migration_cycle_id: Option<u64>, pub completed_monotonic_ns: u64,
    pub scope: String,
}
