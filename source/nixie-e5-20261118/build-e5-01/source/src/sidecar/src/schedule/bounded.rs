//! Default-off control for the sealed independent/default-stream microbenchmark.
//! This declaration is not a claim of arbitrary CUDA IPC/peer/driver API coverage.
use super::*;
use nixie_common::rpc::{BoundedScheduleAck, BoundedScheduleAction, BoundedScheduleArgs,
    BOUNDED_SCOPE, bounded_token_valid};

fn gate(args: &BoundedScheduleArgs) -> Result<(), String> {
    if std::env::var("NIXIE_BOUNDED_EVICTION").as_deref() != Ok("1")
        || std::env::var("NIXIE_BOUNDED_SESSION").ok().as_deref() != Some(&args.session_id)
        || std::env::var("NIXIE_BOUNDED_SCOPE").as_deref() != Ok(BOUNDED_SCOPE)
        || !bounded_token_valid(&args.session_id) || !bounded_token_valid(&args.operation_id)
        || !hybrid_enabled() || !nixie_common::general::event_trace_enabled() {
        return Err("bounded scheduling requires explicit matching session, sealed scope, Hybrid and tracing".into());
    }
    if HYBRID_HOST_OWNER.owner.lock().unwrap().is_none() {
        return Err("bounded scheduling requires an already-bound CUDA submission owner".into());
    }
    Ok(())
}

fn record(args: &BoundedScheduleArgs, phase: &str, sequence: Option<u64>, pending: Option<bool>, success: bool) {
    let sequence = sequence.map_or("null".into(), |v|v.to_string());
    let pending = pending.map_or("null".into(), |v|v.to_string());
    let now=nixie_common::general::monotonic_timestamp_ns().unwrap_or(0);
    crate::utils::trace_record(format!("{{\"event_type\":\"bounded_sidecar\",\"phase\":\"{}\",\"pid\":{},\"device\":0,\"session_id\":\"{}\",\"operation_id\":\"{}\",\"epoch\":{},\"sequence\":{},\"default_stream_pending\":{},\"success\":{},\"monotonic_ns\":{}}}",
        phase,std::process::id(),args.session_id,args.operation_id,args.epoch,sequence,pending,success,now));
}

fn synchronize(args: &BoundedScheduleArgs, sequence: u64) -> Result<bool, String> {
    use cudarc::driver::sys::cudaError_enum::{CUDA_SUCCESS, CUDA_ERROR_NOT_READY, CUDA_ERROR_DEINITIALIZED};
    if std::env::var("NIXIE_HYBRID_TEST_FAIL_SYNC").as_deref()==Ok("1") {
        return Err("INJECTED_TEST: bounded synchronization failure".into());
    }
    unsafe {
        let mut count=0;
        let result=cu_api::cuDeviceGetCount(&mut count);
        if result!=CUDA_SUCCESS || count!=1 {return Err("bounded requires one visible CUDA device".into());}
        let mut context=std::ptr::null_mut();
        let retained=cu_api::cuDevicePrimaryCtxRetain(&mut context,0);
        if retained!=CUDA_SUCCESS {return Err(format!("bounded retain: {retained:?}"));}
        let selected=cu_api::cuCtxSetCurrent(context);
        if selected!=CUDA_SUCCESS {
            if selected!=CUDA_ERROR_DEINITIALIZED {let _=cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);}
            return Err(format!("bounded select: {selected:?}"));
        }
        // Scope requires all application kernels to use the legacy default stream.
        // Query occurs after gate closure and host-lease drain, before context sync.
        let query=cudarc::driver::sys::cuStreamQuery(std::ptr::null_mut());
        let now=nixie_common::general::monotonic_timestamp_ns().unwrap_or(0);
        crate::utils::trace_record(format!("{{\"event_type\":\"bounded_stream_query\",\"pid\":{},\"device\":0,\"session_id\":\"{}\",\"operation_id\":\"{}\",\"epoch\":{},\"sequence\":{},\"cuda_result\":{},\"cuda_result_name\":\"{:?}\",\"monotonic_ns\":{}}}",std::process::id(),args.session_id,args.operation_id,args.epoch,sequence,query as u32,query,now));
        let pending=match query {CUDA_SUCCESS=>false,CUDA_ERROR_NOT_READY=>true,_=>{
            if query!=CUDA_ERROR_DEINITIALIZED {let _=cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);}
            return Err(format!("bounded stream query: {query:?}"));
        }};
        let synced=cu_api::cuCtxSynchronize();
        quiesce_cuda_stage(sequence,"context_synchronize",synced,context);
        if synced==CUDA_ERROR_DEINITIALIZED {return Err(format!("bounded synchronize: {synced:?}"));}
        let released=cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);
        if synced!=CUDA_SUCCESS || released!=CUDA_SUCCESS {return Err(format!("bounded sync/release: {synced:?}/{released:?}"));}
        Ok(pending)
    }
}

impl Scheduler {
    pub(crate) fn set_bounded_running(&'static self, param: CallParameter<BoundedScheduleArgs, Result<BoundedScheduleAck,String>>) {
        let (args,ret)=param.into_parts();
        let result=(|| {
            gate(&args)?;
            let was_running=self.allow_running.lock().unwrap().program_state==ProgramState::Running;
            record(&args,"received",None,None,true);
            let (sequence,pending,synced)=match args.action {
                BoundedScheduleAction::Probe=>(None,None,false),
                BoundedScheduleAction::Enable=>{self.enable_hybrid()?; (None,None,false)},
                BoundedScheduleAction::Disable=>{
                    let sequence=self.begin_quiescence_timeout(Duration::from_secs(5))?;
                    record(&args,"leases_drained",Some(sequence),None,true);
                    let result=synchronize(&args,sequence);
                    let mut context=self.allow_running.lock().unwrap();
                    context.program_state=ProgramState::Paused;
                    if let Err(error)=&result {context.quiesce_failure=Some(error.clone());}
                    quiesce_event("quiesce_end",sequence,context.in_flight_submissions,result.is_ok());
                    record(&args,"synchronized",Some(sequence),result.as_ref().ok().copied(),result.is_ok());
                    (Some(sequence),Some(result?),true)
                }
            };
            let active_leases=self.allow_running.lock().unwrap().in_flight_submissions;
            record(&args,"ack",sequence,pending,true);
            Ok(BoundedScheduleAck {protocol_version:1,session_id:args.session_id.clone(),operation_id:args.operation_id.clone(),
                epoch:args.epoch,pid:std::process::id() as i32,device:0,action:args.action,was_running,sequence,
                active_leases,sync_success:synced,default_stream_pending:pending,single_host_thread:true,sealed_scope:BOUNDED_SCOPE.into()})
        })();
        if result.is_err() {record(&args,"rejected",None,None,false);}
        let _=ret.ret(result);
    }
}
