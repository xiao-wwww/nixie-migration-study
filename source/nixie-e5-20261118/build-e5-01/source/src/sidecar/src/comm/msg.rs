use nixie_common::*;
use nixie_common::{MigrationArgs, SchedulingArgs, general::CallParameter};
use nixie_common::rpc::ScheduleAck;

pub enum A2SMessage {
    Handshake(Handshake),
    ActivityUpdate(ActivityUpdate),
    GpuMemoryFreeUpdate(GpuMemoryFreeUpdate),
}

pub enum S2AMessage {
    MigrationRequest(CallParameter<MigrationArgs, MigrationResponse>),
    Scheduling(CallParameter<SchedulingArgs, Result<ScheduleAck, String>>),
    BoundedScheduling(CallParameter<nixie_common::rpc::BoundedScheduleArgs, Result<nixie_common::rpc::BoundedScheduleAck, String>>),
    CohortScheduling(CallParameter<nixie_common::cohort::GateRequest, Result<nixie_common::cohort::GateAck, String>>),
}
