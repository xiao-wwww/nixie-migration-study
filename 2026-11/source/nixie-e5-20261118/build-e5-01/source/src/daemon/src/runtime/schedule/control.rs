use nixie_common::general::CallParameter;

use crate::{
    control::{
        GetHistoryArgs, GetHistoryResult, PrefetchArgs, PrefetchResponse, SetPriorityArgs,
        SetPriorityResponse,
    },
    runtime::{ClientState, Priority},
};

pub enum ScheduleControlReq {
    GetState(CallParameter<i32, GetStateResponse>),
    Prefetch(CallParameter<PrefetchArgs, PrefetchResponse>),
    ExperimentTransfer(CallParameter<crate::control::ExperimentTransferArgs, Result<crate::control::ExperimentTransferResponse,String>>),
    ExperimentCohort(CallParameter<nixie_common::cohort::Request, Result<nixie_common::cohort::Response,String>>),
    CohortInventory(CallParameter<String,Result<nixie_common::cohort::InventoryResponse,String>>),
    SetPriority(CallParameter<SetPriorityArgs, SetPriorityResponse>),
    GetHistory(CallParameter<GetHistoryArgs, GetHistoryResult>),
}

#[derive(Debug, Clone)]
pub struct GetStateResponse {
    pub priority: Option<Priority>,
    pub state: Option<ClientState>,
}
